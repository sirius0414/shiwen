import { ArrowRight, ArrowUpRight, BookOpen, Check, ChevronRight, Server } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useData } from "./api";
import { useWorkspace } from "./context";
import { deviceState } from "./deviceState";
import { useLocale } from "./i18n";
import { noHistoryReader, type Source, type Admin, type Knowledge, type List } from "./models";
import { Alert, Dialog, Result } from "./ui";

// Open a separate trusted server without transmitting forms, passwords or pairing material.
export function OpenLibrary() {
  const { t } = useLocale();
  const [dialog, show] = useState(false);
  const [invalid, error] = useState(false);
  function close() {
    show(false);
    error(false);
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    try {
      const target = new URL(String(new FormData(event.currentTarget).get("address")).trim());
      if (
        target.protocol !== "https:" ||
        target.username ||
        target.password ||
        target.pathname !== "/" ||
        target.search ||
        target.hash ||
        target.origin === location.origin
      )
        throw Error();
      const anchor = document.createElement("a");
      anchor.href = target.origin;
      anchor.referrerPolicy = "no-referrer";
      anchor.rel = "noreferrer";
      anchor.click();
    } catch {
      error(true);
    }
  }
  return (
    <>
      <button type="button" className="text" aria-haspopup="dialog" onClick={() => show(true)}>
        {t("openExisting")}
        <ArrowUpRight aria-hidden="true" size={16} />
      </button>
      {dialog && (
        <Dialog title={t("otherServer")} close={close}>
          <form className="stack" onSubmit={submit}>
            <p>{t("trustedServer")}</p>
            <label>
              {t("serverAddress")}
              <input
                type="url"
                name="address"
                autoComplete="off"
                inputMode="url"
                autoCapitalize="none"
                spellCheck={false}
                required
                onInput={() => error(false)}
              />
            </label>
            <small>{t("serverAddressHelp")}</small>
            {invalid && <Alert>{t("addressIssue")}</Alert>}
            <div className="buttons end">
              <button type="button" className="secondary" data-initial onClick={close}>
                {t("cancel")}
              </button>
              <button className="primary">{t("openServer")}</button>
            </div>
          </form>
        </Dialog>
      )}
    </>
  );
}

export function FirstSteps({ data, create }: { data: Admin; create: (kind: Source) => void }) {
  const { session, go, epoch } = useWorkspace();
  const { t, n, fmt } = useLocale();
  const scopes = data.scopes.filter((scope) => scope.enabled);
  const available = scopes.filter((s) => !noHistoryReader(s.kind));
  const historyOnly = !!scopes.length && !available.length;
  const snapshotsOnly = !!available.length && available.every((s) => s.kind === "snapshot");
  const capture = data.devices
    .filter(
      (device) =>
        device.permissions.includes("sync") &&
        device.scope_ids.some((id) => available.some((s) => s.id === id)),
    )
    .map(deviceState);
  const active = capture.includes("paired");
  const guide = !scopes.length
    ? "scopeGuide"
    : historyOnly
      ? "historyGuide"
      : active
        ? snapshotsOnly
          ? "snapshotStep"
          : "deviceReady"
        : capture.includes("pending")
          ? "devicePendingGuide"
          : capture.includes("expired")
            ? "deviceExpiredGuide"
            : "deviceGuide";
  const latest = Math.max(
    0,
    ...data.coverage.filter((c) => !noHistoryReader(c.kind)).map((c) => c.last_success ?? 0),
  );
  const [open, expand] = useState(!active && !latest);
  const entries = useData<List<Knowledge>>(open && scopes.length ? "/knowledge" : null, { limit: 1 }, epoch);
  if (session.demo) return null;
  return (
    <details className="guide" open={open} onToggle={(event) => expand(event.currentTarget.open)}>
      <summary>{t("stepGuide")}</summary>
      <ol className="setup-steps">
        <li>
          <h3>
            {t("accountStep")} <Check size={16} aria-hidden="true" />
          </h3>
          <p>{t("accountReady")}</p>
          {session.has_demo && (
            <a href="/demo/" className="text">
              <BookOpen aria-hidden="true" size={16} />
              {t("tryDemo")}
            </a>
          )}
        </li>
        <li>
          <h3>{t("targetStep")}</h3>
          <p>{t("firstGuide")}</p>
          <details>
            <summary>{t("whichHost")}</summary>
            <p>{t("sameHost")}</p>
            <p>{t("remoteHost")}</p>
            <OpenLibrary />
          </details>
        </li>
        <li>
          <h3>{t("scopeStep")}</h3>
          <p>{t(guide)}</p>
          {(historyOnly || snapshotsOnly) && (
            <small>
              {t("snapshotChoose")} {t("snapshotHelp")}
            </small>
          )}
          <div className="buttons">
            {(!scopes.length || historyOnly) && (
              <button
                type="button"
                className="text"
                aria-haspopup="dialog"
                onClick={() => create(historyOnly ? "snapshot" : "codex")}
              >
                {t(historyOnly ? "addSnapshot" : "chooseSource")}
                <ChevronRight aria-hidden="true" size={16} />
              </button>
            )}
            {available.length > 0 && (
              <button
                type="button"
                className="text"
                onClick={() => go({ page: "settings", status: "devices" })}
              >
                {t("connectDevice")}
                <ChevronRight aria-hidden="true" size={16} />
              </button>
            )}
          </div>
        </li>
        <li>
          <h3>{t("studyStep")}</h3>
          <p>{t("syncGuide")}</p>
          <small>
            {t("dailyChoices", { limit: data.config.limit, minutes: data.config.minutes })} ·{" "}
            {t("backgroundShort")} {t(data.config.background ? "enabled" : "disabled")}
          </small>
          <div className="buttons">
            <button
              type="button"
              className="text"
              onClick={() => go({ page: "settings", status: "schedule" })}
            >
              {t("chooseSchedule")}
              <ChevronRight aria-hidden="true" size={16} />
            </button>
            <button type="button" className="text" onClick={() => go({ page: "settings", status: "models" })}>
              {t("chooseModels")}
              <ChevronRight aria-hidden="true" size={16} />
            </button>
          </div>
        </li>
      </ol>
      {open && scopes.length > 0 && (
        <section className="welcome-outcome">
          <h3 className="row">
            <Server size={17} aria-hidden="true" />
            {t("checkResult")}
          </h3>
          {!historyOnly && (
            <small>{latest ? t("lastSync") + " · " + fmt(latest, "exact") : t("noSync")}</small>
          )}
          {data.jobs.some((job) => job.state === "blocked" || job.state === "failed") && (
            <button className="text" type="button" onClick={() => go({ page: "settings", status: "jobs" })}>
              {t("checkJobs")}
              <ArrowRight size={16} aria-hidden="true" />
            </button>
          )}
          <Result resource={entries}>
            {(value) => {
              const first = value.items[0];
              return first ? (
                <>
                  <p>{t("storedCount", { count: n(value.total) })}</p>
                  <button
                    type="button"
                    className="list-link"
                    onClick={() => go({ page: "knowledge", id: first.id })}
                  >
                    <span dir="auto">{first.question}</span>
                    <ArrowRight aria-hidden="true" size={17} />
                  </button>
                </>
              ) : (
                <p>
                  {t(
                    historyOnly
                      ? "noHistoryMaterials"
                      : snapshotsOnly
                        ? "snapshotHelp"
                        : latest
                          ? "emptyAfterSync"
                          : "awaitDesktop",
                  )}
                </p>
              );
            }}
          </Result>
        </section>
      )}
    </details>
  );
}
