# Navigation, Menus, and Extended View

Updated: 2026-11-17

## Purpose

ARIA's navigation is split into areas so daily work and technical maintenance do not compete in the same menu. The header, account menu, and section navigation follow the same structure.

## Header

The header shows the main navigation for the area you are currently using. Subpages should not suddenly switch to another main menu:

- Settings subpages keep Settings navigation.
- Admin subpages keep Admin navigation.
- Memory subpages keep Memory navigation.
- Recipes and Connections keep their own area context.

Detail functions live as cards or page content, not as changing special header menus.

## Account Menu

The account menu is the entry point for the large areas:

- Chat
- Memory
- Notes
- Vibe:Lab (coding agents, terminals and LLM windows, see its own help)
- Settings
- Statistics
- Updates, when relevant
- Help

When **Extended view** is active, **Settings** becomes an expandable account-menu entry with **Settings** and **Admin**. This keeps Admin reachable without overloading daily navigation.

## Extended View

**Extended view** replaces the older Admin Mode wording in the normal UI. It makes technical areas visible, but it does not change your role by itself.

Important:

- Only authorized admins can use admin functions.
- When Extended view is off, normal work areas remain visible.
- Technical system pages are hidden so daily use stays quieter.
- You can toggle the option under `/config/admin-mode`.

## Settings

`/config` is the calm Settings hub. It contains daily and operational options such as:

- LLM and embeddings
- appearance and language
- connections and recipes
- updates
- logs and backup
- access and security

Many technical details only appear when Extended view is active.

## Appearance and themes

Under **Settings → Personality → Appearance & Theme** you choose the theme set, palette and background style. The theme sets "Steampunk Lab" and "Fischerman Terminal" show a picture frame with living instruments: lamps, needles and tubes, and with the Fischerman Terminal also clocks and an oscilloscope, follow ARIA's state (idle, running, waiting for you). With "Reduce motion" set in the system, the effects stand still.

"Warp Core" needs no picture frame and leaves almost the whole screen to the app: translucent glass, a light orbiting the active window and a status bar with a ring at the bottom. While ARIA works the ring spins fast and turns orange; when something waits for you it pulses. On the desktop a slim bar on the right shows the quota. Every page is a window with two small cut corners (top left, bottom right) and a fine edge light. Jobs running in the background of the chat count as work too (the display follows the job poll, up to 10 seconds). Two small orange strokes in the frame (top left and bottom right) belong to the window. While ARIA works, the edge turns orange and breathes softly, a light runs along under the header and the ticks on the left edge run upwards. The background stays calm. The theme works on desktop, iPad and iPhone (on the iPhone with the same fine edge and the breathing edge while ARIA works, only with a smaller status bar and no side rails).

For "Warp Core" you set the main colour and the mark colour under **Appearance & Theme**: a hue slider with quick picks and an **Intensity** slider from calm to vivid (so very saturated colours such as `#00ff00` are possible). "Back to saved colours" returns to the colours saved last, not to the factory setting. For the older themes you can also lay **your own appearance** (five colours) over the template there; the preview changes at once and nothing is stored until you press "Save".

The frame applies per device and appears when the screen is large enough: on the desktop in large windows, on the iPad in landscape and portrait, and on the iPhone in portrait when ARIA runs as a home-screen app (not in a browser tab and not in landscape). Otherwise the screen stays without a frame. For the Fischerman Terminal you choose "With lab" or "Large" (lab only at the edge); on a tablet the frame always shows whole, without the lab. If a frame is missing, the **Display check** line on the page shows what the decision saw on this device.

## Admin

With the extended view switched on, `/config` doubles as the Admin overview. Admin is split into real groups:

- **System configuration**
- **Data & connections**
- **Memory**
- **Operations**
- **Recipes & learning**

Each group has its own page. Clicking an Admin group visibly changes the content instead of jumping to an anchor inside one long page.

## Memory

Memory is its own area:

- `/memories` shows the graphical Memory browser.
- `/memories/import` imports documents and memory data.
- `/memories/create` captures manual memories.
- `/memories/auto-memory` shows the personal model.
- `/memories/maintenance` collects technical maintenance.

Memory maintenance is no longer duplicated as a global Admin shortcut; it stays in the Memory context.

## Recipes

Recipes are structured as their own area:

- `/recipes` is the Recipes hub.
- `/recipes/mine` is the worklist for saved recipes.
- `/recipes/start` and `/recipes/templates` help with creation and import.
- `/recipes/system` shows the bundled system recipes.

## Connections

Connections are reachable through Settings, but keep their own area context. The overview is intentionally not a live status dashboard; operational signals belong in Stats or dedicated status pages.

## Mobile and iOS

On narrow viewports, menus, tabs, and help links may wrap. The account entry remains the central path when header navigation cannot show everything at once.

## Useful Update Tests

- open the account menu with and without Extended view
- check `/config`, `/config/access`, and `/config/operations`
- check `/memories`, `/memories/import`, `/memories/auto-memory`, and `/memories/maintenance`
- check `/recipes`, `/recipes/mine`, `/recipes/start`, and `/recipes/system`
- check the same paths on iPhone width
