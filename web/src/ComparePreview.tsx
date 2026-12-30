import { Columns2, ShieldCheck } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, requestInference, useAction } from "./api";
import { useWorkspace } from "./context";
import { useLocale, type Key } from "./i18n";
import { generator, checkRecipient, type Recipient } from "./generation";
import { recipientName } from "./RecipientInfo";
import type { Locale, Models } from "./models";
import { Alert, Loading, Text } from "./ui";
import "./styles/compare.css";

export type Pair = {
  from_id: string;
  to_id: string;
  from_version_id: string;
  to_version_id: string;
};
export type Attribution = { proposal_id: string; expected_revision: number; locale: Locale };
export type LinkDraft = { kind: string; reason: string; boundary: string };
type Proposal = LinkDraft & { kind: "related" | "contrast" | "analogy" | "insufficient" };
type Input = {
  question: string;
  answer: string;
  scope: string;
  conditions: string[];
  exceptions: string[];
};
type Preview = {
  preview_id: string;
  renewal: boolean;
  route: Recipient;
  payload: { locale: Locale; left: Input; right: Input };
  proposal: Proposal | null;
};
type Request = Pair & { expected_revision: number; locale: Locale };
type Review = { request: Request; preview: Preview };

function checkedProposal(value: Proposal) {
  if (
    !value ||
    !["related", "contrast", "analogy", "insufficient"].includes(value.kind) ||
    typeof value.reason !== "string" ||
    typeof value.boundary !== "string" ||
    (value.kind === "insufficient"
      ? !!(value.reason || value.boundary)
      : !value.reason.trim() || !value.boundary.trim()) ||
    Array.from(value.reason).length > 480 ||
    Array.from(value.boundary).length > 480
  )
    throw new ApiError("invalid_proposal");
  return { kind: value.kind, reason: value.reason, boundary: value.boundary };
}

async function loadPreview(pair: Pair, locale: Locale, signal: AbortSignal): Promise<Review | null> {
  const models = await api<Models>("/models", undefined, "GET", signal);
  const route = generator(models);
  if (!route) return null;
  const revision = models.revision;
  const request = { ...pair, expected_revision: revision, locale };
  const preview = await api<Preview>("/relations/preview", request, "POST", signal);
  const { route: recipient, payload } = preview;
  checkRecipient(recipient, route);
  if (
    typeof preview.preview_id !== "string" ||
    !/^[a-f0-9]{64}$/.test(preview.preview_id) ||
    typeof preview.renewal !== "boolean" ||
    payload?.locale !== locale ||
    ![payload.left, payload.right].every(
      (entry) =>
        entry &&
        [entry.question, entry.answer, entry.scope].every((text) => typeof text === "string") &&
        [entry.conditions, entry.exceptions].every(
          (list) => Array.isArray(list) && list.every((text) => typeof text === "string"),
        ),
    )
  )
    throw new ApiError("invalid_response");
  if (preview.proposal !== null) checkedProposal(preview.proposal);
  return { request, preview };
}

function Inputs({ preview }: { preview: Preview }) {
  const { t, locale } = useLocale();
  const { route, payload, proposal } = preview;
  const cost = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    currencyDisplay: "code",
    maximumFractionDigits: 6,
  });
  return (
    <>
      <div className="compare-data">
        {([payload.left, payload.right] as const).map((entry, index) => (
          <div key={index} className="stack tight">
            <span className="eyebrow">{t(index ? "compareSecond" : "compareFirst")}</span>
            <h4 dir="auto">{entry.question}</h4>
            <Text>{entry.answer}</Text>
            {(["scope", "conditions", "exceptions"] as const).map((key) => {
              const value = key === "scope" ? entry.scope : entry[key].join("\n");
              return value ? (
                <div key={key}>
                  <b>{t(key)}</b>
                  <Text>{value === "unspecified" ? t("unspecified") : value}</Text>
                </div>
              ) : null;
            })}
          </div>
        ))}
      </div>
      <details>
        <summary>{t("previewFields")}</summary>
        <pre>{JSON.stringify(payload, null, 2)}</pre>
      </details>
      <div className="stack tight">
        <b>
          {t("previewRecipient")} · {t(`route_${route.kind}`)}
        </b>
        <bdi>{recipientName(route)}</bdi>
        <small>
          {t("compareLanguage")} · {payload.locale === "zh-CN" ? "简体中文" : "English"}
          {route.kind !== "plan" && " · " + t("compareTokens", { count: route.max_output_tokens })}
        </small>
        {!proposal && route.paid && (
          <b>{t("compareCost", { cost: cost.format(route.max_cost_micros / 1_000_000) })}</b>
        )}
        {!proposal && route.kind === "plan" && <small>{t("previewPlan")}</small>}
        {!proposal && route.connection?.unpriced && <small>{t("feedbackUnmetered")}</small>}
      </div>
    </>
  );
}

type Props = {
  pair: Pair;
  replace: boolean;
  applyDraft: (draft: LinkDraft, attribution: Attribution) => void;
};

function Output({
  value,
  replace,
  applyDraft,
  propose,
}: Pick<Props, "replace" | "applyDraft"> & { value: Review; propose: (review: Review) => void }) {
  const { t } = useLocale();
  const { preview, request } = value;
  const { proposal, route } = preview;
  if (!proposal) {
    return (
      <>
        <p className="subtext">{t("compareBrief")}</p>
        <Inputs preview={preview} />
        <p className={route.kind === "local" ? "notice" : "notice warn"}>
          {t(route.kind === "local" ? "compareLocal" : "compareRemote")}
        </p>
        <small>{t("compareRetention")}</small>
        {preview.renewal && (
          <p role="status" className="notice warn">
            {t("compareRenewal")}
          </p>
        )}
        <div className="buttons">
          <button type="button" className="secondary" onClick={() => propose(value)}>
            <ShieldCheck aria-hidden="true" size={17} />
            {t(preview.renewal ? "compareRenew" : "compareAllow")}
          </button>
        </div>
      </>
    );
  }
  return (
    <>
      {proposal.kind === "insufficient" ? (
        <p role="status">{t("compareNoEvidence")}</p>
      ) : (
        <>
          <b>{t(`link_${proposal.kind}`)}</b>
          <Text>{proposal.reason}</Text>
          <b>{t("compareBoundary")}</b>
          <Text>{proposal.boundary}</Text>
        </>
      )}
      <details>
        <summary>{t("compareInputs")}</summary>
        <Inputs preview={preview} />
      </details>
      {proposal.kind !== "insufficient" && (
        <>
          <small>{t("compareCheck")}</small>
          <div className="buttons">
            <button
              type="button"
              className="secondary"
              onClick={() =>
                applyDraft(checkedProposal(proposal), {
                  proposal_id: preview.preview_id,
                  expected_revision: request.expected_revision,
                  locale: request.locale,
                })
              }
            >
              {t(replace ? "compareReplace" : "compareUse")}
            </button>
          </div>
        </>
      )}
    </>
  );
}

const help = new Map<string, Key>([
  ["authorization", "compareRestricted"],
  ["unknown_usage", "comparePriorCharge"],
  ["duplicate", "comparePriorCharge"],
  ["invalid_output", "compareInvalid"],
  ["insufficient_evidence", "compareUnsupported"],
  ["manual_override", "compareUnsupported"],
  ["stale_version", "compareChanged"],
]);

function Failure({ error, sent, again }: { error: ApiError; sent: boolean; again: () => void }) {
  const { t } = useLocale();
  const key = sent && error.code === "network_error" ? "compareUnconfirmed" : help.get(error.code);
  return (
    <>
      <Alert error={error}>{key && t(key)}</Alert>
      {!help.has(error.code) && (
        <div className="buttons">
          <button type="button" className="secondary" onClick={again}>
            {t("compareAgain")}
          </button>
        </div>
      )}
    </>
  );
}

export function ComparePreview({ pair, replace, applyDraft }: Props) {
  const { t, locale } = useLocale();
  const { session } = useWorkspace();
  const { busy, error, run, clear } = useAction();
  const [open, show] = useState(false);
  const [review, set] = useState<Review | null>();
  const trigger = useRef<HTMLButtonElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const proposal = review?.preview.proposal;
  const sent = !!review && !proposal && (busy || !!error);
  useEffect(() => {
    const active = document.activeElement;
    if (
      open &&
      !busy &&
      (active === document.body || active === trigger.current || active instanceof HTMLDialogElement)
    )
      heading.current?.focus();
  }, [open, busy]);
  function preview() {
    const controller = new AbortController();
    request.current = controller;
    set(undefined);
    show(true);
    void run(() => loadPreview(pair, locale, controller.signal), set);
  }
  function propose({ request: selection, preview }: Review) {
    if (busy || error || preview.proposal !== null) return;
    const controller = new AbortController();
    request.current = controller;
    void run(
      async () => {
        const reply = await requestInference<{ proposal: Proposal }>(
          "/relations/propose",
          { ...selection, preview_id: preview.preview_id },
          controller.signal,
        );
        return checkedProposal(reply.proposal);
      },
      (result) => set({ request: selection, preview: { ...preview, proposal: result } }),
    );
  }
  if (session.demo) return <small>{t("modelDemo")}</small>;
  return (
    <section className="compare stack tight">
      <div className="between wrap">
        <button
          ref={trigger}
          type="button"
          className="text"
          aria-expanded={open}
          disabled={busy}
          onClick={() => {
            if (!open) preview();
            else {
              clear();
              set(undefined);
              show(false);
              trigger.current?.focus();
            }
          }}
        >
          <Columns2 aria-hidden="true" size={17} />
          {t(open ? "compareClose" : "compareOpen")}
        </button>
      </div>
      {!open ? (
        <small>{t("compareHint")}</small>
      ) : (
        <>
          <h3 tabIndex={-1} ref={heading}>
            {t(proposal ? "compareSuggestion" : "compareInputs")}
          </h3>
          {busy && (sent ? <p role="status">{t("compareBusy")}</p> : <Loading />)}
          {error && <Failure error={error} sent={sent} again={preview} />}
          {review === null && (
            <p className="subtext" role="status">
              {t("compareManual")}
            </p>
          )}
          {!error && review && !busy && (
            <Output value={review} replace={replace} applyDraft={applyDraft} propose={propose} />
          )}
        </>
      )}
    </section>
  );
}
