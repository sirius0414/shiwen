import { useCallback, useEffect, useRef, useState } from "react";
import type { Key } from "./i18n";
import type { Locale } from "./models";
import { words } from "./i18n";

export const demoMode = location.pathname === "/demo" || location.pathname.startsWith("/demo/");
const base = demoMode ? "/demo/api" : "/api";
export class ApiError extends Error {
  constructor(
    public code: string,
    public status = 0,
    public current?: unknown,
  ) {
    super(code);
  }
}
const fallback: Record<number, Key> = {
  400: "invalid_request",
  401: "unauthorized",
  403: "forbidden",
  404: "not_found",
  409: "conflict",
  422: "invalid_request",
  429: "rate_limited",
};
export function cause(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError("unexpected_error");
}
export function explanation(e: ApiError): Key {
  if (Object.hasOwn(words, e.code)) return e.code as Key;
  return fallback[e.status] ?? "unexpected_error";
}
async function transport(
  path: string,
  body?: unknown,
  method = body === undefined ? "GET" : "POST",
  signal?: AbortSignal,
  purpose: "ordinary" | "download" | "inference" = "ordinary",
): Promise<unknown> {
  const timeout = new AbortController();
  // Allow the server's connection, first-byte and bounded stream deadlines to run first.
  const timeoutMs = { ordinary: 25_000, download: 120_000, inference: 180_000 }[purpose];
  const timer = setTimeout(() => timeout.abort(), timeoutMs);
  const abort = () => timeout.abort();
  signal?.addEventListener("abort", abort, { once: true });
  try {
    if (signal?.aborted) throw new DOMException("Cancelled", "AbortError");
    const reply = await fetch(base + path, {
      method,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      mode: "same-origin",
      cache: "no-store",
      redirect: "error",
      referrerPolicy: "same-origin",
      headers: { "X-Shiwen": "1", "Content-Type": "application/json" },
      signal: timeout.signal,
    });
    if (reply.status === 401 && !["/login", "/setup", "/session"].includes(path)) {
      window.dispatchEvent(new Event("shiwen-locked"));
    }
    if (reply.ok && purpose === "download") return await reply.blob();
    const data = await reply.json().catch(() => {
      throw new ApiError("invalid_response", reply.status);
    });
    if (!reply.ok)
      throw new ApiError(typeof data?.code === "string" ? data.code : "", reply.status, data?.current);
    if (!data || typeof data !== "object") throw new ApiError("invalid_response", reply.status);
    return data;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError("network_error");
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}
export function api<T>(
  path: string,
  body?: unknown,
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE",
  signal?: AbortSignal,
): Promise<T> {
  return transport(path, body, method, signal) as Promise<T>;
}
export function requestInference<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  return transport(path, body, "POST", signal, "inference") as Promise<T>;
}
export async function download(format: "json" | "markdown") {
  const content = (await transport(
    "/export?format=" + format,
    undefined,
    "GET",
    undefined,
    "download",
  )) as Blob;
  const end = await content.slice(-120).text();
  if (
    format === "json"
      ? !/"complete":\s*true\s*}\s*$/.test(end)
      : /## (导出未完成|Incomplete export)\s*$/.test(end)
  ) {
    throw new ApiError("export_interrupted");
  }
  const url = URL.createObjectURL(content);
  const anchor = document.createElement("a");
  anchor.download = "shiwen." + (format === "json" ? "json" : "md");
  anchor.href = url;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
export const segment = (id: string) => encodeURIComponent(id);
export type Resource<T> = { data?: T; error?: ApiError; refresh: () => void; loading: boolean };
// A translation refresh keeps the same resource identity, so unsaved editors stay mounted.
export function useData<T>(
  path: string | null,
  body?: unknown,
  epoch = 0,
  locale?: Locale,
  select?: (payload: T) => T,
): Resource<T> & { invalidate: () => void } {
  const [retry, bump] = useState(0);
  const key = JSON.stringify([path, body]);
  const [result, set] = useState<{ key: string; data?: T; error?: ApiError; loading: boolean }>({
    key: "",
    loading: true,
  });
  const refresh = useCallback(() => bump((count) => count + 1), []);
  const invalidate = useCallback(() => {
    set({ key: "", loading: true });
    refresh();
  }, [refresh]);
  useEffect(() => {
    const [endpoint, payload] = JSON.parse(key);
    if (!endpoint) {
      // Reopening a disabled query must wait for a fresh authorization check.
      set((old) => (old.key ? { key: "", loading: false } : old));
      return;
    }
    const controller = new AbortController();
    set((old) => ({ key, loading: true, data: old.key === key ? old.data : undefined }));
    const url = locale ? endpoint + (endpoint.includes("?") ? "&" : "?") + "locale=" + locale : endpoint;
    api<T>(url, payload ?? undefined, undefined, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) set({ key, data: select ? select(data) : data, loading: false });
      })
      .catch((error) => {
        if (!controller.signal.aborted) set({ key, error: cause(error), loading: false });
      });
    return () => controller.abort();
  }, [key, retry, epoch, locale, select]);
  return result.key === key && path
    ? { ...result, refresh, invalidate }
    : { refresh, invalidate, loading: !!path };
}
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError>();
  const pending = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const run = useCallback(async <T>(work: () => Promise<T>, onDone?: (value: T) => void) => {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError(undefined);
    try {
      const value = await work();
      if (alive.current) onDone?.(value);
    } catch (e) {
      if (alive.current) {
        const failure = cause(e);
        setError(failure);
        // A rejected write can invalidate already-open dialogs, suggestions and drafts.
        if (
          (failure.status === 403 && failure.code === "scope_denied") ||
          (failure.status === 404 && failure.code === "review_unavailable")
        ) {
          window.dispatchEvent(new Event("shiwen-access-changed"));
        }
      }
    } finally {
      pending.current = false;
      if (alive.current) setBusy(false);
    }
  }, []);
  const clear = useCallback(() => setError(undefined), []);
  return { busy, error, run, clear };
}
