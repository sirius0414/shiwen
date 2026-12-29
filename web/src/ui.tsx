import { AlertCircle, ChevronLeft, ChevronRight, Globe2, LoaderCircle, Search, X } from "lucide-react";
import { useLayoutEffect, useId, useRef, type ReactNode } from "react";
import { explanation, type ApiError, type Resource } from "./api";
import { useLocale } from "./i18n";

export function LanguageButton() {
  const { t, zh, update } = useLocale();
  return (
    <button
      type="button"
      className="quiet lang"
      aria-label={t("languageSwitch")}
      onClick={() => update({ locale: zh ? "en" : "zh-CN" })}
    >
      <Globe2 aria-hidden="true" size={17} />
      <span className="lang-full" lang={zh ? "en" : "zh-CN"}>
        {zh ? "English" : "简体中文"}
      </span>
      <span className="lang-short" aria-hidden="true" lang={zh ? "en" : "zh-CN"}>
        {zh ? "English" : "中文"}
      </span>
    </button>
  );
}
export function Alert({
  error,
  retry,
  children,
}: {
  error?: ApiError;
  retry?: () => void;
  children?: ReactNode;
}) {
  const { t } = useLocale();
  if (!error && !children) return null;
  return (
    <div className="notice alert" role="alert">
      <AlertCircle aria-hidden="true" size={19} />
      <span>{children || t(explanation(error!))}</span>
      {retry && (
        <button type="button" className="text" onClick={retry}>
          {t("retry")}
        </button>
      )}
    </div>
  );
}
export function Loading() {
  const { t } = useLocale();
  return (
    <div className="loading" role="status">
      <LoaderCircle aria-hidden="true" size={20} className="spin" />
      {t("loading")}
    </div>
  );
}
export function Result<T>({
  resource,
  children,
}: {
  resource: Resource<T>;
  children: (value: T) => ReactNode;
}) {
  if (resource.error) return <Alert error={resource.error} retry={resource.refresh} />;
  if (!resource.data) return <Loading />;
  return children(resource.data);
}
export function Empty({ title, children, icon }: { title: string; children?: ReactNode; icon?: ReactNode }) {
  return (
    <section className="empty" role="status">
      {icon}
      <h3>{title}</h3>
      {children}
    </section>
  );
}
export function Dialog({
  title,
  close,
  children,
  large = false,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
  large?: boolean;
}) {
  const id = useId();
  const ref = useRef<HTMLDialogElement>(null);
  const { t } = useLocale();
  useLayoutEffect(() => {
    const el = ref.current!;
    const origin = document.activeElement;
    el.showModal();
    el.querySelector<HTMLElement>("[data-initial]")?.focus();
    return () => {
      el.close();
      if (origin instanceof HTMLElement && origin.isConnected) origin.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog
      aria-labelledby={id}
      ref={ref}
      className={large ? "large" : ""}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.nativeEvent.isComposing && !event.defaultPrevented) {
          event.preventDefault();
          event.stopPropagation();
          close();
        }
      }}
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      <div className="dialog-body">
        <div className="between wrap dialog-head">
          <h2 id={id}>{title}</h2>
          <div className="row">
            <LanguageButton />
            <button type="button" aria-label={t("close")} onClick={close} className="icon">
              <X aria-hidden="true" size={20} />
            </button>
          </div>
        </div>
        {children}
      </div>
    </dialog>
  );
}
export function SearchInput({
  value,
  set,
  send,
  label,
  placeholder,
  initial = false,
}: {
  value: string;
  set: (value: string) => void;
  send?: () => void;
  label?: string;
  placeholder?: string;
  initial?: boolean;
}) {
  const { t } = useLocale();
  return (
    <form
      role="search"
      aria-label={label ?? t("searchLibrary")}
      className="search-field"
      onSubmit={(event) => {
        event.preventDefault();
        send?.();
      }}
    >
      <Search aria-hidden="true" size={18} />
      <input
        type="search"
        aria-label={label ?? t("searchLibrary")}
        placeholder={placeholder ?? t("searchHint")}
        value={value}
        maxLength={512}
        onChange={(event) => set(event.currentTarget.value)}
        data-initial={initial ? "" : undefined}
        autoComplete="off"
      />
      <button type="submit" className="text">
        {t("search")}
      </button>
    </form>
  );
}
export function Pager({
  offset,
  limit,
  total,
  change,
  jump,
}: {
  offset: number;
  limit: number;
  total: number;
  change: (offset: number) => void;
  jump?: (current: number, pages: number) => ReactNode;
}) {
  const { t, n } = useLocale();
  if (total <= limit && !offset) return null;
  return (
    <div className="row pager">
      <button
        type="button"
        className="icon"
        aria-label={t("previous")}
        disabled={!offset}
        onClick={() => change(Math.max(0, offset - limit))}
      >
        <ChevronLeft aria-hidden="true" />
      </button>
      {jump?.(Math.floor(offset / limit) + 1, Math.max(1, Math.ceil(total / limit))) ?? (
        <span>
          {n(Math.floor(offset / limit) + 1)} / {n(Math.max(1, Math.ceil(total / limit)))}
        </span>
      )}
      <button
        type="button"
        className="icon"
        aria-label={t("next")}
        disabled={offset + limit >= total}
        onClick={() => change(offset + limit)}
      >
        <ChevronRight aria-hidden="true" />
      </button>
    </div>
  );
}
export function Back({ onClick }: { onClick: () => void }) {
  const { t } = useLocale();
  return (
    <button className="text back" type="button" onClick={onClick}>
      <ChevronLeft aria-hidden="true" size={17} />
      {t("back")}
    </button>
  );
}
export function Text({ children }: { children?: string | null }) {
  return (
    <p dir="auto" className="prose">
      {children}
    </p>
  );
}
