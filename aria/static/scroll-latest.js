(function () {
  function create(options) {
    const container = options.container;
    const button = options.button;
    const phoneMode = options.phoneMode || (() => false);
    const latestElement = options.latestElement || (() => container?.lastElementChild || null);
    const phoneAnchor = options.phoneAnchor || null;
    const avoidElements = options.avoidElements || (() => []);
    let pinned = true;
    const atLatest = () => {
      if (!container) return true;
      if (phoneMode()) {
        const latest = latestElement();
        if (!latest) return true;
        const viewport = window.visualViewport;
        const bottom = viewport ? viewport.offsetTop + viewport.height : window.innerHeight;
        return latest.getBoundingClientRect().bottom <= bottom + 12;
      }
      return container.scrollHeight - container.scrollTop - container.clientHeight <= 12;
    };
    const update = () => {
      if (!button) return;
      const show = !atLatest();
      button.hidden = !show;
      button.setAttribute("aria-hidden", show ? "false" : "true");
      if (show) {
        const rect = button.getBoundingClientRect();
        const overlaps = Array.from(avoidElements() || []).some((node) => {
          if (!node?.getClientRects().length) return false;
          const other = node.getBoundingClientRect();
          return rect.left < other.right && rect.right > other.left
            && rect.top < other.bottom && rect.bottom > other.top;
        });
        if (overlaps) {
          button.hidden = true;
          button.setAttribute("aria-hidden", "true");
        }
      }
    };
    const jump = (behavior = "smooth") => {
      pinned = true;
      if (phoneMode()) {
        latestElement()?.scrollIntoView({block: "end", behavior});
        phoneAnchor?.scrollIntoView({block: "end", behavior});
      } else {
        container?.scrollTo({top: container.scrollHeight, behavior});
      }
      window.setTimeout(update, behavior === "smooth" ? 180 : 0);
    };
    const contentChanged = () => { if (pinned) jump("auto"); else update(); };
    const onScroll = () => { pinned = atLatest(); update(); };
    container?.addEventListener("scroll", onScroll, {passive: true});
    if (phoneMode()) window.addEventListener("scroll", onScroll, {passive: true});
    button?.addEventListener("click", () => jump("smooth"));
    const observer = container && window.MutationObserver ? new MutationObserver(contentChanged) : null;
    observer?.observe(container, {childList: true, subtree: true, characterData: true});
    update();
    return {atLatest, update, jump, contentChanged, isPinned: () => pinned, destroy: () => observer?.disconnect()};
  }
  window.ARIALatestScroll = {create};
})();
