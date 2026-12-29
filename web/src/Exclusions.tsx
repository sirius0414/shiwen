import { ArrowRight, CheckCircle2, Unlink } from "lucide-react";
import { useEffect, useId, useRef } from "react";
import { useWorkspace } from "./context";
import { useLocale, type Key } from "./i18n";
import type { Admin, ExclusionReceipt } from "./models";
import { Dialog } from "./ui";
import "./styles/exclusions.css";

const kinds = new Map<string, Key>([
  ["thread", "excludeThread"],
  ["knowledge", "excludeEntry"],
  ["part", "excludePart"],
  ["claim", "excludeClaim"],
]);

function Receipt({
  item,
  expanded = false,
  release,
  unavailable = false,
}: {
  item: ExclusionReceipt;
  expanded?: boolean;
  unavailable?: boolean;
  release?: () => void;
}) {
  const { t, fmt } = useLocale();
  const label = useId();
  const kind = t(kinds.get(item.kind) ?? "excludeLegacy");
  return (
    <div className="exclusion">
      <div id={label} className="stack tight">
        <strong>{kind}</strong>
        <span className="subtext">
          <bdi>{item.scope_label || t("receiptUnlisted")}</bdi> ·{" "}
          {item.created_at == null ? t("unknownTime") : fmt(item.created_at, "exact")}
        </span>
        <details open={expanded || undefined}>
          <summary>
            {t("receiptId")} ·{" "}
            <code dir="ltr">
              {item.id.slice(0, 12)}
              {item.id.length > 12 && "…"}
            </code>
          </summary>
          <code className="code" dir="ltr">
            {item.id}
          </code>
        </details>
      </div>
      {unavailable && <small>{t("receiptDisabled")}</small>}
      {release && !unavailable && (
        <button
          type="button"
          aria-haspopup="dialog"
          aria-describedby={label}
          onClick={release}
          className="text"
        >
          <Unlink aria-hidden="true" size={16} />
          {t("unexclude")}
        </button>
      )}
    </div>
  );
}

export function ReceiptConfirmation({ item }: { item: ExclusionReceipt }) {
  return <Receipt item={item} expanded />;
}

export function ExclusionList({ data, release }: { data: Admin; release: (item: ExclusionReceipt) => void }) {
  const { t } = useLocale();
  const { route } = useWorkspace();
  const focus = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (route.id !== "exclusions") return;
    const frame = requestAnimationFrame(() => {
      focus.current?.focus({ preventScroll: true });
      focus.current?.scrollIntoView({ block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [route]);
  const sources = new Map(data.scopes.map((s) => [s.id, s]));
  return (
    <section className="setting-row">
      <h3 ref={focus} tabIndex={-1}>
        {t("excluded")}
      </h3>
      {!data.exclusions.length ? (
        <p className="subtext">{t("empty")}</p>
      ) : (
        <>
          <p className="subtext">{t("receiptHelp")}</p>
          <ul className="exclusions">
            {data.exclusions.map(({ id, scope_id, kind, created_at }) => {
              const scope = sources.get(scope_id);
              const item = { id, kind, created_at, scope_label: scope?.label };
              return (
                <li key={id}>
                  <Receipt item={item} release={() => release(item)} unavailable={!scope?.enabled} />
                </li>
              );
            })}
          </ul>
        </>
      )}
    </section>
  );
}

export function DeletionReceipts({ items, close }: { items: ExclusionReceipt[]; close: () => void }) {
  const { t, n } = useLocale();
  const { go } = useWorkspace();
  return (
    <Dialog title={t("receiptTitle")} close={close}>
      <p className="notice" data-initial={items.length > 1 ? "" : undefined} tabIndex={-1}>
        <CheckCircle2 aria-hidden="true" size={18} />
        <span>{t("receiptSaved", { count: n(items.length) })}</span>
      </p>
      <p className="subtext">{t("receiptHelp")}</p>
      <ul className="exclusions">
        {items.map((item) => (
          <li key={item.id}>
            <Receipt item={item} />
          </li>
        ))}
      </ul>
      <div className="buttons end">
        <button
          type="button"
          className="text"
          onClick={() => {
            close();
            go({ page: "settings", status: "manage", id: "exclusions" });
          }}
        >
          {t("viewExclusions")}
          <ArrowRight aria-hidden="true" size={16} />
        </button>
        <button type="button" className="primary" data-initial onClick={close}>
          {t("close")}
        </button>
      </div>
    </Dialog>
  );
}
