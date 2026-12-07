# Vibe:Lab

Vibe:Lab brings coding agents, terminals and ARIA's main chat into one working view.

## First steps

As long as nothing is set up, Vibe:Lab shows three cards in this order:

1. **Set up a coding agent** (administrators only): you bind Codex or Claude Code to an SSH host. This step is optional for plain LLM chat; it is required for uploads, metrics and coding-agent windows.
2. **Create project**: you choose the project folder and the coding agent, which determines the SSH host.
3. **Create a workspace**: a workspace stores one to four windows and their arrangement.

## Projects, agents and workspaces

A **project** consists of a project folder and the SSH host it lives on. In Vibe:Lab, "connection" always means this SSH connection. You create the project once under **Projects** (`/vibelab/projects`). You attach as many **coding agents** to it as you like, for example Codex and Claude Code for the same folder: in the **project settings**, in the "Attached coding agents" section, with **Add a coding agent**. ARIA sets the agent up on the project's host and checks it once. All agents of a project run through the same host. **Detach from project** removes an agent from the project again (the default agent can only be detached once another default is chosen). The third tab, **Coding agents**, manages the set-up coding agents themselves.

Autonomy, model and effort are set **per agent**, so Claude can have more rights than Codex on the same project, and the other way round. The **default agent** applies when a window does not choose another one. Each coding-agent window picks which attached agent it uses (below the composer). LLM chat and terminal windows only need the project.

A **workspace** stores only an arrangement of up to four windows; it has no folder of its own. Create, rename or delete one from the top bar; layout changes are saved automatically. Deleting a workspace deletes neither projects nor agents nor their work data.

## Project settings

On a project's page (**Edit** in the project list) you will find:

- **SSH connection** (display only) and **Default agent**: new coding-agent windows start with this agent.
- **Name**, **Description** and **Project folder**. The project folder is the security boundary for agents, uploads and read access. **Browse folders** picks it on the host; if it does not exist yet, ARIA shows a preview and creates it after your confirmation (optionally as a Git repository).
- **Default window type** and **LLM profile** (a saved profile or ARIA's standard LLM).
- **Thinking view** (Off, Concise, Detailed): shows the provider's summaries and plans; reasoning tokens may be billed.
- **Upload quota (MiB)** for the project's exchange files and **Archive completed runs after days** (default 7, 0 turns it off).
- Per attached agent: **Autonomy**, **Model** and **Reasoning effort**. The field descriptions are behind the ⓘ next to the section title.

The project list also shows upload usage and the project's working copies. **Clean up working copies** removes only clean working copies whose changes were already applied, and asks you to type the project name to confirm.

## Windows and layout

- **LLM chat** shows the same active conversation as ARIA's main chat by default, including its history and memory. A particular conversation can be bound explicitly later.
- **Coding agent** works with the selected agent in its folder and is available to administrators.
- **Terminal** gives administrators a direct shell through the selected connection (see below).

In the header of each window you choose the project and window type (on small screens behind the ⋯ "Project and window type"). The **Layout** menu at the top offers 1 to 4 windows: with 2 windows **Side by side** or **Stacked**, with 3 windows **Focus** or **Columns**. The splitters between windows can be dragged, and windows can be reordered by their header. The layout stays saved.

## What the agent is doing

A chip in the header of every coding-agent window shows the state: **Working** (with the current step, the running time and the last output), **Waiting for you** (an approval or question is pending), **No output** (a long command or a thinking pause is possible) or **No connection**. The ARIA logo at the top left and the browser tab title follow the same state on every page: pulsing green while an agent works, amber for an open approval, dashed when idle or when the connection is lost. Vibe:Lab also shows the coding agent's quota once the service has reported it (for example "Codex-Agent 82 % left" or "Claude-Agent 64 % left"; the word "Agent" is dropped on phones). The **Context** chip in the window header shows how full the agent's context window is, once the agent has reported a value.

Under each question of a run there are two small actions. **Reuse prompt** puts the question back into the input field so you can adjust and send it again without retyping it. **Remove step** hides the question and its answer from the view, for example after a failure. This only changes the view: the coding agent still remembers the step, and its file changes stay. A running run and the only remaining step cannot be removed.

## Composer, model and commands

By default the composer at the bottom continues the latest run ("Continues: …"). **New run** starts with fresh context. If you choose **Resume** on an older run, the chip **Continue from:** appears above the composer with that run's task; **Cancel** in the chip drops the choice again.

The ⋯ menu next to the composer contains, depending on the window: **New run (fresh context)** or **New chat**, **Upload file**, **Save run as note**, **Open notes**, **Export chat**, **Exchange files · Development history**, **Run archive**, **Notifications**, **Sound**, a link to the agent's **Autonomy**, and for running or finished runs **Technical details**, **Show changes** and **Cancel**. In coding-agent windows you also choose **Model** and **Reasoning effort** there; the choice applies to this window, and the list comes from the agent itself.

Commands in the input field (start with `/`, a suggestion appears):

- Coding-agent windows: `/cls` and `/clear` (archive the window), `/new` (new agent run), `/cancel` (cancel the run), `/diff` (show changes).
- LLM chat windows: `/cls` and `/clear` (archive the window), `/new` (new conversation), `/note` (save as note), `/export` (export history).
- Terminal windows: `/clear` (clear), `/reconnect` (reconnect).

**Cancel** (or `/cancel`) stops a running run; afterwards it shows as "Cancelled". If the agent has been silent for more than two minutes, the run shows "No response from the agent for … s" with **Stop** and **Stop & continue**: the latter stops the run and puts a continuation ("Continue where you left off.") into the input field, ready to send.

## File exchange and images

With **Upload file** in the ⋯ menu or with **Exchange files · Development history** you place files in a dedicated exchange folder on the project's host, outside the project folder (it is not tracked by Git). The side panel shows the destination, the list of files with their path (**Copy** takes the path over for the agent) and **Delete**. Storage per project is limited by the upload quota. Images (PNG, JPEG, WebP, GIF; at most 4 MB, HEIC is not supported) can be attached directly to a message, at most four per message; if the model cannot see images, the file still remains in the exchange folder. The side panel also holds the project's **Development history**.

## Isolated work and approvals

Each agent run uses its own **working copy** (a Git worktree). Your **project folder** is your own folder and stays untouched until you apply the changes. **Show changes** displays beforehand what the agent changed.

A finished run with changes shows "Not applied yet" with two actions:

- **Apply to project folder** first loads a preview (diff, number of commits, target folder and branch). Only the second click on **Apply to project folder** writes the changes locally into the project folder, with no push. The run then shows "Applied", and **Undo** reverses the transfer. If you and the agent changed the same places, ARIA stops and changes nothing.
- **Discard changes** resets the working copy after a confirmation; the run then shows as "Discarded".

Before a **new** run starts, ARIA checks the project folder. If it has changes that are not committed yet, the agent does not see them because it works in a copy of the last commit. ARIA then asks before starting (your text stays in the input field): **Save state and start** creates a private copy of your uncommitted changes (your branch and files stay unchanged, nothing is pushed) and the agent starts from that copy. **Start anyway** begins from the last commit. With very many or very large new files, saving is not possible. Commit them or add them to `.gitignore`. To apply the result you have to commit your own changes afterwards. If the folder cannot be checked, the run starts anyway and shows a small warning. Continuing a run does not ask this question.

**Autonomy** is chosen per agent, and each level includes the lower ones:

- **L0**: every action asks first.
- **L1**: reading inside the working copy is allowed, everything else asks.
- **L2**: additionally edits files inside the working copy without asking.
- **L3**: additionally runs commands without asking. This level runs **sandboxed** (bubblewrap on the host): the agent can read the system but only writes the working copy, its own agent files and the additional paths set in the agent settings; SSH keys and cloud credentials are invisible. If bubblewrap is missing on the host, L3 does not start until you install it or deliberately switch the protection off for this agent (then L3 runs **not sandboxed**, with your user's rights). If the host cannot sandbox (bubblewrap is missing or not allowed to start, for example on Ubuntu 24.04), ARIA asks you once in the browser at the start whether this agent should run without the sandbox, and shows the set-up instructions; every run says "not sandboxed", and you can switch it back in the project settings.

The level the agent is currently set to applies, including to follow-up tasks. ARIA's hard safety rules and confirmation apply at every level. An uncovered action displays **Approval required** close to the composer with **Allow once**, **Deny** and, under ⋯, **For this run**; the ⓘ explains why you are asked. **Continues** marks an existing run.

If a run ended because ARIA restarted (for example during an update), it states the reason; use **Resume** to pick it up. If a run fails, ARIA shows the agent's own explanation.

### Unsent text is kept

When you switch the coding agent, the project or the window type in a window, the page reloads. Text you have already typed into the input field but not sent yet is remembered by the browser per window and put back afterwards. It stays in this browser tab only (not on other devices) and disappears as soon as you send or empty the field. Attached files do not come back.

### Viewing pictures, attachments and reading mode

- **Enlarge pictures:** A click on a picture (in a sent prompt or as a tile under the input field) opens it large. A click, the ×, or Esc closes it.
- **Attachments after sending:** The tiles disappear once the prompt is sent. While a run is working, the queue holds text only: send with an attachment once the run has finished; ARIA tells you.
- **Carrying on after "Done":** Unless you chose "New run" yourself, the input field switches to "Continues" when a run ends.
- **Reading mode (iPhone only):** Switch it on in the "⋯" menu next to the workspace. Header, project bar, window header and input field step aside and the run text gets the whole screen. A thin bar stays on top with the run status, "↓" (to the end) and "Write" (back). The mode is never remembered: reloading always brings you back to the normal view. A pending approval stays visible.
- **Window width on the iPad:** With two windows side by side, drag the line between them with your finger to the left or right (portrait and landscape). The device remembers the width; the saved layout stays unchanged.
- **Empty answer and cost:** If the agent ends a turn without a single character, ARIA shows it as an error ("The agent did not answer") instead of "Done"; your prompt is back in the input field. The dollar amount on a run is a value at API list prices (an estimate), not what your subscription costs.

### New run with handover (long runs)

The longer a run gets, the more expensive every further step becomes, because the agent reads the whole history again each time. When one turn costs at least the amount set in the coding-agent settings under "Suggest a fresh run from (US$ per turn)" (default 1 $, 0 turns it off), ARIA suggests a new run. You can also choose it at any time from the ⋯ menu of a finished run: **New run with handover**.

You find the **Handover** button in the row under the run (next to "Resume" and "Archive"). It works after every way a run can end: done, merged, error (for example the time limit) and interrupted. A run that ended with an error can also be resumed or continued by handover. The time the agent waits for your approval does not count towards the total time limit.

1. ARIA asks the **same agent** for a short handover (goal, state, decisions, open points, important files). This is a normal, visible turn and costs little while the history is still cached.
2. Under the answer you get **Restart with this handover**. The text goes into the input field and you can edit it.
3. **Send** starts a **fresh run** with a fresh conversation but with the files of the old run (not the state of your project folder). Work the old run left uncommitted is saved as a commit first. Your project folder and branch stay unchanged.

## Terminal

A terminal window opens a direct shell through the project's connection. You enter the commands yourself; ARIA does not record them (the ⓘ next to "Direct terminal" repeats this). A key bar (Esc, Tab, Ctrl, arrows, `|`, `~`, `/`) helps with touch input. The ⋯ in the window header ("Terminal actions") offers **Clear**, **Reconnect** and **End terminal**. If the connection drops, a **Reconnect** button appears in the terminal.

## Notifications and sound

In the ⋯ menu you switch **Notifications** and **Sound** on or off per browser. When a run ends or needs an approval while the tab is in the background or another window is active, the tab title shows "● Approval needed" or "✓ Done", and with notifications on a browser notification appears as well.

## Archive and notes

`/cls` and `/clear` archive the open agent runs, **Archive older runs** only the older ones; the page reloads afterwards, and a notice lets you undo the archiving. Finished runs are also archived after a configurable number of days (default 7; 0 turns it off) and are never deleted automatically. In the **Run archive** you restore runs or delete them permanently.

**Save run as note** (in the menu next to the composer and in the ⋯ of a finished run) stores the task and the result as a note in the folder `Vibe-Lab/<month>`. In an LLM chat window the same menu item saves that window's chat.

## Phone and iPad

On the **iPhone** Vibe:Lab shows one window; a single **⋯** at the top opens the menu of the active window (project and type, workspace actions). The number of archived runs is in the menu next to the composer. On the **iPad** at most two windows are visible at once (the active one and its neighbour; a running task or an approval brings its window to the front). The saved layout stays unchanged; the layout menu offers 1 or 2 windows. Controls have a touch target of at least 44 pixels on phone and iPad.

## Technical notes and troubleshooting

Uploads and runs remain attached to the agent. Vibe:Lab synchronises running state across open devices. If a host is unavailable, history remains intact; check the connection and use **Try again**.

If a run hangs → **Technical details** (in the ⋯ of the run) → **Copy**. The details contain the run state and, for Claude runs, why the connection ended, but no secret credentials.
