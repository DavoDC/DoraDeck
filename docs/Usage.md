# Usage

The command line, the editor launcher, and the reminders list. For installation see [Setup.md](Setup.md).

## Command line

```
python src/dreame_sched.py parse "<raw schedule string>"
python src/dreame_sched.py read
python src/dreame_sched.py check "<raw schedule string>"
python src/dreame_sched.py probe [--json] [--all] [--raw] [--brief] [--audit] [--live] [--width N] [--fixture FILE] [--history-fixture FILE]
```

- `parse` decodes the raw string into a table of tasks.
- `read` fetches the vacuum entity from Home Assistant and prints any schedule attributes.
- `check` compares the decoded tasks with a planned run time.
- `probe` is a read-only one-screen view: robot, tasks with room names, next fire times, last sends, the five newest cleaning runs (from the `sensor.<vacuum>_cleaning_history` sensor), a last-run summary and log ages. `--json` is for machine use.

Read budget: a probe within 30 s of the last read reuses `data/cache/state.json` and `data/cache/history.json` and makes no HTTP call. An older cache costs one GET per sensor, and `--live` forces those GETs. Only GET is ever sent, and only to Home Assistant (one long-lived token, no per-call sign-in). The integration polls the vendor cloud itself, so a probe never adds cloud load or a vendor sign-in.

## The editor

Double-click `scripts/DoraDeck.bat`, or from a terminal:

```
python src/doradeck_edit.py --launch      start windowless, replace an earlier DoraDeck, open the page on a fresh start
python src/doradeck_edit.py --check       print the URL, pid, boot id and build, exit 1 if not running
python src/doradeck_edit.py --stop        stop the editor
python src/doradeck_edit.py --preflight   check the config and the port
python src/doradeck_edit.py --fixture tests/fixtures/ha_state_sample.json   offline demo, never reads or sends to the robot
```

The editor listens on the loopback address only (port 8478), so other machines cannot reach it. Set `DORADECK_NO_TRAY=1` or pass `--no-tray` to skip the tray icon. `python scripts/ui_check.py` loads the editor in a real browser against the offline fixture and fails on any console error (needs `playwright` and Chrome, installed with `pip install -r requirements-dev.txt`).

Install the test packages first with `pip install -r requirements-dev.txt`, then run the tests with `python -m pytest -q`.

## The tabs

- **Overview:** the robot's state, battery, and Dock, Locate, Pause and Stop buttons, plus a state bar and activity list for the last 3, 6, 12 or 24 hours. Each button asks first.
- **Map:** the saved or live map. Scroll to zoom, drag to pan, click a room to select it (tick "Select several rooms" for more). Change a room's mode, suction, passes and cleaning order from drop-downs, each behind a confirm dialog. "Start cleaning" runs the selected rooms, but only while the robot is docked and online. Each saved floor can be viewed, and making one active asks first.
- **Map Table:** one row per room with area, minutes, mode, suction, cycles, per-week count and order. Sort by any column, or set a whole column from its header menu.
- **Schedule:** the week, Monday first. Add, edit and delete tasks in a draft, review exactly what would change, then send.
- **History:** every run on the robot's cleaning history sensor, grouped by day, with totals, stop reasons and blocked rooms. The Floor column names the floor: plain when seen from the floor map stamps (runs since DoraDeck started keeping them), italic when guessed from the scheduled rooms; older whole-home runs show none.
- **Settings:** a view-only page of the robot's setup, wear, lifetime totals and status. Wi-Fi shows signal strength only, never the network name or address.

## Reminders

An optional `reminders` list in `config/config.json` shows read-only reminders on the week view, such as a clean of another floor every 14 days. Nothing is written to the robot, and there is no "mark done" button: update `last_done` in the config after each run. Each entry has:

- `id` and `name`: the id, and the label shown on the page. `name` is required.
- `every_days`: whole days between runs, 1 to 365. Required.
- `days`: the weekdays it can go on, from `Mon` to `Sun`. Unknown names are dropped, and an entry with none left is skipped.
- `pick`: `lightest` (the listed day with the fewest planned minutes) or `first` (the first listed day).
- `last_done`: `YYYY-MM-DD`, or `""` when never done (then it is due now).
- `steps`: the text shown as a tooltip, cut to 300 characters.

The file is read on every page refresh, so an edit shows without a restart. A missing, broken or empty list shows no reminders. An example entry is in `config/config.example.json`.

## Safety details

Sending is off until `config/config.json` has `"allow_writes": true`. Sending is gated in code, and the editor refuses it for offline fixture data. A send needs a per-launch CSRF token, a reviewed single-use plan that the server rebuilt itself, a check that the robot's list has not changed since review, and a read-back from the robot afterwards. Room, floor and clear-order changes also need a single-use confirm plan that the server issues from a preview. The saved plan and cached files are replaced whole, so a crash never leaves half a file. The token is never printed and is kept in a gitignored file.
