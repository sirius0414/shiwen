import { KeyRound, LogOut, ShieldCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api, useAction } from "./api";
import { useWorkspace } from "./context";
import { useLocale } from "./i18n";
import { Alert, Dialog } from "./ui";

type Task = "password" | "logout-others";
type Revocations = { revoked: number };
function AccountChange({
  action,
  close,
  done,
}: {
  action: Task;
  close: () => void;
  done: (value: Revocations) => void;
}) {
  const { t } = useLocale();
  const { run, error, busy } = useAction();
  const [mismatch, flag] = useState(false);
  const change = action === "password";
  const title = t(change ? "changePassword" : "endOthers");
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const password = form.get("password");
    const newPassword = form.get("new_password");
    if (change && newPassword !== form.get("confirm")) {
      flag(true);
      return;
    }
    flag(false);
    const body = change ? { password, new_password: newPassword } : { password };
    void run(() => api<Revocations>("/account/" + action, body), done);
  }
  return (
    <Dialog
      title={title}
      close={() => {
        if (!busy) close();
      }}
    >
      <form className="stack" onSubmit={submit}>
        <p className="subtext">{t("sessionWarning")}</p>
        <label>
          {t("currentPassword")}
          <input
            name="password"
            type="password"
            required
            minLength={12}
            maxLength={256}
            autoComplete="current-password"
          />
        </label>
        {change && (
          <>
            <label>
              {t("newPassword")}
              <input
                name="new_password"
                type="password"
                minLength={12}
                maxLength={256}
                required
                autoComplete="new-password"
                onInput={() => flag(false)}
              />
              <small>{t("passwordHint")}</small>
            </label>
            <label>
              {t("confirmNewPassword")}
              <input
                name="confirm"
                type="password"
                minLength={12}
                maxLength={256}
                required
                autoComplete="new-password"
                onInput={() => flag(false)}
              />
            </label>
          </>
        )}
        {mismatch ? <Alert>{t("passwordMatch")}</Alert> : <Alert error={error} />}
        <div className="buttons end">
          <button type="button" className="secondary" data-initial disabled={busy} onClick={close}>
            {t("cancel")}
          </button>
          <button type="submit" className="danger" disabled={busy}>
            {busy ? t("pending") : title}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

export function AccountSecurity({ count }: { count: number }) {
  const { t, n } = useLocale();
  const { refresh } = useWorkspace();
  const [action, set] = useState<Task>();
  const [complete, result] = useState<Revocations>();
  function begin(task: Task) {
    result(undefined);
    set(task);
  }
  function finish(value: Revocations) {
    set(undefined);
    result(value);
    refresh();
  }
  return (
    <details className="account">
      <summary>
        <ShieldCheck size={17} aria-hidden="true" />
        {t("securityTitle")} · {n(count)}
      </summary>
      <section className="stack">
        <h2>{t("securityActions")}</h2>
        <p className="subtext">{t("sessionWarning")}</p>
        <div className="buttons">
          <button
            type="button"
            className="secondary"
            aria-haspopup="dialog"
            onClick={() => begin("password")}
          >
            <KeyRound size={16} aria-hidden="true" />
            {t("changePassword")}
          </button>
          <button
            type="button"
            className="text"
            aria-haspopup="dialog"
            onClick={() => begin("logout-others")}
          >
            <LogOut size={16} aria-hidden="true" />
            {t("endOthers")}
          </button>
        </div>
        <div role="status">{complete && t("endedSessions", { count: complete.revoked })}</div>
      </section>
      {action && <AccountChange action={action} close={() => set(undefined)} done={finish} />}
    </details>
  );
}
