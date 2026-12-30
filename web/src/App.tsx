import { Component, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import {
  BookOpen,
  ChevronRight,
  CloudOff,
  History,
  LayoutGrid,
  LogOut,
  RefreshCw,
  Search,
  Settings2,
  Sun,
  TimerReset,
} from "lucide-react";
import { useAction, useData, api, demoMode } from "./api";
import { Brand } from "./Brand";
import { WorkspaceContext } from "./context";
import { useLocale, type Key } from "./i18n";
import { isReadyForReview, type ExclusionReceipt, type Route, type Session, type Today } from "./models";
import { Alert, LanguageButton, Loading } from "./ui";
import { SignIn } from "./Session";
import { Home } from "./Home";
import { Questions } from "./Questions";
import { KnowledgeBase } from "./Knowledge";
import { MemoryPage } from "./Memory";
import { Preferences } from "./Settings";
import { Finder } from "./Finder";
import { DeletionReceipts } from "./Exclusions";
import { useFocusViewport } from "./viewport";

const pages = [
  ["today", "today", Sun],
  ["questions", "questionsShort", History],
  ["knowledge", "knowledgeShort", BookOpen],
  ["review", "reviewShort", TimerReset],
  ["settings", "settingsShort", Settings2],
] as const;
function initialRoute(): Route {
  if (location.hash === "#settings/models") return { page: "settings", status: "models" };
  if (location.hash === "#settings/distillation") return { page: "settings", status: "distillation" };
  return { page: pages.find(([key]) => "#" + key === location.hash)?.[0] ?? "today" };
}
function Workspace({
  session,
  accept,
  reset,
}: {
  session: Session;
  accept: (value: Session) => void;
  reset: boolean;
}) {
  const [accessNotice, showNotice] = useState(reset);
  const { t, fmt, n, locale } = useLocale();
  const [route, setRoute] = useState<Route>(initialRoute);
  const visited = useRef(new Map<number, Route>());
  const index = useRef(Date.now());
  const [epoch, setEpoch] = useState(0);
  const [toast, notify] = useState<Key>();
  const [search, showSearch] = useState(false);
  const [receipts, setReceipts] = useState<ExclusionReceipt[]>([]);
  const [readerRevision, resetReader] = useState(0);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [network, setNetwork] = useState(navigator.onLine);
  const [captureLocale, setCaptureLocale] = useState(locale);
  const today = useData<Today>("/today", undefined, epoch, captureLocale);
  // A new, authorized daily list can retire questions without a rejected
  // write in this browser. Do not keep drafts for removed or replaced cards.
  const visible = useRef(new Map<string, string>());
  useLayoutEffect(() => {
    if (!today.data) {
      if (today.error?.status === 403 || today.error?.status === 404) setDrafts({});
      return;
    }
    const next = new Map(
      today.data.reviews.filter((r) => !r.grade && !r.stale).map((r) => [r.id, r.day + "/" + r.version_id]),
    );
    const retired = Array.from(visible.current).filter(([id, version]) => next.get(id) !== version);
    visible.current = next;
    if (retired.length)
      setDrafts((previous) => {
        const values = { ...previous };
        for (const [id] of retired) delete values[id];
        return values;
      });
  }, [today.data, today.error]);
  const { run, error, busy } = useAction();
  const disconnected = !network || today.error?.code === "network_error";
  const timer = useRef<number>(0);
  const title = useRef<HTMLHeadingElement>(null);
  const go = useCallback((next: Route) => {
    showSearch(false);
    // Only page names and opaque entry numbers belong in browser history.
    const hash = "#" + next.page;
    const previous = visited.current.get(history.state?.entry);
    if (!previous || JSON.stringify(previous) !== JSON.stringify(next) || location.hash !== hash) {
      const entry = ++index.current;
      visited.current.set(entry, next);
      if (visited.current.size > 50) visited.current.delete(visited.current.keys().next().value!);
      history.pushState({ entry }, "", hash);
    }
    setRoute(next);
  }, []);
  const refresh = useCallback(
    (message?: Key) => {
      setCaptureLocale(locale);
      setEpoch((v) => v + 1);
      if (message) {
        window.clearTimeout(timer.current);
        notify(message);
        timer.current = window.setTimeout(() => notify(undefined), 3500);
      }
    },
    [locale],
  );
  const logout = useCallback(() => {
    if (demoMode) {
      location.assign("/");
      return;
    }
    void run(() => api<Session>("/logout", {}), accept);
  }, [run, accept]);
  useEffect(() => {
    const nav = () => {
      showSearch(false);
      const prior = visited.current.get(history.state?.entry);
      const target = initialRoute();
      setRoute(prior?.page === target.page ? prior : target);
    };
    const find = (e: KeyboardEvent) => {
      if (
        !e.isComposing &&
        (e.ctrlKey || e.metaKey) &&
        e.key.toLowerCase() === "k" &&
        !document.querySelector("dialog[open]")
      ) {
        e.preventDefault();
        showSearch(true);
      }
    };
    const retry = () => {
      setNetwork(true);
      refresh();
    };
    const disconnect = () => setNetwork(false);
    const reload = () => {
      if (document.visibilityState === "visible") refresh();
    };
    window.addEventListener("popstate", nav);
    window.addEventListener("keydown", find);
    window.addEventListener("online", retry);
    window.addEventListener("offline", disconnect);
    document.addEventListener("visibilitychange", reload);
    const interval = window.setInterval(reload, 90000);
    return () => {
      window.removeEventListener("popstate", nav);
      window.removeEventListener("keydown", find);
      window.removeEventListener("online", retry);
      window.removeEventListener("offline", disconnect);
      document.removeEventListener("visibilitychange", reload);
      window.clearInterval(interval);
    };
  }, [refresh]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  useEffect(() => {
    document.title = t(route.page) + " · " + (session.demo ? t("demoLibrary") + " · " : "") + "拾问 Shiwen";
  }, [t, route.page, session.demo]);
  useEffect(() => {
    window.scrollTo(0, 0);
    if (route.id || route.topic || document.activeElement !== document.body)
      title.current?.focus({ preventScroll: true });
  }, [route]);
  const draft = useCallback(
    (id: string, value: string) =>
      setDrafts((previous) => {
        const next = { ...previous };
        if (value) next[id] = value;
        else delete next[id];
        return next;
      }),
    [],
  );
  function afterRemoval(kind: "knowledge" | "thread", items: ExclusionReceipt[]) {
    resetReader((value) => value + 1);
    setReceipts(items);
    go({ page: kind === "thread" ? "questions" : "knowledge" });
  }
  const reviews = today.data?.reviews.filter(isReadyForReview).length ?? 0;
  const lastSync = Math.max(0, ...(today.data?.coverage.map((item) => item.last_success ?? 0) ?? []));
  const snapshotsOnly =
    today.data?.coverage.length && today.data.coverage.every((item) => item.kind === "snapshot");
  const lastLabel = lastSync
    ? t("lastSync") + " " + fmt(lastSync)
    : t(snapshotsOnly ? "snapshotOnly" : "noSync");
  return (
    <WorkspaceContext.Provider
      value={{ session, today, route, go, refresh, epoch, logout, drafts, draft, afterRemoval }}
    >
      <div className="workspace">
        <a
          href="#content"
          onClick={(event) => {
            event.preventDefault();
            document.getElementById("content")?.focus();
          }}
          className="skip"
        >
          {t("skipToContent")}
        </a>
        <aside className="rail glass">
          <Brand />
          <button
            type="button"
            className="quick-find"
            aria-keyshortcuts="Meta+k Control+k"
            aria-haspopup="dialog"
            onClick={() => showSearch(true)}
          >
            <Search aria-hidden="true" size={18} />
            <span>{t("searchLibrary")}</span>
            <kbd>{/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl+"}K</kbd>
          </button>
          <nav aria-label={t("nav")}>
            {pages.map(([page, short, Icon]) => (
              <a
                key={page}
                href={"#" + page}
                title={t(page)}
                aria-current={page === route.page ? "page" : undefined}
                onClick={(event) => {
                  if (!event.ctrlKey && !event.metaKey && !event.shiftKey) {
                    event.preventDefault();
                    go({ page });
                  }
                }}
              >
                <Icon aria-hidden="true" size={20} />
                <span className="full">{t(page)}</span>
                <span className="compact">{t(short)}</span>
                {page === "today" && reviews > 0 && <span className="count-pill">{n(reviews)}</span>}
              </a>
            ))}
          </nav>
          <div className="rail-bottom">
            <button type="button" className="capture-note" onClick={() => go({ page: "settings" })}>
              <span className="row">
                <i className={"signal" + (disconnected ? " warning" : "")} />
                {t("server")} ·{" "}
                {t(disconnected ? "offline" : !today.data && today.loading ? "checking" : "online")}
              </span>
              <small>{lastLabel}</small>
            </button>
            <div className="profile">
              <LayoutGrid aria-hidden="true" size={18} />
              <strong>{t(session.demo ? "demoLibrary" : "privateLibrary")}</strong>
              <button
                type="button"
                className="icon"
                aria-label={t(session.demo ? "leaveDemo" : "logout")}
                title={t(session.demo ? "leaveDemo" : "logout")}
                disabled={busy}
                onClick={logout}
              >
                <LogOut aria-hidden="true" size={18} />
              </button>
            </div>
          </div>
        </aside>
        <main tabIndex={-1} id="content">
          <header className="page-heading">
            <div>
              <h1 ref={title} tabIndex={-1}>
                {t(route.page)}
              </h1>
              {route.page === "today" && today.data && <p>{fmt(today.data.day, "heading")}</p>}
            </div>
            <div className="row toolbar">
              {session.demo && (
                <a href="/" className="sample-label" aria-label={t("demoLibrary") + " · " + t("leaveDemo")}>
                  <span className="full">{t("demoLibrary")}</span>
                  <span className="short">{t("sampleShort")}</span>
                  <ChevronRight aria-hidden="true" size={14} />
                </a>
              )}
              <div className="glass head-tools">
                <LanguageButton />
                <button
                  type="button"
                  className="icon refresh"
                  aria-label={t("refresh")}
                  title={t("refresh")}
                  disabled={today.loading}
                  onClick={() => refresh()}
                >
                  <RefreshCw aria-hidden="true" size={17} className={today.loading ? "spin" : ""} />
                </button>
                <button
                  type="button"
                  className="icon search-mobile"
                  aria-label={t("searchLibrary")}
                  aria-haspopup="dialog"
                  onClick={() => showSearch(true)}
                >
                  <Search aria-hidden="true" size={19} />
                </button>
              </div>
            </div>
          </header>
          {disconnected ? (
            <div role="alert" className="notice alert">
              <CloudOff aria-hidden="true" size={20} />
              <span>{t("network_error")}</span>
              <button
                className="text"
                type="button"
                onClick={() => {
                  setNetwork(navigator.onLine);
                  refresh();
                }}
              >
                {t("retry")}
              </button>
            </div>
          ) : today.error ? (
            <Alert error={today.error} retry={today.refresh} />
          ) : null}
          <Alert error={error} />
          {accessNotice && (
            <div className="notice alert" role="alert">
              <span>{t("accessChanged")}</span>
              <button type="button" className="text" onClick={() => showNotice(false)}>
                {t("close")}
              </button>
            </div>
          )}
          {route.page === "today" ? (
            <Home />
          ) : route.page === "questions" ? (
            <Questions key={readerRevision} />
          ) : route.page === "knowledge" ? (
            <KnowledgeBase key={readerRevision} />
          ) : route.page === "review" ? (
            <MemoryPage />
          ) : (
            <Preferences />
          )}
          <footer>
            <span>
              {t("beijing")} · {lastLabel}
            </span>
            {session.demo && <span>{t("demoDetails")}</span>}
            <a href="./licenses.md" download="licenses.md">
              {t("licenses")}
            </a>
          </footer>
        </main>
        {search && <Finder close={() => showSearch(false)} />}
        {!!receipts.length && (
          <DeletionReceipts
            items={receipts}
            close={() => {
              setReceipts([]);
              requestAnimationFrame(() => title.current?.focus({ preventScroll: true }));
            }}
          />
        )}
        <div role="status" className="live">
          {toast && <span>{t(toast)}</span>}
        </div>
      </div>
    </WorkspaceContext.Provider>
  );
}
export function App() {
  useFocusViewport();
  const initial = useData<Session>("/session");
  const [current, set] = useState<Session>();
  const [expired, expire] = useState(false);
  const [generation, reset] = useState(0);
  const accept = useCallback((session: Session) => {
    set(session);
    expire(false);
    reset(0);
  }, []);
  useEffect(() => {
    function lock() {
      expire(true);
      set({
        authenticated: false,
        demo: demoMode,
        setup: false,
        code_required: false,
        has_demo: initial.data?.has_demo,
      });
    }
    const restrict = () => reset((value) => value + 1);
    window.addEventListener("shiwen-locked", lock);
    window.addEventListener("shiwen-access-changed", restrict);
    return () => {
      window.removeEventListener("shiwen-locked", lock);
      window.removeEventListener("shiwen-access-changed", restrict);
    };
  }, [initial.data]);
  const session = current ?? initial.data;
  if (!session)
    return (
      <main className="centered">
        {initial.error ? <Alert error={initial.error} retry={initial.refresh} /> : <Loading />}
      </main>
    );
  return session.authenticated ? (
    <Workspace key={generation} session={session} accept={accept} reset={generation > 0} />
  ) : (
    <SignIn session={session} accept={accept} expired={expired} />
  );
}
function ErrorPage() {
  const { t } = useLocale();
  return (
    <main className="centered">
      <Brand />
      <Alert>{t("unexpected_error")}</Alert>
      <button type="button" className="primary" onClick={() => location.reload()}>
        {t("reload")}
      </button>
    </main>
  );
}
export class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <ErrorPage /> : this.props.children;
  }
}
