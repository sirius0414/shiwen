import { useState, type FormEvent } from "react";
import { ArrowRight, BookOpen, Eye, EyeOff, LockKeyhole } from "lucide-react";
import { api, useAction } from "./api";
import { Brand, BookArt } from "./Brand";
import { OpenLibrary } from "./Onboarding";
import { useLocale } from "./i18n";
import type { Session } from "./models";
import { Alert, LanguageButton } from "./ui";

export function SignIn({
  session,
  accept,
  expired,
}: {
  session: Session;
  accept: (s: Session) => void;
  expired: boolean;
}) {
  const { t } = useLocale();
  const { setup, code_required } = session;
  const [visible, show] = useState(false);
  const [mismatch, setMismatch] = useState(false);
  const { busy, error, run } = useAction();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const password = String(data.get("password"));
    if (setup && data.get("confirm") !== password) {
      setMismatch(true);
      return;
    }
    setMismatch(false);
    const details = setup && code_required ? { password, code: data.get("code") } : { password };
    void run(() => api<Session>(setup ? "/setup" : "/login", details), accept);
  }
  return (
    <main className="signin">
      <div className="signin-shell">
        <div className="between signin-bar">
          <Brand />
          <LanguageButton />
        </div>
        <section className="illustrated">
          <BookArt />
          <h2>{t("intro")}</h2>
          <p>{t("introSub")}</p>
        </section>
        <section className="signin-form">
          {session.temporary ? (
            <>
              <div className="row eyebrow">
                <BookOpen aria-hidden="true" size={16} />
                {t("demoLibrary")}
              </div>
              <h1>{t("temporaryTitle")}</h1>
              <p className="muted">{t("temporaryHelp")}</p>
              <div className="stack temporary-launch">
                <a href="/demo/" className="primary">
                  {t("returnSample")}
                  <ArrowRight aria-hidden="true" size={17} />
                </a>
                <details>
                  <summary>{t("startPersonal")}</summary>
                  <p className="subtext">{t("setupCommands")}</p>
                  <code className="code">python -m shiwen init --db library.sqlite3</code>
                  <code className="code">python -m shiwen serve --db library.sqlite3</code>
                </details>
              </div>
            </>
          ) : (
            <>
              <div className="row eyebrow">
                <LockKeyhole aria-hidden="true" size={15} />
                {t("privateLibrary")}
              </div>
              <h1>{t(setup ? "setup" : "welcome")}</h1>
              <p className="muted">{t(setup ? "setupHelp" : "signInHelp")}</p>
              {(setup || (session.has_demo && !session.demo)) && (
                <div className="entry-links">
                  {session.has_demo && !session.demo && (
                    <a href="/demo/" className="text">
                      <BookOpen aria-hidden="true" size={17} />
                      {t("tryDemo")}
                    </a>
                  )}
                  {setup && <OpenLibrary />}
                  {session.has_demo && !session.demo && <small>{t("demoDetails")}</small>}
                </div>
              )}
              <form className="stack" onSubmit={submit}>
                {setup && code_required && (
                  <label>
                    {t("code")}
                    <input name="code" autoComplete="off" required />
                    <small>{t("codeHelp")}</small>
                  </label>
                )}
                <div className="field">
                  <label htmlFor="password">{t("password")}</label>
                  <div className="password">
                    <input
                      id="password"
                      autoComplete={setup ? "new-password" : "current-password"}
                      name="password"
                      type={visible ? "text" : "password"}
                      required
                      minLength={setup ? 12 : 1}
                      maxLength={256}
                    />
                    <button
                      className="icon"
                      type="button"
                      aria-label={t(visible ? "hidePassword" : "showPassword")}
                      onClick={() => show(!visible)}
                    >
                      {visible ? (
                        <EyeOff aria-hidden="true" size={18} />
                      ) : (
                        <Eye aria-hidden="true" size={18} />
                      )}
                    </button>
                  </div>
                  {setup && <small>{t("passwordHint")}</small>}
                </div>
                {setup && (
                  <label>
                    {t("passwordConfirm")}
                    <input
                      name="confirm"
                      type={visible ? "text" : "password"}
                      autoComplete="new-password"
                      required
                      maxLength={256}
                      onInput={() => setMismatch(false)}
                    />
                  </label>
                )}
                {mismatch ? (
                  <Alert>{t("passwordMatch")}</Alert>
                ) : error ? (
                  <Alert error={error}>
                    {error.status === 401 ? t(setup ? "invalid_code" : "invalid_credentials") : undefined}
                  </Alert>
                ) : (
                  expired && <Alert>{t("unauthorized")}</Alert>
                )}
                <button className="primary" disabled={busy}>
                  {t(busy ? "pending" : setup ? "start" : "enter")}
                  <ArrowRight aria-hidden="true" size={18} />
                </button>
              </form>
            </>
          )}
        </section>
      </div>
    </main>
  );
}
