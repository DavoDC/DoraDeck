# DoraDeck design

DoraDeck is a desktop web editor for one robot vacuum's on-robot schedule. One person uses it at a desk, usually to change a task and send it. It borrows the Dreame mobile app's mental model (map, rooms, mode, suction, cycles) but is built for a wide screen, a mouse and the keyboard, and it is dark only.

## Subject and job

Primary job: change Dora's schedule with few clicks and no surprises. Everything that writes to the robot goes through a review step that shows the exact string, and only the person clicking Send writes. The design therefore favours legibility and calm over decoration.

## Colour (dark only)

| Token | Hex | Use |
|---|---|---|
| paper | #12171B | page background |
| card | #1B2126 | header, drawer, modal surfaces |
| raise | #232B31 | controls, rows, hover |
| ink | #E7EBED | text |
| mute | #93A0AA | secondary text, disabled labels |
| signal | #F2C230 | the one accent: selected tab, selected option, primary action |
| add / edit / del | #4FB37A / #E0A23A / #E5655A | draft state only: new, changed, deleted |

The Dreame app uses a warm sand accent on light grey. Here that becomes one amber signal on slate, so selected state is the only bright thing on screen. Draft colours never double as decoration.

## Type

Bahnschrift (falls back to Segoe UI, then system-ui), one family, weights 400 and 700. Sentence case everywhere, no all-caps labels. Base 15px, line height 1.4, headings 20px. Task strings in review use the system monospace.

Form controls (button, select, input, textarea) inherit the app font and the select is restyled; never leave a browser default font on any control (the owner, 2026-12-05). A test guards it.

## Layout

```
[icon DoraDeck] [Map | Schedule | Settings]            (o) Robot  Battery  Tasks 8 of 10  Live
------------------------------------------------------------------------------------------
Map       map with clickable rooms | mode, suction, cycles panel on the right (app's "New setup")
Schedule  Monday-first week grid, task cards, draft bar "N changes, Review and send"
Settings  per-room suction and cycles defaults, history, device status
```

- Top bar is always visible: liveness dot (pulses when online, grey when offline), battery, state, tasks counter (amber at 9, red above 10).
- The mobile bottom sheet becomes a right-hand panel on wide screens and a modal below 900px.
- Left aligned throughout. Lines under 80 characters.

## Mode, suction and cycles (parity with the app)

The task panel shows the app's three mode choices as icon buttons: Vacuum, Mop, Vac and Mop. Vacuum is selected and the other two are greyed out and unclickable (`aria-disabled`, not focusable as actions, with a tooltip "Dora is vacuum only here"). They stay visible on purpose: they tell the person at a glance that nothing here can ever send a mop or water setting. The default is vacuum only. The room-setting writer honours `allowed_cleaning_modes` in `config/config.json` (absent means vacuum only; names vacuum, mop, vacuum_and_mop, mop_after_vacuum), but this panel is unchanged and still shows the mop modes as unclickable.

Suction is four icon buttons (Quiet, Standard, Intense, Max). Cycles is three (x1, x2, x3). Each room in a task carries its own pair, like the app's per-room setup. Today these are compact selects in the drawer; the target is the icon rows above.

## Motion

One purposeful motion: the liveness pulse (2s, off under reduced motion). Everything else is a direct response to a click (modal open, selection change) and under 150ms.

## Quality floor

Visible 3px focus ring on every control, full keyboard use, contrast at least 4.5:1 for text, reduced motion respected, errors in plain words with detail in the log (never jargon in the UI).

## The memorable thing

The robot's own map as the home screen, with rooms you click to set up, and an amber signal that only ever means "this is selected". Nothing else competes with it.

## Build order

1. Mode row with the two disabled modes (done with this doc).
2. Map pane read-only, then the right-hand setup panel on it.
3. Icon rows for suction and cycles.
4. Settings pane, history, device status.
5. Map buttons (Start, Dock, Zone): confirm dialog, vacuum only, the owner clicks.

## Map labels and the Map table

Room labels on the map are dark pills sized to their text, with a white outline so they read on any room colour. After drawing, a spacing step nudges overlapping pills apart and keeps each one inside the map. The Map table colours its cells by meaning and darker always means more: the columns run Room, Mode, Suction, Cycles, then Per week, and the Room setup panel uses the same order. Mode, Suction and Cycles are all dropdowns (only Vac can be picked, the mop modes are greyed). Room setup shows only a hint until a room is picked. On map labels the mode is a short word (Vac, Mop, Vac+Mop) or a small ? circle when unknown, then the suction and cycles badges; blue for suction, green for cycles and violet for cleans per week. The table uses the full page width with a short plain-language panel beside it that stacks under the table on narrow screens.
The mode badge on the map is slate with light text rather than green, so the only bright thing on the map stays the amber selection. Map colours are calmer overall, and floor names are shown with a capital first letter and a capital M on a trailing Map.
The Per week cell explains in its tooltip that the value is kept in DoraDeck only, so it works offline.

Column operations (observed 2026-12-13): the column headers Mode, Suction, Cycles, Per week and Order each carry a small menu button that sets that column for every room. Mode, Suction and Cycles ask for one confirm covering all rooms, then send one room-edit per room in turn. Per week is saved in DoraDeck only. Order has "Order by Per week" (Daily first, then 2 a week, then 1 a week, current order kept inside a group; `POST /api/order-by-frequency`, same gates and two-step confirm as `/api/clear-order`, the old order saved first as the undo record) and "Clear the order". Rows with equal values in the sorted column fall back to the cleaning order, then the name, so the table reads in cleaning order.

Freshness rule (observed 2026-12-13): Home Assistant lags the robot by several seconds, so a re-read right after a write draws the old values back. Every write path therefore applies the server's reply to the page at once (suction, cycles, mode and the whole order list come back in the reply), and the delayed map re-read waits 9 s. A new write path must do the same: show the reply immediately, never wait for a re-read.

## Confirms and read-back messages

Every change that reaches the robot (room settings, floor switch) shows a confirm dialog that states the exact change, from the server's own preview, before anything is sent. The dialog is the in-page modal, Cancel is focused, and the change is not sent until the person chooses the confirm button.
A read-back that does not match is listed by what differs: not on the robot, on the robot but not in the draft, or different on the robot. The draft is kept so nothing has to be re-entered, and the message says to reload to see what the robot has now.
A match that only Home Assistant could give is shown as unconfirmed, with the plain words "not proof" and a pointer to the app. The draft is cleared only after a verified match.

## History tab and map controls (decided 2026-12-13)

History is one table, not cards. One header row at the top; each day is a single merged cell down the left (weekday and date, then that day's area and minutes) with a strong line between days. A header row inside each day, or a colour per day, was rejected: repeated headings add eye travel, and seven arbitrary colours clash with the green and red that already mean result. All times are 12-hour (2pm, 2:05pm); the page uses one `t12` helper. Rows never wrap; blocked rooms are shortened to "Room 4 (door)". No expandable rows: a row with one extra fact is not worth a click, so Start, End and Type sit in the row. The table is as wide as its content (never capped), so no cell wraps; the page scrolls sideways before a row wraps. Runs inside a day go earliest first, days newest first. Rooms are a guess from the schedule task that held at the run's start: italic and muted, labelled once in the column header ("guessed from schedule"), never repeated per row, and blank when no task matches. The class is `hrooms`, not `rooms`, because the global `.rooms` chip-row rule would break the cell.

The map's "Select several rooms" is a small switch under the map, left, in the note row, because it changes how map clicks behave. Off by default (one room per click); the choice is remembered. It is hidden on a saved floor, which is view only.

Floor switching: the tab for the floor Dora is on carries a green dot (hover says so) instead of an "Active" word. When viewing the other floor, one quiet line ("Dora is on <floor name>") and a small outlined "Make active" button follow the tabs; the "Nothing starts cleaning" reassurance lives in the button's tooltip and the confirm dialog.

Floor per run (decided 2026-12-15): its own "Floor" column after Type (a separate column scans and sorts better than text glued onto the type). The history sensor has no floor, so DoraDeck keeps every `updated_at` stamp it sees on the saved-floor cameras in `data/cache/floor_stamps.json` (gitignored) and tags a run with the floor whose stamp is nearest its start or end within 10 minutes (`src/floor_stamps.py`). A run with no stamp but a guessed room list (from the schedule) gets the one floor that has all those room names, shown in italic as a guess; a list that fits two floors or none stays blank, and a whole-home run is never inferred from rooms. Weekday and size guessing was rejected: a normal whole-home run looks the same. The page only reads, and the stamp file is the one write.

Lessons: a status field can be a task type, not an outcome (check real values before colouring); a numeric field can be a timestamp (check magnitude before labelling it a count); a constant field is not worth showing.

Result colour: "Done" is a pale green pill, a failed run a pale red pill carrying the stop reason, and a failed row's other cells are tinted faintly red so a bad run reads across the whole row. Pale fills with light text keep contrast on the dark card; the colours are used for result only, never for days.

Map labels: the room name on each map label takes that room's own map colour (yellow, green, light blue, blue), the same colour used for the room name in the side panel and the Map Table. The selected label is the exception: dark text on gold.

Side panel: "Clear selection" is a small outlined pill with a cross in the panel's top-right corner, level with the "Room" heading, instead of a grey block under the room name. It is secondary, so it is quiet until hovered; the visible word is "Clear" and the accessible name stays "Clear selection".

Start cleaning (2026-12-13): the panel's last control is one full-width gold button, "Start cleaning <room>" or "Start cleaning N rooms", the page's only gold fill beside the selected map label, so the one action that moves the robot is the loudest thing in the panel. It is disabled with a plain reason underneath (offline, not docked, or viewing the other floor). Clicking it opens the confirm dialog, which says Dora leaves the dock and tells the owner to clear the floor; Cancel is focused. Several picked rooms show each name in its own map colour.

Room colour use: the colour names the room; gold means "selected or act here". They are kept apart on purpose, because yellow rooms exist and a gold selection on a yellow room must still read as selected. Room colour is used on the map labels, the panel heading and the Map Table room names. Worth adding later: Schedule task rooms and History blocked rooms (History has ids only, so it needs the name lookup).

## Tabs load instantly (owner, 2026-12-13)

A tab never shows a blank wait. Map, floors and History draw the last read at once (kept in memory, the map and floor list also in browser storage) and check for a newer one behind it; an unchanged answer redraws nothing, a changed one replaces it. The map picture is kept as a data URL for the session. While a first read is pending the pane shows a grey shimmer skeleton (still for reduced motion). Overview: the card says "Since 3:26pm" while the header pill says how long ("Docked 6h"); the activity range (3, 6, 12, 24 h) defaults to the shortest that shows any non-docked activity, hovering the bar shows state, times and duration, and each activity row shows how long it lasted. Speed finding: on Windows a browser tries ::1 before 127.0.0.1 for localhost, and a closed ::1 port refuses slowly (0.2 to 2 s per connection, and the server opens one per request), so the editor also listens on ::1; requests dropped from about 0.2 s to under 60 ms. Reload on Map: the map read starts at once, not after the state read, and the last picture per floor is kept as a data URL in browser storage (`doradeck.imgs`), so the map is drawn about 30 ms after a reload with no empty box; the real picture is fetched behind it and swapped in only if it changed.

## Tab policy (owner, 2026-12-13)

Keep the tab set minimal: Overview (leftmost), Map, Map Table, Schedule, History, Settings. A new feature goes into an existing tab first; a new tab needs a reason an existing one cannot hold. Decision (2026-12-13, revised the same day at the owner's request): one Overview tab, leftmost, holds the robot state with time in it, battery and the quick actions Dock, Locate, Pause and Stop; the Map tab stays untouched. Actions are one gated call per click with no polling, and one read 4 s later. The header shows online and battery on every tab, so it also shows the robot state with time in it (for example "Sleeping 6h"); the day bar and activity list sit on Overview beside the robot card (built 2026-12-13); quick actions (dock, locate, pause, stop) sit on Overview behind the preview plan_id (HA vacuum services, shape unverified live). Diagnostics live in Settings (Wear left, Lifetime, Status groups). Observed 2026-12-13 against Home Assistant: nearly every item on the HA Diagnostic card is already in Settings; the only gap on the vacuum attributes was Mop pad % (added to Wear left); Problem, Maintenance and First cleaning date are separate sensor entities and not read (Error is already shown). Reset, Backup and Reload are write buttons and stay out until the owner approves.
