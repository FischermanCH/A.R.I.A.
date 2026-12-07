(() => {
  const copy = (de, en) => document.documentElement.lang.toLowerCase().startsWith("en") ? en : de;
  const script = document.currentScript;
  const endpoint = script?.dataset.shellEndpoint || "/vibelab/attention";
  const slot = document.querySelector("[data-shell-head-attention]");
  const attnLink = document.querySelector("[data-shell-attention-link]");
  let hiddenSince = 0;
  const dot = (node, active) => {
    if (!node) return;
    let marker = node.querySelector("[data-shell-attention-dot]");
    if (!active) { marker?.remove(); return; }
    if (!marker) {
      marker = document.createElement("span"); marker.dataset.shellAttentionDot = "";
      marker.className = "shell-attention-dot"; marker.setAttribute("aria-label", copy("Freigabe nötig", "Approval required"));
      node.append(marker);
    }
  };
  const render = (rows) => {
    const active = rows.length > 0;
    const first = rows[0];
    const approvalHref = active ? `/vibelab?project=${encodeURIComponent(first.project_id)}&pane=${encodeURIComponent(first.pane_id)}#approval-${encodeURIComponent(first.token)}` : "";
    if (attnLink) { attnLink.hidden = !active; if (active) attnLink.href = approvalHref; }
    document.querySelectorAll('a[href^="/vibelab"]').forEach((node) => dot(node, active));
    // alpha1174: the server says an approval is pending: a Vibe:Lab page on this device that does not show its card yet must catch up now (another device may have started the run).
    if (active) window.dispatchEvent(new CustomEvent("aria:vibelab-approvals", {detail: {items: rows}}));
    if (!slot) return;
    slot.replaceChildren(); slot.hidden = !active;
    if (!active) return;
    const link = document.createElement("a");
    link.className = "shell-attention-band";
    link.href = `/vibelab?project=${encodeURIComponent(first.project_id)}&pane=${encodeURIComponent(first.pane_id)}#approval-${encodeURIComponent(first.token)}`;
    const prefix = document.createElement("span"), project = document.createElement("span"), suffix = document.createElement("span");
    prefix.className = "shell-attention-prefix"; prefix.textContent = copy("Freigabe nötig · ", "Approval required · ");
    project.className = "shell-attention-project"; project.textContent = `${first.project_name}${rows.length > 1 ? ` (+${rows.length - 1})` : ""}`;
    suffix.className = "shell-attention-suffix"; suffix.textContent = copy(" → Öffnen", " → Open");
    link.append(prefix, project, suffix);
    slot.append(link);
  };
  // Activity indicators (logo, per-window chip, tab title): one server truth from /vibelab/attention `runs`.
  const baseTitle = document.title;
  const activity = {runs: [], serverNow: 0, polledAt: 0};
  const rank = {running: 1, waiting: 2, quiet: 3, link_lost: 3};
  const clock = (seconds) => {
    const total = Math.max(0, Math.floor(seconds));
    const mm = String(Math.floor(total / 60) % 60).padStart(2, "0"), ss = String(total % 60).padStart(2, "0");
    return total >= 3600 ? `${Math.floor(total / 3600)}:${mm}:${ss}` : `${Math.floor(total / 60)}:${ss}`;
  };
  const shorten = (text) => text.length > 48 ? `…${text.slice(-47)}` : text;
  const stepText = (activity) => {
    const target = shorten(String(activity?.target || ""));
    switch (activity?.kind) {
      case "read": return copy("liest ", "reads ") + target;
      case "search": return copy("sucht ", "searches ") + target;
      case "write": return copy("ändert ", "edits ") + target;
      case "shell": return copy("Befehl: ", "command: ") + target;
      case "tool": return target;
      case "thinking": return copy("denkt nach", "thinking");
      case "text": return copy("schreibt", "writing");
      case "continue": return copy("macht weiter", "continuing");
      default: return "";
    }
  };
  const describe = (run, passed) => {
    const sinceStart = Math.max(0, activity.serverNow - run.started_at + passed);
    const silent = run.silent_seconds + passed;
    if (run.state === "waiting") return {label: copy("Wartet auf dich", "Waiting for you"), time: copy("seit ", "for ") + clock(sinceStart), detail: ""};
    if (run.state === "link_lost") return {label: copy("Keine Verbindung", "No connection"), time: copy("seit ", "for ") + clock(run.link_age_seconds + passed), detail: copy("ARIA erhält keine Lebenszeichen mehr vom Agenten", "ARIA no longer receives signs of life from the agent")};
    if (run.state === "quiet") return {label: copy("Keine Ausgabe", "No output"), time: copy("seit ", "for ") + clock(silent), detail: copy("Ein langer Befehl oder eine Denkpause ist möglich", "A long command or a thinking pause is possible")};
    return {label: copy("Arbeitet", "Working"), step: stepText(run.activity), time: copy("seit ", "for ") + clock(sinceStart), detail: copy("letzte Ausgabe vor ", "last output ") + clock(silent) + copy("", " ago")};
  };
  const paintActivity = () => {
    const passed = activity.polledAt ? (Date.now() - activity.polledAt) / 1000 : 0;
    const runs = activity.runs;
    const worst = runs.reduce((state, run) => (rank[run.state] || 0) > (rank[state] || 0) ? run.state : state, "");
    const mark = document.querySelector(".topbar .brand-mark");
    if (mark) {
      mark.classList.toggle("logo-agent-running", worst === "running");
      mark.classList.toggle("logo-agent-waiting", worst === "waiting");
      mark.classList.toggle("logo-agent-alert", worst === "quiet" || worst === "link_lost");
    }
    document.querySelectorAll(".vibelab-pane").forEach((pane) => {
      const chip = pane.querySelector("[data-vibelab-activity]");
      if (!chip) return;
      const run = runs.find((item) => item.pane_id === pane.dataset.paneId);
      chip.hidden = !run;
      if (!run) { chip.removeAttribute("data-activity-state"); return; }
      const text = describe(run, passed);
      chip.dataset.activityState = run.state;
      chip.title = text.detail;
      chip.replaceChildren();
      const dotNode = document.createElement("i"), label = document.createElement("em"), step = document.createElement("em"), time = document.createElement("em"), detail = document.createElement("em");
      dotNode.className = "vibelab-activity-dot"; dotNode.setAttribute("aria-hidden", "true");
      label.className = "vibelab-activity-label"; label.textContent = text.label;
      step.className = "vibelab-activity-step"; step.textContent = text.step ? ` · ${text.step}` : "";
      time.className = "vibelab-activity-time"; time.textContent = ` · ${text.time}`;
      detail.className = "vibelab-activity-detail"; detail.textContent = text.detail && run.state === "running" ? ` · ${text.detail}` : "";
      chip.append(dotNode, label, step, time, detail);
    });
    if (!runs.length) { if (document.title !== baseTitle) document.title = baseTitle; return; }
    const names = runs.length === 1 ? runs[0].project_name : copy(`${runs.length} Agenten`, `${runs.length} agents`);
    const prefix = {
      link_lost: copy(`⚠ Verbindung weg · ${names}`, `⚠ No connection · ${names}`),
      quiet: copy(`◌ ${names} ruhig`, `◌ ${names} quiet`),
      waiting: copy(`◐ Freigabe nötig · ${names}`, `◐ Approval needed · ${names}`),
      running: copy(`● ${names} arbeitet`, `● ${names} working`),
    }[worst];
    document.title = `${prefix} · ${baseTitle}`;
  };
  // Agent quota (what the agent's own service last reported) + the steampunk plate's status line. Same server truth as above.
  const ago = (seconds) => {
    const total = Math.max(0, Math.floor(seconds));
    if (total < 90) return copy("wenigen Sekunden", "a few seconds");
    if (total < 5400) return `${Math.round(total / 60)} ${copy("Min.", "min")}`;
    if (total < 172800) return `${Math.round(total / 3600)} ${copy("Std.", "h")}`;
    return `${Math.round(total / 86400)} ${copy("Tagen", "days")}`;
  };
  const quotaName = (type) => ({codex: "Codex", claude: "Claude"}[type] || (type ? type[0].toUpperCase() + type.slice(1) : "Agent"));
  const windowName = (mins) => mins >= 10000 ? copy("Woche", "week") : mins >= 240 && mins <= 360 ? copy("5 Stunden", "5 hours") : "";
  const narrowScreen = () => window.matchMedia("(max-width: 699px)").matches || document.documentElement.dataset.ariaDevice === "tablet";   // phones: no room for "noch" / "left" next to the status chip
  const isAgentPage = location.pathname.startsWith("/vibelab");
  // Where a coding agent is in play (Vibe:Lab) the chip shows the agent's own quota; everywhere else (main chat) the API spend of the month.
  let chips = {agent: [], spend: []};
  const quotaItems = (quotas, now) => (Array.isArray(quotas) ? quotas : []).filter((row) => Number.isFinite(Number(row.used_percent))).map((row) => {
    const used = Math.max(0, Math.min(100, Number(row.used_percent))), left = Math.round(100 - used);
    const windowText = windowName(Number(row.window_mins) || 0);
    let title = `${quotaName(row.agent_type)}-${copy("Kontingent", "quota")}: ${Math.round(used)} % ${copy("verbraucht", "used")}${windowText ? ` (${windowText})` : ""}`;
    if (row.resets_at > 0 && now) title += ` · ${copy("setzt in ", "resets in ")}${ago(row.resets_at - now)}${copy(" zurück", "")}`;
    if (Number.isFinite(Number(row.week_used_percent))) title += ` · ${copy("Woche", "week")}: ${Math.round(Number(row.week_used_percent))} % ${copy("verbraucht", "used")}`;
    if (row.captured_at > 0 && now) title += ` · ${copy("Stand vor ", "as of ")}${ago(now - row.captured_at)}${copy("", " ago")}`;
    const name = quotaName(row.agent_type);
    if (row.resets_at > 0 && now && row.resets_at <= now) {
      // The window has rolled over since this snapshot: its percentage describes a period that is over. Never present it as current - say how old the reading is instead.
      const age = row.captured_at > 0 ? ago(now - row.captured_at) : "";
      const staleTitle = `${name}-${copy("Kontingent", "quota")}: ${age ? `${copy("letzter Stand vor ", "last reading ")}${age}${copy("", " ago")}` : copy("kein aktueller Stand", "no current reading")} · ${copy("das Zeitfenster hat sich seitdem zurückgesetzt; der Wert wird nach dem nächsten Lauf aktualisiert", "the window has reset since; the value updates after the next run")}`;
      const staleText = narrowScreen() ? `${name} · ${age ? `${copy("vor ", "")}${age}${copy("", " ago")}` : "–"}` : `${name}-Agent · ${age ? `${copy("Stand vor ", "as of ")}${age}${copy("", " ago")}` : copy("kein aktueller Stand", "no current reading")}`;
      return {text: staleText, title: staleTitle, level: "stale"};
    }
    return {text: narrowScreen() ? `${name} ${left} %` : `${name}-Agent ${copy("noch ", "")}${left} %${copy("", " left")}`, title, level: used >= 95 ? "danger" : used >= 80 ? "warn" : "ok"};
  });
  const spendItems = (data) => {
    if (!data || data.ok !== true) return [];
    const cost = Number(data.cost_usd) || 0, limit = Number(data.limit_usd) || 0;
    const money = cost.toLocaleString(document.documentElement.lang || undefined, {style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2});
    const share = limit > 0 ? Math.round((cost / limit) * 100) : null;
    let text = narrowScreen() ? money : `${copy("API Monat ", "API month ")}${money}`;
    if (share !== null) text += ` · ${share} %`;
    let title = `${copy("API-Kosten im laufenden Monat", "API cost this month")} (${data.month || ""}): ${money}`;
    if (limit > 0) title += ` ${copy("von", "of")} ${limit.toLocaleString(document.documentElement.lang || undefined, {style: "currency", currency: "USD", maximumFractionDigits: 2})}`;
    title += ` · ${copy("laut ARIAs eigener Statistik; Anbieter-Guthaben ist per API nicht abfragbar", "from ARIA's own usage log; provider balance cannot be queried via API")}`;
    return [{text, title, level: share === null ? "ok" : share >= 95 ? "danger" : share >= 80 ? "warn" : "ok"}];
  };
  const paintChips = () => {
    const texts = isAgentPage ? chips.agent : chips.spend;
    document.querySelectorAll("[data-shell-quota], [data-plate-quota]").forEach((slot) => {
      slot.replaceChildren(); slot.hidden = !texts.length;
      texts.forEach((item) => {
        const chip = document.createElement("span");
        chip.className = `shell-quota-chip is-${item.level}`; chip.textContent = item.text; chip.title = item.title;
        slot.append(chip);
      });
    });
  };
  const paintQuota = (quotas, now) => {
    chips.agent = quotaItems(quotas, now); paintChips();
    // The Fischerman Terminal's gauge needle shows the highest quota use of a CURRENT reading (outdated readings do not move it).
    const used = (Array.isArray(quotas) ? quotas : []).filter((row) => Number.isFinite(Number(row.used_percent)) && !(row.resets_at > 0 && now && row.resets_at <= now)).map((row) => Number(row.used_percent));
    document.documentElement.style.setProperty("--ft-quota", used.length ? String(Math.max(0, Math.min(1, Math.max(...used) / 100))) : "0");
  };
  let spendData = null, spendAt = 0;
  const pollSpend = async () => {
    if (isAgentPage || document.hidden || Date.now() - spendAt < 55000) return;
    spendAt = Date.now();
    try {
      const response = await fetch("/stats/month-cost.json", {headers: {Accept: "application/json"}});
      spendData = response.ok ? await response.json() : null;   // 403 for non-admins: no chip
    } catch (_) { return; }
    chips.spend = spendItems(spendData); paintChips();
  };
  window.addEventListener("resize", () => { chips.spend = spendItems(spendData); paintChips(); });
  let plateApprovals = [];
  const paintPlate = (approvals) => {
    const status = document.querySelector("[data-plate-status]");
    if (!status) return;
    plateApprovals = approvals;
    const running = activity.runs.filter((run) => run.state === "running").length;
    const waiting = approvals.length;
    // background jobs of the main chat (running / detached, or waiting for a confirmation) count like agent runs (alpha1158)
    const jobs = window.AriaBackgroundJobs || {}, jobsRunning = Number(jobs.running) || 0, jobsAwaiting = Number(jobs.awaiting) || 0;
    let text = copy("BEREIT", "READY"), level = "idle";
    if (waiting) { text = copy(`${waiting} FREIGABE${waiting > 1 ? "N" : ""} OFFEN`, `${waiting} APPROVAL${waiting > 1 ? "S" : ""} OPEN`); level = "wait"; }
    else if (jobsAwaiting) { text = copy(`${jobsAwaiting} BESTÄTIGUNG${jobsAwaiting > 1 ? "EN" : ""} OFFEN`, `${jobsAwaiting} CONFIRMATION${jobsAwaiting > 1 ? "S" : ""} OPEN`); level = "wait"; }
    else if (running) { text = copy(`${running} AGENT${running > 1 ? "EN" : ""} ${running > 1 ? "ARBEITEN" : "ARBEITET"}`, `${running} AGENT${running > 1 ? "S" : ""} WORKING`); level = "run"; }
    else if (jobsRunning) { text = jobsRunning > 1 ? copy(`${jobsRunning} AUFTRÄGE ARBEITEN`, `${jobsRunning} JOBS WORKING`) : copy("1 AUFTRAG ARBEITET", "1 JOB WORKING"); level = "run"; }
    document.body.classList.toggle("own-work", jobsRunning > 0 || jobsAwaiting > 0);   // this page's own job: the main window breathes; a foreign agent run only colours the ring
    status.textContent = text; status.dataset.plateLevel = level; document.documentElement.dataset.plateLevel = level; paintClock();
  };
  const paintClock = () => {
    const clockNode = document.querySelector("[data-plate-clock]");
    if (clockNode) clockNode.textContent = new Date().toLocaleTimeString(document.documentElement.lang || undefined, {hour: "2-digit", minute: "2-digit"});
  };
  let lastPoll = 0;
  const poll = async () => {
    const hasRuns = activity.runs.length > 0;
    if (document.hidden) {
      hiddenSince ||= Date.now();
      // A tab in the background is exactly where the title shows an agent's state: keep following live runs, slowly.
      if (Date.now() - hiddenSince > 60000 && !hasRuns && Date.now() - lastPoll < 30000) return;     // alpha1174: a hidden tab still checks every 30 s, an approval from another device must not wait for the tab to be opened
      if (hasRuns && Date.now() - lastPoll < 10000) return;
    } else hiddenSince = 0;
    lastPoll = Date.now();
    try {
      const response = await fetch(endpoint, {headers: {Accept: "application/json"}});
      if (!response.ok) return;
      const data = await response.json();
      render(data.items || []);
      activity.runs = Array.isArray(data.runs) ? data.runs : [];
      activity.serverNow = Number(data.now) || 0;
      activity.polledAt = Date.now();
      paintActivity();
      paintQuota(data.quotas, activity.serverNow);
      paintPlate(Array.isArray(data.items) ? data.items : []);
    } catch (_) {}
  };
  window.addEventListener("aria:background-jobs", () => paintPlate(plateApprovals));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { void poll(); void pollSpend(); } });
  paintClock(); setInterval(paintClock, 15000); void pollSpend(); setInterval(pollSpend, 60000); void poll(); setInterval(poll, 2500); setInterval(() => { if (activity.runs.length) paintActivity(); }, 1000);
})();
