import { api, ApiError, requestInference, segment } from "./api";
import { checkRecipient, type Generator, type Recipient } from "./generation";
import type { Locale, Review } from "./models";

type Excerpt = { id: number; text: string };
type Evidence = Excerpt & { type: "support" | "condition" | "exception" };
type Judgment = "matched" | "missing" | "conflict" | "uncertain";
type Finding = { evidence_id: number; answer_id: number | null; judgment: Judgment };
type Request = {
  version_id: string;
  version: number;
  text: string;
  locale: Locale;
  expected_revision: number;
};
type Preview = {
  preview_id: string;
  payload: {
    locale: Locale;
    kind: Review["kind"];
    question: string;
    answer: Excerpt[];
    evidence: Evidence[];
  };
  review: Review;
  route: Recipient;
};
type Result = { review: Review; findings: Finding[]; follow_up: string };
export type CheckedPreview = { request: Request; preview: Preview };
export type Advice = {
  findings: { evidence: Evidence; answer?: Excerpt; judgment: Judgment }[];
  follow_up: string;
};

function checkReview(value: Review, item: Review) {
  if (
    !value ||
    value.id !== item.id ||
    value.version_id !== item.version_id ||
    value.knowledge_id !== item.knowledge_id ||
    value.kind !== item.kind ||
    value.stale ||
    value.deferred ||
    value.grade !== null ||
    value.revealed_at !== null ||
    value.answer !== null ||
    !Number.isSafeInteger(value.hint_at) ||
    !Number.isSafeInteger(value.version) ||
    value.version < item.version
  )
    throw new ApiError("review_stale", 409);
}
function excerpts(list: Excerpt[]) {
  return (
    Array.isArray(list) &&
    list.length > 0 &&
    list.every(
      (x, index) =>
        x &&
        Number.isSafeInteger(x.id) &&
        x.id > 0 &&
        typeof x.text === "string" &&
        !!x.text.trim() &&
        list.findIndex((item) => item.id === x.id) === index,
    )
  );
}
export async function prepareFeedback(
  item: Review,
  text: string,
  locale: Locale,
  revision: number,
  route: Generator,
): Promise<CheckedPreview> {
  const request = {
    text,
    locale,
    version_id: item.version_id,
    version: item.version,
    expected_revision: revision,
  };
  const preview = await api<Preview>("/review/" + segment(item.id) + "/feedback/preview", request);
  checkReview(preview.review, item);
  checkRecipient(preview.route, route);
  const { payload, preview_id } = preview;
  if (
    typeof preview_id !== "string" ||
    !/^[a-f0-9]{64}$/.test(preview_id) ||
    payload?.locale !== locale ||
    payload.kind !== item.kind ||
    typeof payload.question !== "string" ||
    !payload.question.trim() ||
    !excerpts(payload.answer) ||
    !excerpts(payload.evidence) ||
    payload.evidence.some((x) => !["support", "condition", "exception"].includes(x.type))
  )
    throw new ApiError("invalid_response");
  return { preview, request: { ...request, version: preview.review.version } };
}

// Only identifiers in the reviewed payload may supply content for the comparison.
export async function requestFeedback({ request, preview }: CheckedPreview) {
  const result = await requestInference<Result>("/review/" + segment(preview.review.id) + "/feedback", {
    ...request,
    preview_id: preview.preview_id,
    confirm: true,
  });
  checkReview(result.review, preview.review);
  if (
    !Array.isArray(result.findings) ||
    result.findings.length !== preview.payload.evidence.length ||
    typeof result.follow_up !== "string"
  )
    throw new ApiError("invalid_output");
  const seen = new Set<number>();
  const findings = result.findings.map((finding) => {
    const evidence = preview.payload.evidence.find((x) => x.id === finding?.evidence_id);
    const answer = preview.payload.answer.find((x) => x.id === finding?.answer_id);
    if (
      !evidence ||
      seen.has(evidence.id) ||
      (!answer && (finding.answer_id !== null || ["matched", "conflict"].includes(finding.judgment))) ||
      (answer && finding.judgment === "missing") ||
      !["matched", "missing", "conflict", "uncertain"].includes(finding.judgment)
    )
      throw new ApiError("invalid_output");
    seen.add(evidence.id);
    return { evidence, answer, judgment: finding.judgment };
  });
  return { review: result.review, advice: { findings, follow_up: result.follow_up } };
}
