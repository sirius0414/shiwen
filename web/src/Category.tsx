import { useState } from "react";
import { useLocale } from "./i18n";

export type Categories = { domains: string[]; scenes: string[] };
type Props = {
  choices?: string[];
  kind: "domain" | "scene";
  name: string;
  initial?: string;
  allowCustom?: boolean;
};

export function CategoryField({ kind, name, initial = "", choices = [], allowCustom = false }: Props) {
  const { t, category } = useLocale();
  let custom = "custom";
  while (choices.includes(custom) || initial === custom) custom += "-";
  const [value, choose] = useState(initial);
  const [manual, write] = useState("");
  const options = Array.from(new Set(choices.concat(initial).filter(Boolean)));
  const localized = options.map((value) => category(value));
  const selected = value === custom && allowCustom;
  const missing = !options.length || (!value && !!manual);
  const title = allowCustom && kind === "domain" ? "focus" : kind;
  if (missing)
    return (
      <label>
        {t(title)}
        <input
          maxLength={100}
          name={name}
          autoComplete="off"
          value={manual}
          onChange={(event) => write(event.target.value)}
        />
      </label>
    );
  return (
    <div className="field">
      <label>
        {t(title)}
        <select
          value={value}
          name={selected ? undefined : name}
          onChange={(event) => choose(event.target.value)}
        >
          <option value="">{t(allowCustom ? "noPriority" : kind === "scene" ? "all" : "allDomains")}</option>
          {options.map((raw, index) => {
            const title = localized[index];
            return (
              <option key={raw} value={raw}>
                {title !== raw && (allowCustom || localized.filter((item) => item === title).length > 1)
                  ? title + " · " + raw
                  : title}
              </option>
            );
          })}
          {allowCustom && !options.includes(custom) && <option value={custom}>{t("customValue")}</option>}
        </select>
      </label>
      {selected && (
        <label>
          {t("customValue")}
          <input
            name={name}
            autoComplete="off"
            required
            maxLength={100}
            value={manual}
            onChange={(e) => write(e.target.value)}
          />
        </label>
      )}
    </div>
  );
}
