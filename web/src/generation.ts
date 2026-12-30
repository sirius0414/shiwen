import { ApiError } from "./api";
import type { Models } from "./models";

export type Generator = Models["routes"][number];
export type Recipient = Pick<Generator, "id" | "kind" | "model" | "profile" | "paid" | "connection"> & {
  max_cost_micros: number;
  max_output_tokens: number;
};

export function generator({ config, routes }: Models): Generator | undefined {
  const route = routes.find((item) => item.id === config.generate);
  if (
    !route?.ready ||
    !route.operations.includes("generate") ||
    !config.daily_calls ||
    ((route.paid || route.connection?.unpriced) && !config.allow_paid) ||
    (route.kind === "plan" && !config.allow_plan)
  )
    return undefined;
  return route;
}

export function checkRecipient(recipient: Recipient, route: Generator) {
  if (
    !recipient ||
    recipient.id !== route.id ||
    recipient.kind !== route.kind ||
    recipient.model !== route.model ||
    recipient.paid !== route.paid ||
    recipient.connection?.version !== route.connection?.version ||
    (recipient.profile ?? null) !== (route.profile ?? null)
  )
    throw new ApiError("stale_config");
  validateRecipient(recipient);
}

export function validateRecipient(recipient: Recipient) {
  if (
    !recipient ||
    !["api", "compatible", "plan", "local"].includes(recipient.kind) ||
    typeof recipient.id !== "string" ||
    !recipient.id.trim() ||
    typeof recipient.model !== "string" ||
    !recipient.model.trim() ||
    (recipient.profile != null && typeof recipient.profile !== "string") ||
    typeof recipient.paid !== "boolean" ||
    (recipient.kind !== "plan" &&
      (!Number.isSafeInteger(recipient.max_output_tokens) || recipient.max_output_tokens < 1)) ||
    (recipient.paid && (!Number.isSafeInteger(recipient.max_cost_micros) || recipient.max_cost_micros < 0))
  )
    throw new ApiError("invalid_response");
}

export function noResend(error: ApiError, submitted: boolean) {
  if (error.code === "offline") return false;
  if (["unknown_usage", "duplicate"].includes(error.code)) return true;
  return (
    submitted &&
    (error.status >= 500 ||
      [
        "network_error",
        "timeout",
        "provider",
        "invalid_output",
        "refused",
        "incomplete",
        "invalid_response",
        "unexpected_error",
      ].includes(error.code))
  );
}
