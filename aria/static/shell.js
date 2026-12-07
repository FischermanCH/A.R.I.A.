(() => {
  const root = document.documentElement;
  try { const viewportVariant=localStorage.getItem("aria:viewport:variant"); if(viewportVariant)root.dataset.ariaViewportVariant=viewportVariant; } catch (_) {}
  const resetDocumentScroll = () => {
    const scrollingElement = document.scrollingElement;
    if (scrollingElement && scrollingElement.scrollTop !== 0) scrollingElement.scrollTop = 0;
    if (scrollingElement && scrollingElement.scrollLeft !== 0) scrollingElement.scrollLeft = 0;
  };
  const update = () => {
    const viewport = window.visualViewport;
    const standalone = window.matchMedia("(display-mode: standalone)").matches || root.classList.contains("aria-standalone");
    const active = document.activeElement;
    const editableFocused = !!active && !!active.matches?.("input, textarea, select, [contenteditable=true], [data-vibelab-terminal]");
    const standaloneHeight = Math.max(window.innerHeight || 0, window.screen?.height || 0);
    const keyboardOpen = !!viewport && editableFocused && viewport.height < standaloneHeight - 120;
    const height = viewport && viewport.height
      ? Math.min(viewport.height, window.innerHeight || viewport.height)
      : window.innerHeight;
    const top = viewport && Number.isFinite(viewport.offsetTop) ? viewport.offsetTop : 0;
    if (!height) return;
    root.style.setProperty("--app-vh", `${Math.round(height)}px`);
    root.style.setProperty("--aria-standalone-screen-gap", "0px");
    root.style.setProperty("--app-vv-top", `${Math.max(0, Math.round(top))}px`);
    root.style.setProperty("--aria-visual-viewport-height", `${Math.round(height)}px`);
    root.style.setProperty("--aria-visual-viewport-offset-top", `${Math.max(0, Math.round(top))}px`);
    const shortSide = Math.min(window.innerWidth, window.innerHeight);
    const coarsePointer = window.matchMedia("(pointer: coarse)").matches || navigator.maxTouchPoints > 0;
    root.dataset.ariaDevice = coarsePointer ? (shortSide <= 500 ? "phone" : "tablet") : "desktop";
    // alpha1124: a long placeholder wraps and is clipped in the one-row phone composer; phones use the short text.
    document.querySelectorAll("textarea[data-placeholder-short]").forEach((field) => {
      if (!field.dataset.placeholderFull) field.dataset.placeholderFull = field.getAttribute("placeholder") || "";
      field.setAttribute("placeholder", root.dataset.ariaDevice === "phone" ? field.dataset.placeholderShort : field.dataset.placeholderFull);
    });
    // The picture frame belongs to big desktop windows. alpha1125: a tablet in landscape gets it too while the app opening inside the picture stays
    // >= 800x560 css px (iPad mini landscape: ~812x575); "aria-steampunk-frame" = "off" (settings, this device only) keeps the slim frame.
    const tabletImageFrame = () => {
      if (!coarsePointer || root.dataset.ariaDevice !== "tablet") return false;
      try { if (window.localStorage.getItem("aria-steampunk-frame") === "off") return false; } catch (error) { /* storage is optional */ }
      const w = window.innerWidth, h = Math.max(window.innerHeight || 0, height);   // the layout height: an on-screen keyboard must not flip the frame
      if (w <= h) return false;
      const fit = Math.min(1.9008 * h, 1.21393548 * w);   // the Steampunk Lab picture (the Fischerman theme has its own check below)
      const k = Math.min(Math.max(fit, 1.02 * w), fit * 1.05) / 1536;
      return 907 * k >= 800 && 642 * k >= 560;
    };
    // alpha1134: the Fischerman frame floats (2000 x 1200 layout, opening 1570 x 881). Tablets show their own picture whole (2000 x 1333, opening 1516 x 1199); desktops take 92 % of the height (98 % with "large")
    // and need an app opening of at least 1000 x 600 css px. Mirrors the css in shell.css.
    const fischermanImageFrame = () => {
      const w = window.innerWidth, h = Math.max(window.innerHeight || 0, height);
      if (root.dataset.ariaDevice === "phone") {
        // alpha1136: the phone picture is the whole screen (852 x 1846): only a portrait phone that runs as a home-screen app (a browser tab has toolbars that
        // would hide the bottom band) gets it. The wide proportion range tolerates iOS reporting a slightly smaller layout height than the screen.
        if (!coarsePointer || !(standalone || window.navigator.standalone === true)) return false;
        try { if (window.localStorage.getItem("aria-steampunk-frame") === "off") return false; } catch (error) { /* storage is optional */ }
        const aspect = w / h;
        return w >= 200 && aspect >= 0.40 && aspect <= 0.56;   // the picture scales with the window; owner's iPhone reports 278 x 602 css px (page zoom), so no big minimum width
      }
      if (coarsePointer) {
        try { if (window.localStorage.getItem("aria-steampunk-frame") === "off") return false; } catch (error) { /* storage is optional */ }
        if (root.dataset.ariaDevice !== "tablet") return false;
        if (w <= h) {   // portrait: its own picture (1400 x 2000, opening 1348 x 1798); not while the keyboard is open
          if (keyboardOpen) return false;
          const nominalPortrait = w * 2000 / 1400, heightPortrait = Math.min(Math.max(h - 24, nominalPortrait * 0.92), nominalPortrait * 1.08);
          return 1348 * (w / 1400) >= 600 && 1798 * (heightPortrait / 2000) >= 800;
        }
        const nominal = w * 1333 / 2000;   // the tablet picture (2000 x 1333, opening 1516 x 1199) takes the full width and the height below the status bar, stretched at most 6 %
        const fh = Math.min(Math.max(h - 24, nominal * 0.94), nominal * 1.06);
        return 1516 * (w / 2000) >= 780 && 1199 * (fh / 1333) >= 480;
      }
      let large = false;
      try { large = window.localStorage.getItem("aria-fischerman-frame") === "large"; } catch (error) { /* storage is optional */ }
      const k = Math.min((large ? 0.98 : 0.92) * h, (large ? 0.596 : 0.58) * w) / 1200;
      return 1570 * k >= 1000 && 881 * k >= 560;
    };
    try { root.dataset.fischermanSize = window.localStorage.getItem("aria-fischerman-frame") === "large" ? "large" : "compact"; } catch (error) { root.dataset.fischermanSize = "compact"; }
    const fischermanTheme = Boolean(document.body && document.body.dataset.theme === "fischerman");
    root.dataset.ftOrient = window.innerWidth <= Math.max(window.innerHeight || 0, height) ? "portrait" : "landscape";
    root.dataset.steampunkFrame = (fischermanTheme ? fischermanImageFrame() : ((!coarsePointer && window.innerWidth >= 1300 && height >= 860) || tabletImageFrame())) ? "image" : "fallback";
    // alpha1136: what the frame decision saw, shown on the appearance page (diagnosis for devices where the frame does not appear)
    root.dataset.ariaFrameProbe = `${root.dataset.ariaDevice} ${window.innerWidth}x${Math.round(Math.max(window.innerHeight || 0, height))} ratio ${(window.innerWidth / Math.max(window.innerHeight || 1, height)).toFixed(3)} app-mode ${(standalone || window.navigator.standalone === true) ? "yes" : "no"} touch ${coarsePointer ? "yes" : "no"} frame ${root.dataset.steampunkFrame}`;
    root.classList.toggle("aria-keyboard-open", keyboardOpen);
    root.classList.toggle("aria-low-screen", (window.screen?.height || window.innerHeight) <= 320);
    root.dataset.ariaLowScreen = String(height <= 320);
    root.classList.toggle("aria-standalone", standalone);
    resetDocumentScroll();
    window.dispatchEvent(new CustomEvent("aria:viewport", {detail: {height, top, keyboardOpen}}));
  };
  update();
  window.addEventListener("resize", update, {passive: true});
  window.addEventListener("orientationchange", update, {passive: true});
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", update, {passive: true});
    window.visualViewport.addEventListener("scroll", update, {passive: true});
  }
  window.addEventListener("aria:viewport", resetDocumentScroll);
  document.addEventListener("focusout", () => requestAnimationFrame(resetDocumentScroll));

  const viewportDebug = document.querySelector("[data-viewport-debug-admin]");
  if (viewportDebug && new URLSearchParams(location.search).get("viewport-debug") === "1") {
    viewportDebug.hidden = false;
    const refreshDebug = () => {
      const frame = document.querySelector("[data-aria-shell-frame]")?.getBoundingClientRect();
      const composer = document.querySelector(".chat-form,.vibelab-composer")?.getBoundingClientRect();
      viewportDebug.textContent = `innerHeight: ${innerHeight}\nscreen.height: ${screen.height}\nframe bottom: ${frame ? frame.bottom.toFixed(1) : "—"}\ncomposer bottom: ${composer ? composer.bottom.toFixed(1) : "—"}\npage: ${location.pathname}`;
    };
    refreshDebug(); window.addEventListener("aria:viewport", refreshDebug); window.addEventListener("resize", refreshDebug, {passive:true});
  }

  const closePageInfo = (except = null) => {
    document.querySelectorAll(".aria-page-info[open]").forEach((panel) => {
      if (panel !== except) panel.open = false;
    });
  };
  document.querySelectorAll(".aria-page-info").forEach((panel) => { panel.open = false; });
  document.addEventListener("click", (event) => {
    const openPanel = event.target.closest?.(".aria-page-info[open]");
    if (!openPanel) closePageInfo();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    closePageInfo();
  });
  document.addEventListener("toggle", (event) => {
    const opened = event.target;
    if (!(opened instanceof HTMLDetailsElement) || !opened.open) return;
    if (opened.matches(".vibelab-window-menu")) opened.closest(".vibelab-pane")?.classList.add("aria-window-menu-open");
    if (opened.matches(".aria-page-info")) closePageInfo(opened);
    else closePageInfo();
  }, true);
  document.addEventListener("toggle", (event) => {
    const closed = event.target;
    if (closed instanceof HTMLDetailsElement && closed.matches(".vibelab-window-menu") && !closed.open) {
      closed.closest(".vibelab-pane")?.classList.remove("aria-window-menu-open");
    }
  }, true);

  document.querySelector("[data-viewport-diagnostics-link]")?.addEventListener("click", () => {
    const composer = document.querySelector(".chat-form,.vibelab-composer");
    try { sessionStorage.setItem("aria:viewport:composer-bottom", composer ? String(composer.getBoundingClientRect().bottom) : "—"); } catch (_) { /* diagnostic context is optional */ }
  });

  const popoverSelectors = ".user-menu-panel,.chat-actions-panel,.chat-row-menu-panel,.vibelab-layout-popover-panel,.vibelab-rings-popover,.vibelab-run-menu-panel,.vibelab-approval-more-panel,.vibelab-window-menu-panel,.aria-page-info__panel";
  const markPopovers = () => document.querySelectorAll(popoverSelectors).forEach((panel) => panel.setAttribute("data-aria-popover-panel", ""));
  const clampPopover = (panel) => {
    if (!panel) return;
    if (panel.classList.contains("chat-row-menu-panel") && panel.parentElement === document.body) return;
    panel.style.translate = "";
    if (panel.classList.contains("chat-switcher-panel") && matchMedia("(max-width:699px)").matches) {
      panel.style.position = "";
      panel.style.inset = "";
      panel.style.transform = "";
      return;
    }
    const details = panel.classList.contains("vibelab-window-menu-panel") ? panel.parentElement : panel.closest("details");
    if (panel.classList.contains("vibelab-window-menu-panel")) {
      const pane = details?.closest(".vibelab-pane");
      pane?.classList.toggle("aria-window-menu-open", !!details?.hasAttribute("open"));
    }
    const portal = panel.__ariaComposerForm;
    const trigger = (details?.querySelector(":scope > summary") || portal?.querySelector("[data-vibelab-composer-menu]"))?.getBoundingClientRect();
    if (trigger) {
      panel.style.position = portal ? "fixed" : "absolute";
      panel.style.right = "auto";
      const fixed = Boolean(portal) || getComputedStyle(panel).position === "fixed";
      const origin = fixed ? {left: 0, top: 0} : (panel.offsetParent?.getBoundingClientRect() || details?.getBoundingClientRect() || {left:0,top:0});
      const shell = panel.closest(".app-shell")?.getBoundingClientRect();
      const leftEdge = Math.max(8, shell?.left || 8);
      const rightEdge = Math.min(innerWidth - 8, shell?.right || innerWidth - 8);
      const panelWidth = Math.ceil(panel.getBoundingClientRect().width);
      const viewportLeft = Math.max(leftEdge, Math.min(rightEdge - panelWidth - 1, trigger.right - panelWidth));
      panel.style.left = `${viewportLeft - origin.left}px`;
      const panelHeight = panel.getBoundingClientRect().height;
      const targetTop = portal ? trigger.top - 6 - panelHeight : trigger.bottom - 5;
      panel.style.top = `${targetTop - origin.top}px`;
      panel.style.transform = "none";
    }
    const shellHeadBottom = document.querySelector("[data-aria-shell-head]")?.getBoundingClientRect().bottom || 8;
    const paneHeadBottom = panel.closest(".vibelab-pane")?.querySelector(":scope > header")?.getBoundingClientRect().bottom || 8;
    const headerBottom = Math.max(shellHeadBottom, paneHeadBottom);
    const composerTop = panel.closest(".vibelab-pane")?.querySelector(".vibelab-composer")?.getBoundingClientRect().top
      || document.querySelector(".chat-form,.vibelab-composer")?.getBoundingClientRect().top || innerHeight - 8;
    panel.style.setProperty("--aria-popover-max-height", `${Math.max(80, composerTop - headerBottom - 16)}px`);
    const box = panel.getBoundingClientRect();
    const shellBox = panel.closest(".app-shell")?.getBoundingClientRect();
    const clampLeft = Math.max(8, shellBox?.left || 8);
    const clampRight = Math.min(innerWidth - 8, shellBox?.right || innerWidth - 8);
    const dx = box.left < clampLeft ? clampLeft - box.left : box.right > clampRight ? clampRight - box.right : 0;
    const anchoredDy = trigger ? (portal ? trigger.top - 6 - box.bottom : trigger.bottom - 5 - box.top) : 0;
    const dy = trigger ? anchoredDy : box.top < headerBottom + 8 ? headerBottom + 8 - box.top : box.bottom > innerHeight - 8 ? innerHeight - 8 - box.bottom : 0;
    if (dx || dy) panel.style.translate = `${Math.round(dx)}px ${Math.round(dy)}px`;
  };
  markPopovers();
  new MutationObserver(() => { markPopovers(); document.querySelectorAll("[data-aria-popover-panel]").forEach(clampPopover); }).observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:["open","hidden"]});
  document.addEventListener("click", () => requestAnimationFrame(() => document.querySelectorAll("[data-aria-popover-panel]").forEach(clampPopover)), true);
  document.querySelectorAll("[data-chat-row-menu]").forEach((details) => {
    const panel = details.querySelector(".chat-row-menu-panel");
    panel.__ariaHomeDetails = details;
    details.__ariaPanel = panel;   // the open panel lives in <body> (portal); outside-click handling must still find it
    const marker = document.createComment("chat-row-menu-home"); panel.before(marker);
    const restore = () => { panel.hidden = true; if (marker.parentNode) marker.parentNode.insertBefore(panel, marker.nextSibling); };
    details.addEventListener("toggle", () => {
      if (!details.open) { restore(); return; }
      const trigger = details.querySelector(":scope>summary").getBoundingClientRect();
      panel.__ariaChatRow = details.closest("[data-chat-row]"); panel.__ariaTurnBubble = details.closest(".msg-user"); panel.style.translate = ""; document.body.appendChild(panel); panel.hidden = false; panel.style.position = "fixed"; panel.style.visibility = "hidden";   // a stale translate (computed while the panel was hidden) must not survive the portal
      requestAnimationFrame(() => { const box=panel.getBoundingClientRect(),shell=document.querySelector('.app-shell')?.getBoundingClientRect(),left=shell?.left||0,top=shell?.top||0,right=shell?.right||innerWidth,bottom=shell?.bottom||innerHeight; panel.style.left=`${Math.max(left+8,Math.min(right-box.width-8,trigger.right-box.width))}px`; panel.style.top=`${Math.max(top+8,Math.min(bottom-box.height-8,trigger.bottom+4))}px`; panel.style.visibility="visible"; });
    });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const openMenu = document.querySelector("[data-chat-row-menu][open]");
    if (openMenu) { event.stopImmediatePropagation(); openMenu.open = false; }
  });
  document.addEventListener("click", (event) => {
    document.querySelectorAll("[data-chat-row-menu][open]").forEach((menu)=>{const panel=menu.__ariaPanel||menu.querySelector('.chat-row-menu-panel');if(!menu.querySelector(':scope>summary')?.contains(event.target)&&!panel?.contains(event.target))menu.open=false;});
    const rename = event.target.closest?.("[data-chat-rename]");
    if (!rename) return;
    const panel = rename.closest(".chat-row-menu-panel"); const menu = panel?.__ariaChatRow?.querySelector("[data-chat-row-menu]");
    const row = panel?.__ariaChatRow;
    const form = row?.querySelector("[data-chat-inline-rename]"); const open = row?.querySelector(".chats-open, form:has(.chat-switcher-choice)");
    if (!form) return; menu.open=false; form.hidden=false; if(open)open.hidden=true; const input=form.querySelector("input[name=title]"); input.focus(); input.select();
    input.addEventListener("keydown", (keyEvent)=>{if(keyEvent.key==="Escape"){keyEvent.preventDefault();form.hidden=true;if(open)open.hidden=false;}}, {once:false});
  });
  // Unified dismissal: a pointer press outside every open menu closes all of them
  // (safety net across the whole shell; only ever closes, never opens).
  document.addEventListener("pointerdown", (event) => {
    const target = event.target;
    if (target.closest?.("[data-aria-popover-panel],.chat-switcher-panel,.user-menu-panel,summary,[data-shell-menu-trigger],[data-vibelab-composer-menu]")) return;
    document.querySelectorAll(".user-menu[open],details.vibelab-window-menu[open],details.vibelab-approval-more[open],[data-chat-row-menu][open],.aria-page-info[open],[data-chat-switcher][open]").forEach((menu) => { menu.open = false; });
  }, true);
  const switcher = document.querySelector("[data-chat-switcher]");
  if (switcher) {
    const panel = switcher.querySelector(".chat-switcher-panel");
    const home = document.createComment("chat-switcher-panel-home");
    panel.before(home);
    const scrim = document.createElement("button");
    scrim.type = "button"; scrim.className = "chat-switcher-scrim"; scrim.setAttribute("aria-label", "Close");
    const close = () => { switcher.open = false; scrim.remove(); panel.classList.remove("is-portal"); if (home.parentNode) home.parentNode.insertBefore(panel, home.nextSibling); };
    switcher.addEventListener("toggle", () => { if (switcher.open && matchMedia("(max-width:699px)").matches) { document.body.append(scrim, panel); panel.classList.add("is-portal"); } else if (!switcher.open) { scrim.remove(); panel.classList.remove("is-portal"); if (home.parentNode) home.parentNode.insertBefore(panel, home.nextSibling); } });
    scrim.addEventListener("click", close);
    document.addEventListener("keydown", (event) => { if (event.key === "Escape" && switcher.open) close(); });
    panel.addEventListener("click", (event) => { if (event.target.closest(".chat-switcher-choice")) close(); });
  }
})();

// alpha1141: the two clocks in the lab picture (desktop, Fischerman theme) show real time: the top-left one the device's local time, the dial in the middle
// of the left shelf UTC. A vector face sits over the painted one, the hands turn once a second.
(() => {
  const clocks = Array.from(document.querySelectorAll("[data-ft-clock]")).map((node) => ({
    utc: node.dataset.ftClock === "utc", cx: node.dataset.cx, cy: node.dataset.cy,
    h: node.querySelector(".ft-clock-h"), m: node.querySelector(".ft-clock-m"), s: node.querySelector(".ft-clock-s"),
  }));
  if (!clocks.length) return;
  const tick = () => {
    const now = new Date();
    clocks.forEach((c) => {
      const sec = now.getSeconds(), min = (c.utc ? now.getUTCMinutes() : now.getMinutes()) + sec / 60, hr = ((c.utc ? now.getUTCHours() : now.getHours()) % 12) + min / 60;
      c.h.setAttribute("transform", `rotate(${(hr * 30).toFixed(2)} ${c.cx} ${c.cy})`);
      c.m.setAttribute("transform", `rotate(${(min * 6).toFixed(2)} ${c.cx} ${c.cy})`);
      c.s.setAttribute("transform", `rotate(${sec * 6} ${c.cx} ${c.cy})`);
    });
    window.setTimeout(tick, 1000 - now.getMilliseconds() + 15);   // next full second, no drift
  };
  tick();
})();

// alpha1141: lab gadgets (desktop, Fischerman theme). (1) The oscilloscope on the left shelf draws a live wave that follows the app state: calm while idle, wild while a request runs,
// a flat line with a rare blip while ARIA waits for you. (2) The lab dims and warms with the local time of day.
(() => {
  const wave = document.querySelector(".ft-scope-wave"), glow = document.querySelector(".ft-scope-glow"), lab = document.querySelector(".fischerman-lab");
  const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (wave && glow) {
    const X0 = 26, X1 = 134, CY = 299, N = 54;
    let amp = 7, speed = 0.8, noise = 0, phase = 0, last = 0, blip = 0;
    const draw = (t) => {
      let d = "";
      for (let i = 0; i <= N; i += 1) {
        const x = X0 + (X1 - X0) * i / N, u = i / N * Math.PI * 2 * 2.2 + phase;
        let y = amp * (Math.sin(u) * 0.72 + 0.28 * Math.sin(u * 2.3 + phase * 0.6)) + noise * (Math.random() - 0.5) * 2 + blip * Math.exp(-Math.pow((i - N * 0.5) / 3, 2));
        y = Math.max(-37, Math.min(37, y));
        d += `${i ? "L" : "M"}${x.toFixed(1)} ${(CY + y).toFixed(1)}`;
      }
      wave.setAttribute("d", d); glow.setAttribute("d", d);
    };
    const frame = (now) => {
      if (now - last >= 33) {   // about 30 frames per second
        last = now;
        if (wave.getClientRects().length) {
          const level = document.documentElement.dataset.plateLevel, busy = document.body.classList.contains("app-busy");
          const target = busy || level === "run" ? {a: 25, s: 2.6, n: 2.2} : level === "wait" ? {a: 1.2, s: 0.4, n: 0} : {a: 7, s: 0.8, n: 0};
          amp += (target.a - amp) * 0.08; speed += (target.s - speed) * 0.08; noise += (target.n - noise) * 0.08;
          phase += speed * 0.06;
          blip = level === "wait" && !busy && Math.sin(now / 900) > 0.97 ? 14 : blip * 0.8;
          draw(now);
        }
      }
      window.requestAnimationFrame(frame);
    };
    draw(0);
    if (!reduced) window.requestAnimationFrame(frame);
  }
  if (lab) {
    const tone = () => {
      const now = new Date(), hour = now.getHours() + now.getMinutes() / 60;
      const ramp = (a, b, v) => { const t = Math.max(0, Math.min(1, (v - a) / (b - a))); return t * t * (3 - 2 * t); };
      const day = hour < 12 ? ramp(5.5, 8.5, hour) : 1 - ramp(17, 20.5, hour);   // 0 at night, 1 by day
      const warm = Math.max(0, 1 - Math.abs(day - 0.5) * 2);                        // strongest at dusk and dawn
      lab.style.filter = day >= 0.995 ? "" : `brightness(${(0.6 + 0.4 * day).toFixed(3)}) sepia(${(0.3 * warm).toFixed(3)})`;
    };
    tone();
    window.setInterval(tone, 60000);
  }
})();

// alpha1159: on a wide desktop window the second row (Vibe:Lab toolbar, chat switcher) lives in the top header.
// The nodes are MOVED, not copied, so every handler and form keeps working; below the width limit they go back.
(() => {
  const html = document.documentElement;
  const MIN_WIDTH = 1100;
  const topbar = document.querySelector(".topbar");
  const header = document.querySelector(".vibelab-shell [data-aria-page-header]");
  const switcher = document.querySelector("[data-chat-switcher]");
  if (!topbar || (!header && !switcher)) return;
  const dock = document.createElement("div");
  dock.className = "topbar-dock";
  dock.setAttribute("data-topbar-dock", "");
  dock.hidden = true;
  const brand = topbar.querySelector(".brand");
  if (brand && brand.nextSibling) topbar.insertBefore(dock, brand.nextSibling); else topbar.appendChild(dock);
  const nodes = header
    ? [header.querySelector(".vibelab-toolbar"), header.querySelector(".aria-page-info")]
    : [switcher];
  const parked = [];
  let docked = false;
  const label = (node) => {
    node.querySelectorAll(".memory-subnav-item, .vibelab-layout-popover > summary, .vibelab-workspace-menu > summary, .aria-page-info > summary").forEach((item) => {
      if (item.getAttribute("title")) return;
      const text = (item.getAttribute("aria-label") || item.textContent || "").replace(/\s+/g, " ").trim();
      if (text && text.length > 1) item.setAttribute("title", text);
      if (text && !item.getAttribute("aria-label")) item.setAttribute("aria-label", text);
    });
  };
  const dockIn = () => {
    nodes.forEach((node) => {
      if (!node) return;
      const marker = document.createComment("topbar-dock");
      node.parentNode.insertBefore(marker, node);
      parked.push([node, marker]);
      dock.appendChild(node);
      label(node);
    });
    dock.hidden = false;
    html.classList.add("aria-header-docked");
    docked = true;
  };
  const dockOut = () => {
    parked.splice(0).forEach(([node, marker]) => { if (marker.parentNode) marker.replaceWith(node); });
    dock.hidden = true;
    html.classList.remove("aria-header-docked");
    docked = false;
  };
  // "fits or goes back": if the dock content is wider than the room in the top bar (a narrow frame opening), the row stays below until the window is wider.
  let blockedAt = 0;
  const checkFit = () => {
    if (!docked) return;
    // centred flex content overflows to BOTH sides and scrollWidth only sees the right one, so measure the children themselves
    const box = dock.getBoundingClientRect();
    const kids = Array.from(dock.querySelectorAll(".vibelab-toolbar > *, .aria-page-info, .chat-switcher")).map((n) => n.getBoundingClientRect()).filter((b) => b.width > 0);
    const over = kids.length && (Math.min(...kids.map((b) => b.left)) < box.left - 1 || Math.max(...kids.map((b) => b.right)) > box.right + 1);
    if (over || dock.scrollWidth > dock.clientWidth + 1) { blockedAt = window.innerWidth; dockOut(); }
  };
  const sync = () => {
    const wanted = html.dataset.ariaDevice === "desktop" && window.innerWidth >= MIN_WIDTH && window.innerWidth > blockedAt;
    if (wanted && !docked) dockIn();
    else if (!wanted && docked) dockOut();
    if (docked) window.requestAnimationFrame(checkFit);
  };
  window.addEventListener("resize", sync);
  new MutationObserver(sync).observe(html, {attributes: true, attributeFilter: ["data-aria-device"]});
  // alpha1167: the quota chips and the load chip arrive AFTER the first check and squeeze the dock (static themes: chip over the last button)
  if (window.ResizeObserver) {
    const ro = new ResizeObserver(() => { if (docked) window.requestAnimationFrame(checkFit); });
    ro.observe(dock);
    ro.observe(topbar);
    topbar.querySelectorAll(":scope > *").forEach((child) => { if (child !== dock) ro.observe(child); });
  }
  sync();
})();

// alpha1174: tab bars that scroll sideways say so (edge fade) and bring the active tab into view
(() => {
  const bars = document.querySelectorAll("[data-aria-section-tabs]");
  if (!bars.length) {
    return;
  }
  const mark = (bar) => {
    const max = bar.scrollWidth - bar.clientWidth;
    bar.classList.toggle("has-more-right", max > 4 && bar.scrollLeft < max - 4);
    bar.classList.toggle("has-more-left", max > 4 && bar.scrollLeft > 4);
  };
  bars.forEach((bar) => {
    const active = bar.querySelector("a.active, a[aria-current]");
    if (active && bar.scrollWidth > bar.clientWidth + 4) {
      bar.scrollLeft = Math.max(0, active.offsetLeft - 16);
    }
    mark(bar);
    bar.addEventListener("scroll", () => mark(bar), { passive: true });
  });
  window.addEventListener("resize", () => bars.forEach(mark), { passive: true });
})();

