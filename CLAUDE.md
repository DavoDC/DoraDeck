# DoraDeck

## THIS REPO MAY BE PUBLIC ONE DAY

- Everything committed here must be safe for a stranger to read.
- Never add other people's personal names, workspace paths, the owner's house layout or room names, purchase or receipt details, tokens, IP addresses, or screenshots of the owner's maps.
- Test fixtures stay synthetic or scrubbed.
- Docs go in `docs/` as PascalCase.md files. The index is `docs/README.md`.
- Read-only until the owner explicitly approves writes after a small supervised test.

## What it is

A Python CLI plus ONE local web page (port 8478) for a Dreame L40 Plus robot vacuum's on-robot schedules, through Home Assistant. One webapp, one port: never add a second server or viewer.

## Key paths

- `src/dreame_sched.py`: the CLI (parse, read, check, build dry run).
- `src/doradeck_web.py`: data layer (reads HA, builds the payload; no server). `src/doradeck_edit.py`: the one web server, launcher verbs and tray host.
- `src/edit_core.py`: draft, review and rebuild of schedule strings. `src/dreame_write.py`: gated writer (the owner approves each send in the editor).
- `src/planner.py`: room areas from the map image and the balanced weekly plan (config `config/planner.json`, docs `docs/AreaPlanner.md`). `plan_week` is an exact branch and bound (longest day first, then evenness) that stops at `NODE_BUDGET` and then flags `exact: false`; reviewed 2026-12-06 and accepted, so do not hand-tune the plan. The real error is the minutes per room (map areas), not the arrangement; splitting rooms is rejected because the robot holds 10 tasks and the plan uses 8.
- UI gotcha: `h()` takes children as extra args or arrays (arrays fixed 3aae584); a bare list used to throw an `appendChild` error.
- `src/launcher.py`, `src/tray.py`, `src/app_icon.py`: windowless launch, tray icon, shared icon.
- `src/atomic_io.py`: whole-file writes (fsync, unique temp, replace retry) for the planner file and cached files; use it for any new file write.
- `scripts/DoraDeck.bat` (launcher), `scripts/ui_check.py` (browser check against the offline fixture).
- `tests/`: offline tests with synthetic fixtures.
- `config/config.example.json`: tracked template. `config/config.json` is the real, gitignored settings file.
- `docs/`: public notes on the schedule format, the integration and the robot.
- `pytest.ini`: sets `pythonpath = src`.

## Commands

- Tests: `python -m pytest -q`. Coverage: `pip install coverage`, then `python -m coverage run --source=src -m pytest -q` and `python -m coverage report`; floor 80% total and 70% per file except `tray.py` (as of 2026-12-07: 81% total, tray 40%, doradeck_edit 79%).
- Phone: `python scripts/phone_check.py` (layout) and `python scripts/gesture_check.py` (map pinch, double tap, pan).
- Editor: `python src/doradeck_edit.py --launch|--stop|--check|--autostart on|off` (logon start, for the phone view); browser check: `python scripts/ui_check.py`
- CLI: `python src/dreame_sched.py parse|read|check|probe` (`probe [--json] [--all] [--raw] [--brief] [--audit] [--live] [--width N] [--fixture FILE] [--history-fixture FILE]` is read-only, src/probe.py; `--audit` exits 1 with only the gaps, else "audit ok")

## Working rules (owner, 2026-12-13)

- A missing action or setting is built INTO the app (pure function in `edit_core.py`, gated endpoint in `doradeck_edit.py`, UI control in `editor_ui.html`, tests), never a TEMP script. Example: "Order by Per week" in the Order column's header menu (the three-dot button on each Map table column replaced the old Set all rooms dropdown, owner liked it 2026-12-13).
- Nothing on the page may show stale values after a write (owner, 2026-12-13): apply the server's reply to the page at once; Home Assistant lags the robot, so a re-read sooner than 9 s draws old values back. See `docs/DESIGN.md` "Freshness rule".
- Before calling a number on the page a defect, grep the source for what it counts. "Robot holds N of 10 tasks" is N tasks held against the robot's capacity of 10, not a sync gap (the Weekly plan dialog says "The robot already holds this plan").

## Safety rules

- Never write to the robot until the owner says the write rule is relaxed. Relaxed so far (owner, 2026-12-13): room edits, floor switch, Start cleaning on the Map tab, and Dock, Locate, Pause and Stop on the Overview tab, each behind the preview plan_id; Claude never triggers one itself.
- Every robot-bound change needs a single-use `plan_id` from a preview call in the same page; the server refuses the real call without it.
- The schedule send refuses before any delete if the robot's list changed since review.
- Fixture mode uses an offline transport and never reads or sends to the robot.
- Never print or commit a token. Keep `config/config.json` out of git.
- Keep this repo private until the owner publishes it.
- No personal names or workspace paths in tracked files.
- Mark every fact in `docs/` as observed, verified, unverified or not found.

## Open unknowns

The meaning of byte 2 (0x11) in room options. See `docs/ScheduleFormat.md` and `docs/HomeAssistantIntegration.md`.

## Robot facts (verified live 2026-12-06)

- The robot holds at most 10 tasks. Omitting a task from the written list does NOT delete it, and a write over the cap silently drops the new tasks.
- Delete is action siid 8 aiid 1, piid 3, and the task id MUST be a string: an int answers code 0 and deletes nothing. DoraDeck deletes first, then writes.
- Task ids come from a robot counter and are never reused, so they only climb.
- The HA `schedule` attribute lags the robot. Ground truth is the container script `read` mode (see `docs/HomeAssistantIntegration.md`). Every login costs seconds (about 3.7 s measured 2026-12-06), so a send uses the `sync` mode: deletes, the whole-list write and the read-back in ONE container call. Each send logs `took=Ns` in `send-log.log`.
- Every send writes one detailed line to `data/logs/send-log.log` (before, sent, read-back, missing, unexpected).
- Every room change (mode, suction, cycles, per week, order), ok or failed, writes one line to `data/logs/room-log.log`: room name and id, field, value, the exact service body, HTTP status, HA reply text and seconds. A guard test counts the `_room_log` calls, so a new change path must log. Failures also go to `send-errors.log`.
- HA error 500 on a room write means the Tasshack integration holds no saved settings for that room (the same missing `cleanset` that shows mode Unknown); re-apply the floor in the Dreame app.
- After every change to src, run `python src/doradeck_edit.py --launch` (hot reload) before the final reply and say so; a stale server showed old behaviour (owner, 2026-12-06).

## Webapp standard

- No native browser dialogs, controls or scrollbars: confirms go through `askConfirm` in `src/editor_ui.html` (in-page modal, Cancel focused, Escape cancels), selects and scrollbars are themed. A test pins no `alert`, `confirm` or `prompt` in the page.
- The robot's map PNG is soft at source; `ec.sharpen_map` snaps it to its main colours before `/api/map.png` serves it.
