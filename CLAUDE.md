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
- `src/edit_core.py`: draft, review and rebuild of schedule strings. `src/dreame_write.py`: gated writer, disabled.
- `src/planner.py`: room areas from the map image and the balanced weekly plan (config `config/planner.json`, docs `docs/AreaPlanner.md`).
- `src/launcher.py`, `src/tray.py`, `src/app_icon.py`: windowless launch, tray icon, shared icon.
- `scripts/DoraDeck.bat` (launcher), `scripts/ui_check.py` (browser check against the offline fixture).
- `tests/`: offline tests with synthetic fixtures.
- `config/config.example.json`: tracked template. `config/config.json` is the real, gitignored settings file.
- `docs/`: public notes on the schedule format, the integration and the robot.
- `pytest.ini`: sets `pythonpath = src`.

## Commands

- Tests: `python -m pytest -q`
- Editor: `python src/doradeck_edit.py --launch|--stop|--check`; browser check: `python scripts/ui_check.py`
- CLI: `python src/dreame_sched.py parse|read|check`

## Safety rules

- Never write to the robot until the owner says the write rule is relaxed.
- Never print or commit a token. Keep `config/config.json` out of git.
- Keep this repo private until the owner publishes it.
- No personal names or workspace paths in tracked files.
- Mark every fact in `docs/` as observed, verified, unverified or not found.

## Open unknowns

The meaning of byte 2 (0x11) in room options, the robot's delete action (unverified), and the write route into Home Assistant (no schedule write service exists). See `docs/ScheduleFormat.md` and `docs/HomeAssistantIntegration.md`.
- After every change to src, run `python src/doradeck_edit.py --launch` (hot reload) before the final reply and say so; a stale server showed old behaviour (David 2026-12-06).
