# Nexus long-term roadmap: a personal app platform

Owner direction, 2026-12-20. This is the "where it goes" document. The
checklists that track the work are in [`ROADMAP.md`](../ROADMAP.md), under
**Long-term tracks N1–N7**. Each track should get its own plan doc when it starts.

---

## 1. The idea in one paragraph

Nexus becomes a **personal app platform that runs on your own PC**. The hub
already routes chat, runs a scheduler and pushes alerts. Next, it also
**runs small apps**, and it has a **coding agent** that builds new one-page
apps from a template. Two clients reach it: a **desktop app** on the PC and
a **mobile app** that pairs with it. From either one you can use, build and
manage apps. All app data stays in a normal folder on the PC that you can
open: plain text, SQLite and photo files. Complex apps such as Trade Watch
still live in their own repos and connect the same way they do today.

## 2. User stories

- **Use:** on my phone I open "Trips" and add a note and a photo to this
  week's trip. Back at my PC, the photo is in `~/Nexus/apps/trips/files/` and
  the note is a Markdown file.
- **Build:** I tell Nexus "make me an app to track my kid's swim times:
  date, event, time, notes." A few minutes later I review a preview and
  tap Install, and it shows up in my app list on the PC and on my phone.
- **Manage:** from my phone I stop an app, roll it back to yesterday's
  version, or delete it. Its data folder stays until I delete that too.
- **Chat:** "how's my portfolio" still goes to Trade Watch, and "add
  dinner with Sam on Friday" goes to the Events app. The router doesn't
  care whether an app was built by hand or by the coding agent.
- **Own my data:** years later, with or without Nexus, I can open the folder
  and read my notes, query the SQLite files and browse the photos.

## 3. Two kinds of apps

| | **Complex app** (e.g. Trade Watch) | **Simple app** (template-built) |
|---|---|---|
| Who builds it | A developer, in its own repo | The coding agent (or by hand) from the Nexus template |
| Where its code lives | Its own repo and process | `~/Nexus/apps/<name>/` |
| Runtime | Its own container or host process | The Nexus app runtime (N1) |
| Contract | `APP-INTEGRATION-GUIDE.md` (manifest, commands, reports, `/notify`) | The same contract, generated from the template |
| UI | Its own web UI | One page served by the runtime, shown in the desktop and mobile apps |

Both kinds use **the same manifest contract**. That is what keeps the hub
generic (decision 8), and it keeps chat scoped to declared commands
(decision 4). The coding agent produces a **declared, fixed command set**
for every app it builds. It never gives the hub or an app open-ended tool
execution.

## 4. Where data lives

One root folder, chosen at install time (default `~/Nexus/`):

```
~/Nexus/
├── hub/                  hub config, button/notify tables, logs
└── apps/
    └── <app>/
        ├── app/          the app's code (template-built apps only), under git
        ├── data/         app.sqlite (WAL), and/or plain-text records
        ├── notes/        Markdown, one file per note, front-matter for fields
        ├── files/        photos and attachments, original filenames + date
        └── manifest.json
```

Rules:
- **Open formats only:** Markdown/plain text, SQLite and the original
  image files (JPEG/HEIC/PNG) with an optional `.json` sidecar for metadata.
  No proprietary blobs, and no database-only copy of a photo.
- **An app touches only its own folder.** The runtime gives each app its
  folder path and nothing else (N1, enforced more strictly in N3).
- **Backup is copying the folder.** Export and backup are features of the
  desktop app (N4), but a plain copy must always work.

## 5. Tracks

### N1: App runtime and template (the base for everything else)
The hub can install, start, stop and remove simple apps on the PC, and there
is one template that the coding agent and humans both start from.
- The template finishes the open H2 item, the reference "hello" app, and
  passes the contract test. Recommended stack: FastAPI + SQLite + one HTML
  page (HTMX or plain JS).
- The runtime is a process supervisor in the hub. Each app gets a free port,
  its data folder, a health check and restart-on-crash. It auto-registers in
  `apps.yaml`, which today is edited by hand.
- **Contract v0.2 changes** (the contract-change process applies: write it
  down, don't work around it):
  - a `ui` entry (the page path);
  - a `storage` declaration (which folders the app uses);
  - an `icon`/`display` block so the desktop and mobile apps can list the app.

### N2: Trade Watch as the reference complex app
Trade Watch stays in its own repo and connects through the hub as it does now.
This track finishes the switch-over and makes it the model for other complex
apps.
- Phase 3 steps 2–3 (retire the stock agent, enable `tradewatch-daily`).
- Trade Watch joins the hub network permanently (JOURNAL #14).
- In N4/N5, its web UI shows up inside the desktop and mobile apps,
  proxied by the hub, so it isn't only reachable at a tailnet URL.

### N3: Coding agent (app builder)
Builds simple apps from the N1 template. It does not build arbitrary software.
- Input: a short description plus answers to a few follow-up questions
  (fields, views, which chat commands).
- Output: a filled-in template (data schema, the page, command handlers,
  manifest), committed to git in `apps/<name>/app/`.
- **Gate before install:** the contract test and the app's own tests pass,
  the user sees a preview and taps Install. Updates are new git versions, so
  rollback is one tap.
- Generated apps get **no network access** and **no filesystem access
  outside their folder** unless the user approves it at install time.
- **Model (open decision, see §7):** template filling is a narrow task, so
  try the local 35B-class model first (IQ9 / `LLM_BASE_URL`). Use a cloud
  model only if local quality isn't good enough. Decide using a fixed
  benchmark of about 10 app requests.

### N4: Desktop app (PC)
Packages the hub, the app runtime and a bundled local LLM (M5) as one
install on macOS, Windows and Linux.
- Tray icon, app library, app view (each app's page), build-an-app flow,
  logs/status, and backup/export.
- Recommended stack: **Tauri** shell (small, native) with the Python hub
  as a sidecar process.
- The mini-PC/server deployment stays supported as "headless mode." The
  desktop app is a client that can also host.
- Replaces the Backlog items "Packaged installer" and "Custom
  mobile/desktop client apps."

### N5: Mobile app and pairing
A phone client that pairs with one hub.
- **Pairing:** the PC shows a QR code. The phone scans it and gets a
  per-device key. Devices can be listed and revoked from the PC.
- **Connectivity:** Tailscale first (already in place and secure). A hosted
  relay is a later, optional paid convenience, never required.
- **MVP features:** chat with Nexus (a second channel next to Telegram),
  push notifications (`/notify` and scheduler), open any app's page, and
  camera/photo upload into an app's `files/`.
- **Recommended path (80/20):** ship as an installable PWA served by the
  hub first. It covers chat, app pages, camera upload and web push. Go
  native (React Native/Expo) only for what a PWA can't do: background
  upload, share-sheet, or reliable iOS push.

### N6: Build, run and manage apps from mobile
- Start, stop, update, roll back and delete apps from the phone.
- Start a coding-agent build from the phone and approve the preview there.
  The build still runs on the PC.
- A per-app storage view with size and the last backup.

### N7: Included sample apps
Built from the N1 template, ideally by the N3 coding agent, which makes them
the agent's acceptance test as well as demos.

| App | What it does | Data |
|---|---|---|
| **Notes** | Quick notes, tags, search; "note: …" from chat | `notes/*.md` |
| **Events** | Track events and dates, reminders via the scheduler | `data/app.sqlite` |
| **Photo index** | Snap photos on mobile, indexed on the PC by date, place and tags; search later | `files/` + sidecar `.json`, index in SQLite |
| **Trips** | One record per trip: itinerary, notes, links, photos | SQLite + `notes/` + `files/` |
| *Later* | Habits, reading list, home inventory | |

The Photo index is a natural home for **on-device vision** (local tagging
and OCR on the PC or IQ9 NPU), and it stays local like everything else. The
family agent's calendar features can later move into **Events**, so that
agent can retire, following decision 8.

## 6. Order and dependencies

```
N2 (Trade Watch switch-over) ─────────────── runs in parallel, small
N1 runtime + template ──► N3 coding agent ──► N7 sample apps (built by N3)
        │                                   ▲
        └──► N4 desktop app ──► N5 mobile + pairing ──► N6 manage from mobile
```

N1 comes first because everything else either runs on it (N4, N7) or
produces apps for it (N3). N5 is usable as soon as N1 exists: a PWA works
against the headless hub.

## 7. Open decisions (owner)

1. **True north.** The current alpha target is "a stranger runs one setup
   step, connects Telegram, and has stock and calendar tracking." This
   direction implies a new target: "installs the desktop app, pairs a
   phone, builds a first app." Recommendation: keep the existing M5–M8 work
   that still applies (bundled LLM, guided setup), and redefine the alpha
   after N1 ships.
2. **Coding-agent model.** Local only (the current rule: no Claude API yet)
   or an optional cloud model for builds. Decide with the N3 benchmark.
3. **Always-on host.** A PC sleeps, and then the phone can't reach anything.
   That's the same failure that retired the Mac launchd bot (M4.5). Options:
   - keep the mini PC as the always-on hub, with the desktop app as a client;
   - accept "available while the PC is awake";
   - a small always-on relay that queues uploads.
   Recommendation: the mini PC stays the host for now.
4. **Mobile stack.** PWA first (recommended) vs native from day one.
5. **Commercial line.** The Backlog note stands: the self-hosted core stays
   fully capable. Paid extras are convenience only, such as a polished client
   or a hosted relay.

## 8. Non-goals

- Open-ended "agent does anything on my PC." Generated apps are scoped to
  their folder and their declared commands.
- A cloud copy of user data. Sync is phone ↔ your own hub only.
- Multi-user and sharing stay in the Backlog.
