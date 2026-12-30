import { createContext, useContext, useLayoutEffect, useMemo, useState, type ReactNode } from "react";
import { noHistoryReader, type Locale, type Source } from "./models";
import { common } from "./strings/common";
import { fileCatalog } from "./strings/catalog";
import { compare } from "./strings/compare";
import { preview } from "./strings/preview";
import { topic } from "./strings/topic";
import { onboarding } from "./strings/onboarding";
import { aid } from "./strings/aid";
import { insights } from "./strings/insights";
import { study } from "./strings/study";
import { feedback } from "./strings/feedback";
import { library } from "./strings/library";
import { settings } from "./strings/settings";
import { distillation } from "./strings/distillation";
import { connections } from "./strings/connections";
import { categories, labels } from "./strings/labels";

type Pair = readonly [string, string];
export const words = {
  ...common,
  ...fileCatalog,
  ...compare,
  ...aid,
  ...onboarding,
  ...study,
  ...feedback,
  ...library,
  ...settings,
  ...distillation,
  ...connections,
  ...preview,
  ...topic,
  ...insights,
} as const satisfies Record<string, Pair>;
export type Key = keyof typeof words;
const translations: Readonly<Record<Key, Pair>> = words;
type Theme = "system" | "light" | "dark";
type Preferences = { locale: Locale; theme: Theme; solid: boolean; still: boolean };
export const zone = "Asia/Shanghai";
export function shift(day: string, delta: number) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + delta);
  return date.toISOString().slice(0, 10);
}
export function midnight(day: string) {
  return Date.parse(day + "T00:00:00+08:00") / 1000;
}
export function dayOf(seconds: number) {
  return new Date((seconds + 28800) * 1000).toISOString().slice(0, 10);
}
function deviceLocale(): Locale {
  const languages = navigator.languages?.length ? navigator.languages : [navigator.language];
  for (const language of languages) {
    if (/^zh(-Hans|-CN|-SG|$)/i.test(language)) return "zh-CN";
    if (/^en(-|$)/i.test(language)) return "en";
  }
  return "en";
}
const prefKey = "shiwen.appearance.v1";
function initialPreferences(): Preferences {
  const defaults: Preferences = { locale: deviceLocale(), theme: "system", solid: false, still: false };
  try {
    const options = JSON.parse(localStorage.getItem(prefKey) || "{}");
    if (options.locale === "zh-CN" || options.locale === "en") defaults.locale = options.locale;
    if (["system", "light", "dark"].includes(options.theme)) defaults.theme = options.theme;
    defaults.solid = options.solid === true;
    defaults.still = options.still === true;
  } catch {
    /* Storage may be disabled. */
  }
  return defaults;
}
function translator(locale: Locale) {
  const zh = locale === "zh-CN";
  const intl = new Intl.NumberFormat(locale);
  const n = (value: number) => intl.format(value);
  const t = (key: Key, vars?: Record<string, number | string>) => {
    const message = (Object.hasOwn(translations, key) ? translations[key] : translations.unknown)[zh ? 0 : 1];
    return vars
      ? message.replace(/\{(\w+)\}/g, (_, name) =>
          typeof vars[name] === "number" ? n(vars[name]) : String(vars[name]),
        )
      : message;
  };
  const matches = (list: { total: number; limited?: boolean }) =>
    list.limited ? t("atLeast", { number: list.total }) : n(list.total);
  const label = (value: string | null | undefined, fallback?: string) => {
    const pair = value && Object.hasOwn(labels, value) ? labels[value as keyof typeof labels] : null;
    return pair
      ? pair[zh ? 0 : 1]
      : value && Object.hasOwn(words, value)
        ? t(value as Key)
        : (fallback ?? t("unknown"));
  };
  const category = (value: string, manual = false) => {
    if (manual || !value) return value;
    return categories.find(([cn, en]) => value === cn || value === en)?.[zh ? 0 : 1] ?? value;
  };
  const count = (value: number, cn: string, en: string, plural = en + "s") =>
    n(value) + (zh ? cn : " " + (value === 1 ? en : plural));
  const patterns: Record<string, Intl.DateTimeFormatOptions> = {
    day: { year: "numeric", month: "short", day: "numeric" },
    heading: { month: "long", day: "numeric", weekday: "long" },
    short: { month: "short", day: "numeric" },
    clock: { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" },
    time: { hour: "2-digit", minute: "2-digit", hourCycle: "h23" },
    timestamp: { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" },
    exact: {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    },
  };
  const formats = Object.fromEntries(
    Object.entries(patterns).map(([key, options]) => [
      key,
      new Intl.DateTimeFormat(locale, { timeZone: zone, ...options }),
    ]),
  );
  const fmt = (
    date: string | number | null | undefined,
    pattern: "day" | "short" | "heading" | "timestamp" | "time" | "exact" | "clock" = "timestamp",
  ) => {
    if (date == null || date === "") return t("unknownTime");
    const ms = typeof date === "string" ? Date.parse(date + "T12:00:00+08:00") : date * 1000;
    const formatter = formats[pattern];
    return Number.isFinite(ms) && formatter ? formatter.format(ms) : t("unknownTime");
  };
  function recordTime(
    at: number | null | undefined,
    precision: string | null | undefined,
    pattern: Parameters<typeof fmt>[1] = "timestamp",
    day?: string | null,
  ) {
    if (precision === "boundary") return label("boundary");
    if (at == null || day === null || (precision != null && precision !== "message" && precision !== "turn"))
      return t("unknownTime");
    const time = fmt(at, pattern);
    return precision === "turn" ? t("approximateTime", { time }) : time;
  }
  const pct = (p: number) => new Intl.NumberFormat(locale, { style: "percent" }).format(p);
  const recordSource = (source: Source) =>
    noHistoryReader(source) ? t(source) + " · " + t("savedMaterial") : t(source);
  return { locale, zh, t, n, fmt, recordTime, recordSource, pct, label, count, category, matches };
}
const Context = createContext<
  | (ReturnType<typeof translator> & { preferences: Preferences; update: (p: Partial<Preferences>) => void })
  | null
>(null);
export function LanguageProvider({ children }: { children: ReactNode }) {
  const [preferences, set] = useState(initialPreferences);
  const value = useMemo(
    () => ({
      ...translator(preferences.locale),
      preferences,
      update: (p: Partial<Preferences>) => {
        set((prev) => ({ ...prev, ...p }));
        try {
          const stored = JSON.parse(localStorage.getItem(prefKey) || "{}");
          localStorage.setItem(prefKey, JSON.stringify({ ...stored, ...p }));
        } catch {
          /* Keep preferences in memory for this visit. */
        }
      },
    }),
    [preferences],
  );
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.lang = preferences.locale;
    const dark = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      root.dataset.theme =
        preferences.theme === "system" ? (dark.matches ? "dark" : "light") : preferences.theme;
    };
    apply();
    dark.addEventListener("change", apply);
    const glass =
      CSS.supports("backdrop-filter", "blur(1px)") || CSS.supports("-webkit-backdrop-filter", "blur(1px)");
    root.dataset.solid = String(preferences.solid || !glass);
    root.dataset.still = String(preferences.still);
    return () => dark.removeEventListener("change", apply);
  }, [preferences]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
export function useLocale() {
  const value = useContext(Context);
  if (!value) throw Error("LanguageProvider");
  return value;
}
