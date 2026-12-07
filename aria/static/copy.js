(() => {
  const FALLBACK_HINT = "Text markiert – mit Teilen/Kopieren übernehmen";
  const COPIED = "Kopiert ✓";

  const selectForManualCopy = (text) => {
    const area = document.createElement("textarea");
    area.value = String(text || "");
    area.readOnly = true;
    area.setAttribute("aria-label", FALLBACK_HINT);
    area.style.cssText = "position:fixed;left:-9999px;top:0;width:1px;height:1px;opacity:.01";
    document.body.appendChild(area);
    area.focus({preventScroll: true});
    area.select();
    area.setSelectionRange(0, area.value.length);
    return area;
  };

  const showFeedback = (button, message) => {
    if (!button) return;
    const label = button.querySelector("[data-copy-label]") || button;
    if (!label.dataset.copyOriginal) label.dataset.copyOriginal = label.textContent || "Kopieren";
    label.textContent = message;
    button.dataset.copyFeedback = message === COPIED ? "copied" : "manual";
    window.setTimeout(() => {
      label.textContent = label.dataset.copyOriginal || "Kopieren";
      delete button.dataset.copyFeedback;
    }, 2400);
  };

  window.ariaCopyText = async (text, button = null) => {
    const value = String(text ?? "");
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(value);
        showFeedback(button, COPIED);
        return {copied: true, method: "clipboard"};
      }
    } catch (_) { /* continue with the tap-safe fallback */ }
    const area = selectForManualCopy(value);
    let copied = false;
    try { copied = document.execCommand("copy") === true; } catch (_) { copied = false; }
    if (copied) {
      area.remove();
      showFeedback(button, COPIED);
      return {copied: true, method: "execCommand"};
    }
    showFeedback(button, FALLBACK_HINT);
    return {copied: false, method: "selection", selection: area};
  };

  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-copy-text]");
    if (!button) return;
    event.preventDefault();
    void window.ariaCopyText(button.dataset.copyText || "", button);
  });
})();
