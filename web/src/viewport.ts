import { useEffect } from "react";

// A resize can leave the caret outside a textarea's own scroll area. Measure
// wrapping without touching the selection, composition or native undo history.
function revealCaret(field: HTMLTextAreaElement) {
  if (!field.clientHeight || field.scrollHeight <= field.clientHeight) return;
  const index = field.selectionDirection === "backward" ? field.selectionStart : field.selectionEnd;
  if (!index || index === field.value.length) {
    field.scrollTop = index ? field.scrollHeight : 0;
    return;
  }
  const style = getComputedStyle(field);
  const copy = document.createElement("div");
  copy.inert = true;
  copy.setAttribute("aria-hidden", "true");
  Object.assign(copy.style, {
    position: "fixed",
    visibility: "hidden",
    pointerEvents: "none",
    top: "0",
    left: "0",
    width: field.clientWidth + "px",
    boxSizing: "border-box",
    padding: style.padding,
    whiteSpace: style.whiteSpace,
    overflowWrap: style.overflowWrap,
    wordBreak: style.wordBreak,
    font: style.font,
    lineHeight: style.lineHeight,
    letterSpacing: style.letterSpacing,
    direction: style.direction,
    tabSize: style.tabSize,
  });
  const text = document.createTextNode(field.value);
  copy.append(text);
  document.body.append(copy);
  try {
    const caret = new Range();
    caret.setStart(text, index);
    caret.collapse(true);
    const rect = caret.getBoundingClientRect();
    if (!rect.height) return;
    const center = rect.top - copy.getBoundingClientRect().top + rect.height / 2;
    const half = Math.min(field.clientHeight / 2, parseFloat(style.lineHeight) / 2 + 4);
    if (center - half < field.scrollTop) field.scrollTop = center - half;
    else if (center + half > field.scrollTop + field.clientHeight)
      field.scrollTop = center + half - field.clientHeight;
  } finally {
    copy.remove();
  }
}

// The keyboard can shrink just the visual viewport. Native dialogs sit above
// the document, so scroll the dialog itself, never the page behind it.
function revealFocus(node: HTMLElement, top: number, bottom: number) {
  if (node === document.body || node.closest(".rail") || node.tabIndex < 0) return;
  const dialog = node.closest<HTMLDialogElement>("dialog[open]");
  if (dialog) {
    const bounds = dialog.getBoundingClientRect();
    top = Math.max(top, bounds.top);
    bottom = Math.min(bottom, bounds.bottom);
  } else {
    const rail = document.querySelector<HTMLElement>(".rail");
    if (rail) {
      const style = getComputedStyle(rail);
      if (style.position === "fixed" && style.visibility !== "hidden")
        bottom = Math.min(bottom, rail.getBoundingClientRect().top);
    }
  }
  const box = node.getBoundingClientRect();
  top += 8;
  bottom -= 8;
  if (!box.height || box.height > bottom - top) return;
  const distance = box.top < top ? box.top - top : box.bottom > bottom ? box.bottom - bottom : 0;
  if (Math.abs(distance) >= 0.5) (dialog ?? window).scrollBy({ top: distance, behavior: "instant" });
}

export function useFocusViewport() {
  useEffect(() => {
    const screen = window.visualViewport;
    const root = document.documentElement;
    let frame = 0;
    let sizeChanged = false;
    const measure = () => {
      const top = screen?.offsetTop ?? 0;
      const height = screen?.height ?? window.innerHeight;
      // Do not reposition a modal while the reader pans a zoomed page.
      const reduced = (screen?.scale ?? 1) === 1 && height < window.innerHeight - 1;
      if (reduced) {
        root.style.setProperty("--keyboard-top", top + "px");
        root.style.setProperty("--keyboard-height", height + "px");
        root.style.setProperty("--typing-rail", "hidden");
      } else {
        root.style.removeProperty("--keyboard-top");
        root.style.removeProperty("--keyboard-height");
        root.style.removeProperty("--typing-rail");
      }
      const node = document.activeElement;
      if (node instanceof HTMLElement) revealFocus(node, top, top + height);
      if (sizeChanged && node instanceof HTMLTextAreaElement) revealCaret(node);
      sizeChanged = false;
    };
    const update = () => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(measure);
    };
    const resize = () => {
      sizeChanged = true;
      update();
    };
    const pan = () => {
      if (screen?.scale === 1) update();
    };
    // Some pointer activations leave focus on the document. Give the dialog a return target.
    const rememberButton = (event: MouseEvent) => {
      if (!(event.target instanceof Element)) return;
      const button = event.target.closest<HTMLButtonElement>('button[aria-haspopup="dialog"]');
      if (button && button !== document.activeElement) button.focus({ preventScroll: true });
    };
    document.addEventListener("click", rememberButton, true);
    document.addEventListener("focusin", update);
    window.addEventListener("resize", resize);
    screen?.addEventListener("resize", resize);
    screen?.addEventListener("scroll", pan);
    update();
    return () => {
      window.cancelAnimationFrame(frame);
      document.removeEventListener("click", rememberButton, true);
      document.removeEventListener("focusin", update);
      window.removeEventListener("resize", resize);
      screen?.removeEventListener("resize", resize);
      screen?.removeEventListener("scroll", pan);
      root.style.removeProperty("--keyboard-top");
      root.style.removeProperty("--keyboard-height");
      root.style.removeProperty("--typing-rail");
    };
  }, []);
}
