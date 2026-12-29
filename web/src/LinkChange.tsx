import { useEffect, useRef, useState } from "react";
import { ApiError, useAction } from "./api";
import { useLocale, type Key } from "./i18n";
import type { Relation } from "./models";
import { Alert, Text } from "./ui";

export const links = [
  "related",
  "analogy",
  "contrast",
  "application",
  "prerequisite",
  "derivation",
  "exception",
  "correction",
];

type Latest = { revision: string; kind: string; reason: string; boundary: string; hidden: boolean };

export const validRevision = (value: unknown): value is string =>
  typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

export function hasVersions(link: Relation) {
  return !!(link.from_version_id && link.to_version_id && validRevision(link.revision));
}

// A missing or mismatched conflict response must never enable an unguarded write.
function readLatest(value: unknown, kind: string): Latest | null {
  const item = value as Partial<Latest> | undefined;
  if (
    !item ||
    !validRevision(item.revision) ||
    !links.includes(kind) ||
    item.kind !== kind ||
    typeof item.hidden !== "boolean" ||
    typeof item.reason !== "string" ||
    typeof item.boundary !== "string"
  )
    return null;
  return { revision: item.revision, kind, hidden: item.hidden, reason: item.reason, boundary: item.boundary };
}

export function useLinkWrite() {
  const action = useAction();
  const [latest, setLatest] = useState<Latest | null>();
  function save(kind: string, write: () => Promise<unknown>, done: () => void) {
    void action.run(
      async () => {
        try {
          await write();
          return true as const;
        } catch (error) {
          if (error instanceof ApiError && error.status === 409 && error.code === "link_changed")
            return readLatest(error.current, kind);
          throw error;
        }
      },
      (result) => {
        if (result === true) done();
        else setLatest(result);
      },
    );
  }
  function reset() {
    action.clear();
    setLatest(undefined);
  }
  return { latest, save, reset, busy: action.busy, error: action.error };
}

export function LinkChange({ latest }: { latest: Latest | null }) {
  const { t } = useLocale();
  const notice = useRef<HTMLDivElement>(null);
  useEffect(() => notice.current?.focus(), [latest]);
  if (!latest) return <Alert>{t("link_changed")}</Alert>;
  return (
    <div ref={notice} tabIndex={-1} role="alert" className="link-change stack tight">
      <b>{t(latest.hidden ? "linkHidden" : "linkChanged")}</b>
      <span>{t(("link_" + latest.kind) as Key)}</span>
      {!latest.hidden &&
        (latest.reason ? <Text>{latest.reason}</Text> : <small>{t("compareNeedsReview")}</small>)}
      {!latest.hidden && latest.boundary && (
        <p dir="auto">
          <b>{t("linkBoundary")}</b> · {latest.boundary}
        </p>
      )}
    </div>
  );
}
