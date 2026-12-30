import { ShieldCheck } from "lucide-react";
import { useLocale } from "./i18n";
import type { Recipient } from "./generation";
import type { Locale } from "./models";
import "./styles/feedback.css";

export function recipientName(route: Recipient) {
  if (route.connection) return [route.connection.label, route.connection.base_url, route.model].join(" · ");
  return [route.id, route.profile, route.model === route.id ? null : route.model].filter(Boolean).join(" · ");
}

export function RecipientInfo({ route, language }: { route: Recipient; language: Locale }) {
  const { t, locale } = useLocale();
  const price = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    currencyDisplay: "code",
    maximumFractionDigits: 6,
  });
  return (
    <div className="feedback-route stack tight">
      <span className="row">
        <ShieldCheck aria-hidden="true" size={18} />
        {t("previewRecipient")} · {t(`route_${route.kind}`)}
      </span>
      <bdi>{recipientName(route)}</bdi>
      <small>
        {t("compareLanguage")} · {language === "zh-CN" ? "简体中文" : "English"}
        {route.kind !== "plan" && " · " + t("compareTokens", { count: route.max_output_tokens })}
      </small>
      {route.paid && (
        <strong>{t("compareCost", { cost: price.format(route.max_cost_micros / 1_000_000) })}</strong>
      )}
      {!route.paid && route.kind !== "plan" && route.kind !== "local" && (
        <small>{t("feedbackUnmetered")}</small>
      )}
      {route.kind === "plan" && (
        <small>
          {t("previewPlan")}{" "}
          <a href="https://chatgpt.com/settings/usage" target="_blank" rel="noopener noreferrer">
            {t("planUsage")}
          </a>
        </small>
      )}
    </div>
  );
}
