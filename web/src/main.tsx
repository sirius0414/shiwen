import { createRoot } from "react-dom/client";
import { App, Boundary } from "./App";
import { LanguageProvider } from "./i18n";
import "./styles/base.css";
import "./styles/shell.css";
import "./styles/study.css";
import "./styles/library.css";
import "./styles/settings.css";

createRoot(document.getElementById("root")!).render(
  <LanguageProvider>
    <Boundary>
      <App />
    </Boundary>
  </LanguageProvider>,
);
