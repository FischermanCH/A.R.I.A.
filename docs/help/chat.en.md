# Chat, Queue, and Confirmations

Updated: 2026-11-17

## Purpose

Chat is ARIA's workspace for questions, local context lookup, and controlled actions. ARIA should not only answer text; it should understand the goal, load context, plan an action when needed, apply guardrails, execute, and make the result inspectable.

## Prompt Queue

When ARIA is working, the composer stays active. New prompts are added to the queue and run sequentially afterwards.

You can:

- reorder waiting prompts
- edit them
- remove them

The queue survives a reload. If an answer is running, Chat continues it as a background job and automatically resumes the queue when that job finishes. In Vibe:Lab, the active run likewise continues and the preserved queue starts automatically afterwards.

## Composer and menu

Next to the composer, **⋯** ("More actions") opens the quick actions and **Export chat**. Enter sends, Shift+Enter starts a new line. When you read further up in the history, the down arrow jumps back to the newest message. In the chat list, pinned chats come first, followed by the chats grouped as **Today**, **Last 7 days** and **Older**.

## Managing chats

The title in the header opens the chat switcher. From there you can start an empty chat, search and reopen earlier chats, and rename, pin, archive or delete them after confirmation. **All chats** opens a dedicated view of active and archived conversations.

On **All chats** you organise chats in **folders**, including nested ones (up to six levels): **+ New folder** creates one, and every folder has a ⋯ menu for creating subfolders, renaming, moving and deleting, plus **New chat in this folder**. **Delete selection** removes several marked chats; ARIA asks for confirmation first.

A new chat never receives context from another chat. During the update, the previous history is migrated losslessly into **Previous history**, while the original JSON file remains as a backup. Archived chats are deleted after 90 days by default; administrators can change this under **Settings → Operations**.

## Deleting parts of a chat

You do not have to delete the whole chat. The **⋯** menu on your own prompt (**Round actions**) lets you:

- **Delete round**: removes that prompt and ARIA's answer to it.
- **Delete from here**: removes that round and every round after it.
- **Edit and resend**: loads the prompt into the composer for changes and sends it again.

Before deleting, ARIA asks for confirmation and tells you how many messages and how many linked memory entries are affected. **Undo** is available for ten seconds afterwards; only then is the deletion final and the linked memory entries forgotten. ARIA removes only entries whose stored provenance points exactly to the deleted rounds; text similarity is never used as deletion authority. Background jobs already started in that round keep running and are not cancelled silently. The same menu exists in the LLM windows of Vibe:Lab, which show the same chat.

## Cancelling the current request

The cancel button stops the current browser request. Read-only requests already sent to external systems may still finish server-side, but ARIA does not start a second queued item in parallel.

## Pending Confirmations

Actions with side effects or higher risk can require confirmation. ARIA shows these confirmation-required actions as their own visible queue item with status.

Available actions:

- **Run** executes the prepared action while the confirmation is still valid.
- **Plan again** puts the original prompt back into the queue or starts it again.
- **Discard** removes the pending confirmation.

Expired or invalid confirmations are not executed automatically. Plan the action again if you still want it.

## Reading Details

Under **Details**, ARIA can show:

- loaded sources from Memory, documents, or web search
- routing and Operator Trace lines
- planned capability, connection, and runtime boundary
- policy and guardrail decisions
- tokens, cost, and runtime

These details are especially useful when ARIA misunderstood a target or blocked an action.

## Exporting Chat

**Export chat** creates a Markdown export of the currently visible chat. The export includes user prompts, ARIA answers, token/cost/runtime badges, and all routing/debug/Operator Trace lines from Details, even when those details are collapsed in the browser.

ARIA first copies the export to the clipboard. If the browser blocks clipboard access, ARIA automatically downloads a `.md` file.

## Mobile and iOS

Chat uses a fixed mobile workspace with its own scrollable history. On iPhone/iPad, the composer, queue, and toolbox remain reachable. Long prompts and confirmation buttons may wrap so they are not clipped on narrow viewports.

On the iPhone the chat runs edge to edge; answers appear as plain text without a card frame, as in Vibe:Lab. When a question is answered as a background job, the complete answer appears directly in the chat window, not just a short summary with "View job →".

## Useful update tests

- submit a second prompt while a long answer is running
- reorder two waiting prompts
- edit one waiting prompt and remove another
- plan a confirmation-required action without running it immediately
- export the chat and verify that Details/debug lines are included
- check the same flow on iPhone width
