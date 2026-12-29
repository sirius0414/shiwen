import { useEffect, useLayoutEffect, useState } from "react";
import type { ApiError, Resource } from "./api";
import { useLocale } from "./i18n";
import { Alert } from "./ui";

type EntryResource<T> = Resource<T> & { invalidate: () => void };

export type EntryEdit<T> = {
  item: T;
  current: EntryResource<T>;
  close: () => void;
};

// Keep the active form independent from the last read. A failed refresh
// must not replace typed text with the server's earlier field values.
export function useEntryEdit<T extends { id: string }, M extends string>(
  current: EntryResource<T>,
  pin?: (id?: string) => void,
) {
  const [draft, setDraft] = useState<{ item: T; mode: M }>();
  const rejected = current.error && current.error.code !== "network_error";
  const close = () => {
    setDraft(undefined);
    pin?.(undefined);
  };
  useLayoutEffect(() => {
    if (rejected && draft) {
      setDraft(undefined);
      pin?.(undefined);
    }
  }, [rejected, draft, pin]);
  return {
    edit(next: { item: T; mode: M }) {
      setDraft(next);
      pin?.(next.item.id);
    },
    editor: draft && !rejected ? { ...draft, current, close } : undefined,
  };
}

export function useEntryCheck<T extends { id: string }>(
  { item, current, close }: EntryEdit<T>,
  changed: (value: T) => boolean,
  { error, clear }: { error?: ApiError; clear: () => void },
) {
  const { t } = useLocale();
  const removed = error?.status === 403 || error?.status === 404;
  const stale =
    error?.code === "stale_version" ||
    (current.data && (current.data.id !== item.id || changed(current.data)));
  const disconnected = current.error?.code === "network_error" || error?.code === "network_error";
  useLayoutEffect(() => {
    if (removed) {
      close();
      current.refresh();
    }
  }, [removed, close, current.refresh]);
  useEffect(() => {
    if (error?.code === "stale_version") current.refresh();
  }, [error, current.refresh]);
  const notice = stale ? (
    <Alert>{t("editChanged")}</Alert>
  ) : disconnected ? (
    <Alert>
      {t("editInterrupted")}{" "}
      <button
        className="text"
        type="button"
        disabled={current.loading}
        onClick={() => {
          // Discard the last read in the same render that clears the failed
          // write. A background refresh would briefly re-enable stale edits.
          current.invalidate();
          clear();
        }}
      >
        {t("recheckEntry")}
      </button>
    </Alert>
  ) : !current.data ? (
    <small role="status">{t("loading")}</small>
  ) : (
    <Alert error={error} />
  );
  return { blocked: !!(removed || stale || disconnected || !current.data), notice };
}
