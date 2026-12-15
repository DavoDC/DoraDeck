# DoraDeck

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/G2G31WKOCN)

DoraDeck reads your Dreame L40 Plus robot vacuum's on-robot cleaning schedules from the command line, through Home Assistant. Dora is the author's nickname for the robot.

It decodes the raw schedule string the robot stores, prints every task as a readable table, and checks the tasks against a plan of run times. One local web page shows the week, Monday first, and edits the schedule.

## Status

- Command line: parse a raw schedule string, read the vacuum entity from Home Assistant, and check the schedule against a plan.
- Map tab: the saved or live robot map fits the window with no scrollbars. Scroll the mouse wheel to zoom toward the cursor, drag to pan, and use the + / - / Fit buttons. Rooms are picked by clicking, and the Cleaning setup panel sits beside the map.
- Floors: each saved floor map the Home Assistant integration exposes can be viewed on the Map tab, read only. Making a floor active asks you to confirm first.
- Room settings: pick a room on the Map tab, then change its cleaning mode, suction, passes (cleaning times) and cleaning order from drop-downs. Each change shows a confirm dialog that names the exact change before anything is sent, is logged to `data/logs/room-log.log`, and is refused while the robot is offline or its current values are unknown. The untouched value in a pair comes from the robot's live reading. Clearing an order resends the whole order list. Nothing is ever set by default or in the background.
- Map view: the empty border of the map is cropped automatically, so the map fits the window.
- Map Table: one row per room with Room, area (m2), minutes, Mode, Suction, Cycles, Per week and Order. Click a header to sort; the small menu button in each header sets that whole column at once, including "Order by Per week" (Daily rooms first, then 2 a week, then 1 a week). Changes show at once, with no waiting for a reload. Suction, Cycles and Per week are the weekly plan's own settings (saved locally), Mode can only be set to Vac, and Order is the robot's custom cleaning order. Only the floor on the robot can be changed.
- Editor (port 8478): add, edit and delete tasks in a draft, review exactly what would change, then send. The review is built from the robot's own list, and Home Assistant's copy is used only when the robot cannot be read, marked as such. If the robot's list changed after you reviewed it, nothing is deleted or written. A read-back that only Home Assistant could give is shown as not proof. Sending is switched on only for the supervised test on a real robot, and refuses fixture data.
- Settings tab: a view-only page of the robot's setup, wear, last run, lifetime totals, status (with Wi-Fi signal strength only, never the network name or address) and saved maps, laid out to fit one screen without scrolling.
- History tab: every run on the robot's cleaning history sensor as a table grouped by day (start, end, result with the stop reason, whole home or selected rooms, area, minutes, blocked rooms) with totals on top; times are 12-hour.
- Map tab picks one room per click; tick "Select several rooms" to pick more (remembered).
- Overview tab (leftmost): Dora's state and time in it, battery, and Dock, Locate, Pause and Stop buttons. Each asks first (Locate just beeps) and sends one gated call. Beside it: a state bar and activity list for the last 3, 6, 12 or 24 hours (hover for times and duration), from one read-only Home Assistant history call (cached 60 s, only while the tab is open). Tabs draw their last read at once and refresh behind it.
- Map tab "Start cleaning" button: starts Dora on the selected rooms of the active floor. It asks first (a preview with a single-use plan_id and a confirm dialog), works only while she is docked and online, and sends one call with the room ids so each room uses its stored mode, suction and cycles.
- A tray icon (needs `pystray` and Pillow) shows the robot state as a dot on the app icon. Open and Quit are in its menu, and two quick left clicks open the page.
- The first write to a real robot is a supervised test; read the result back before relying on it.

## Setup

You need Python, a Dreame L40 Plus connected to Home Assistant through the [Tasshack Dreame Vacuum integration](https://github.com/Tasshack/dreame-vacuum), and a Home Assistant long-lived access token.

1. Copy `config/config.example.json` to `config/config.json`.
2. In Home Assistant, open your profile, go to Security, and create a long-lived access token.
3. Paste the token into `ha_token` in `config/config.json`, and set `ha_url` and `entity_id` for your install.

Optional: copy `config/plan.example.json` to `config/plan.json` and list your own base rooms and per-day extra rooms for the weekly plan (also gitignored). Without it the synthetic example is used.

Optional: copy `config/planner.example.json` to `config/planner.json` for the reference values (minutes per m2, daily base rooms, pins). "Load weekly plan" then measures each room on the robot map and balances the week by minutes; without a readable map it falls back to `plan.json`. See `docs/AreaPlanner.md`.

`config/config.json` is gitignored, so the token stays on your machine. The environment variables `DORA_HA_URL`, `DORA_HA_TOKEN` and `DORA_HA_ENTITY` override the file.

## Usage

```
python src/dreame_sched.py parse "<raw schedule string>"
python src/dreame_sched.py read
python src/dreame_sched.py check "<raw schedule string>"
python src/dreame_sched.py probe [--json] [--all] [--raw] [--brief] [--audit] [--live] [--width N] [--fixture FILE] [--history-fixture FILE]
```

- `parse` decodes the raw string into a table of tasks.
- `read` fetches the vacuum entity from Home Assistant and prints any schedule attributes.
- `check` compares the decoded tasks with a planned run time.
- `probe` is a read-only one-screen view: robot, tasks with room names, next fire times, last sends, the five newest cleaning runs (from the `sensor.<vacuum>_cleaning_history` sensor), a last-run summary and log ages. `--json` for machine use. Read budget: a probe run within 30 s of the last read reuses `data/cache/state.json` and `data/cache/history.json` and makes no HTTP call; an older cache gets one GET per sensor that refreshes it; `--live` forces those GETs. Only GET is ever sent. The GET goes to Home Assistant only (one long-lived token, no per-call sign-in); the vacuum integration polls the vendor cloud itself (iot_class cloud_polling), so a probe never adds cloud load or a vendor sign-in.

The editor has a windowless launcher. Double-click `scripts/DoraDeck.bat`, or from a terminal:

```
python src/doradeck_edit.py --launch      start windowless, replace an earlier DoraDeck, open the page on a fresh start (a replacement reloads the open page instead of adding a tab)
python src/doradeck_edit.py --check       print the URL, pid, boot id and build, exit 1 if not running
python src/doradeck_edit.py --stop        stop the editor
python src/doradeck_edit.py --preflight   check the config and the port
python src/doradeck_edit.py --fixture tests/fixtures/ha_state_sample.json   offline demo, never reads or sends to the robot
```

The editor binds to the loopback address only. Set `DORADECK_NO_TRAY=1` or pass `--no-tray` to skip the tray icon. `python scripts/ui_check.py` loads the editor in a real browser against the offline fixture and fails on any console error (needs `playwright` and Chrome).

Run the tests with `python -m pytest -q`.

## Reminders

Optional: a `reminders` list in `config/config.json` shows read-only reminders on the week view, such as a clean of another floor every 14 days. Nothing is written to the robot, and the page has no "mark done" button: update `last_done` in the config after each run. Each entry has:

- `id` and `name`: the id, and the label shown on the page. `name` is required.
- `every_days`: whole days between runs, 1 to 365. Required.
- `days`: the weekdays it can go on, from `Mon` to `Sun`. Unknown names are dropped, and an entry with none left is skipped.
- `pick`: `lightest` (the listed day with the fewest planned minutes) or `first` (the first listed day).
- `last_done`: `YYYY-MM-DD`, or `""` when never done (then it is due now).
- `steps`: the text shown as a tooltip, cut to 300 characters.

The file is read on every page refresh, so an edit shows without a restart. A missing, broken or empty list shows no reminders. The example entry is in `config/config.example.json`.

## Documentation

Start with [docs/README.md](docs/README.md). It covers the schedule string format, the Home Assistant integration, verified robot facts, network setup for a 2.4 GHz-only robot, Valetudo status, and related projects.

## Safety

Sending is gated in code, and the editor refuses it for offline fixture data. A send needs a per-launch CSRF token, a reviewed single-use plan that the server rebuilt itself, a check that the robot's list has not changed since review, and a read-back from the robot afterwards. Room, floor and clear-order changes also need a single-use confirm plan that the server issues from a preview. The saved plan and cached files are replaced whole, so a crash never leaves half a file. The token is never printed and is kept in a gitignored file.

Nothing is sent to your robot unless you turn sending on. Schedule writes stay refused until you create `config/WRITE_APPROVED` yourself, and every other robot action (rooms, floor, start, dock) asks for a preview and a confirm first. Read-only use (`parse`, `read`, `check`, `probe`) never writes. Try the first write as a supervised test.

**Status:** Active development.

## License

PolyForm Noncommercial 1.0.0. Free to use, study and change for personal and other noncommercial purposes; selling it or using it in a business needs separate permission. See [LICENSE](LICENSE).

Use at your own risk. It is tested and the writes are gated, but you are responsible for your robot. Try the first write as a supervised test.
