import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError, cause, requestInference } from "./api";
import type { List } from "./models";
import { listFields, type Row, type SearchRow } from "./searchRows";

export type Area = "knowledge" | "questions";
type ResponsePage = List<Row> & { semantic: "off" | "active" | "unavailable"; revalidation?: string };
type Matches = Pick<ResponsePage, "semantic" | "limited"> & { items: SearchRow[] };
type Batch = { area: Area; results: Matches; revalidation: string };
type State =
  | { phase: "idle" | "sending" | "checking" | "hidden" | "offline" | "cancelled" }
  | { phase: "failed"; error: ApiError }
  | { phase: "ready"; results: Matches };

export function useSemanticSearch(epoch: number) {
  const [state, set] = useState<State>({ phase: "idle" });
  const active = useRef<AbortController | null>(null);
  const batch = useRef<Batch | null>(null);

  const clear = useCallback((phase: "idle" | "hidden" | "cancelled" = "idle") => {
    active.current?.abort();
    active.current = null;
    batch.current = null;
    set({ phase });
  }, []);

  const verify = useCallback(async () => {
    const selected = batch.current;
    if (!selected) return;
    const { area, results } = selected;
    active.current?.abort();
    if (!navigator.onLine || document.hidden) {
      set({ phase: "offline" });
      return;
    }
    const owner = new AbortController();
    active.current = owner;
    // A scheduled recheck keeps an already visible list in place. Fresh
    // responses and results restored from the background start concealed.
    set((previous) => (previous.phase === "ready" ? previous : { phase: "checking" }));
    try {
      const response = await api<{ valid: boolean }>(
        "/search/revalidate",
        {
          area,
          ids: results.items.map((item) => item.id),
          revalidation: selected.revalidation,
        },
        "POST",
        owner.signal,
      );
      if (owner.signal.aborted) return;
      if (response.valid === true) set({ phase: "ready", results });
      else clear("hidden");
    } catch (error) {
      if (owner.signal.aborted) return;
      if (cause(error).code === "network_error") set({ phase: "offline" });
      else clear("hidden");
    } finally {
      if (active.current === owner) active.current = null;
    }
  }, [clear]);

  useLayoutEffect(() => {
    void verify();
  }, [epoch, verify]);

  useLayoutEffect(() => {
    const conceal = () => {
      if (!batch.current) return;
      active.current?.abort();
      active.current = null;
      set({ phase: "offline" });
    };
    window.addEventListener("offline", conceal);
    window.addEventListener("online", conceal);
    document.addEventListener("visibilitychange", conceal);
    return () => {
      window.removeEventListener("offline", conceal);
      window.removeEventListener("online", conceal);
      document.removeEventListener("visibilitychange", conceal);
      active.current?.abort();
      batch.current = null;
    };
  }, []);

  async function search(area: Area, query: string, revision: number) {
    if (active.current && !batch.current) return;
    active.current?.abort();
    batch.current = null;
    const owner = new AbortController();
    active.current = owner;
    set({ phase: "sending" });
    try {
      const data = await requestInference<ResponsePage>(
        "/" + area,
        {
          query,
          semantic: true,
          expected_revision: revision,
          limit: 100,
        },
        owner.signal,
      );
      if (owner.signal.aborted) return;
      if (!Array.isArray(data.items) || !Number.isSafeInteger(data.total) || data.total < data.items.length) {
        throw new ApiError("invalid_response");
      }
      if (!data.total) {
        set({ phase: "ready", results: { items: [], semantic: data.semantic } });
        return;
      }
      if (
        !data.items.length ||
        data.items.length > 100 ||
        !data.items.every(
          (item) =>
            typeof item.id === "string" &&
            item.id &&
            ("question" in item ? area === "knowledge" : area === "questions"),
        ) ||
        typeof data.revalidation !== "string" ||
        !/^[0-9a-f]{64}$/.test(data.revalidation)
      ) {
        clear("hidden");
        return;
      }
      batch.current = {
        area,
        revalidation: data.revalidation,
        results: {
          semantic: data.semantic,
          limited: data.limited || data.total > data.items.length,
          items: data.items.map(listFields),
        },
      };
      await verify();
    } catch (error) {
      if (!owner.signal.aborted) set({ phase: "failed", error: cause(error) });
    } finally {
      if (active.current === owner) active.current = null;
    }
  }
  return { state, clear, search, verify };
}
