# DoraDeck

## THIS REPO MAY BE PUBLIC ONE DAY

- Everything committed here must be safe for a stranger to read.
- Never add other people's personal names, workspace paths, the owner's house layout or room names, purchase or receipt details, tokens, IP addresses, or screenshots of the owner's maps.
- Test fixtures stay synthetic or scrubbed.
- Docs go in `docs/` as PascalCase.md files. The index is `docs/README.md`.
- Read-only until the owner explicitly approves writes after a small supervised test.

## What it is

A Python CLI that reads and decodes a Dreame L40 Plus robot vacuum's on-robot schedules through Home Assistant. Dora is the nickname for the robot in the Dreamehome app. Web app: see README.

## Key paths

- `src/dreame_sched.py`: the CLI (parse, read, check).
- `tests/test_dreame_sched.py`: offline tests with synthetic fixtures.
- `config/config.example.json`: tracked template. `config/config.json` is the real, gitignored settings file.
- `docs/`: public notes on the schedule format, the integration and the robot.
- `pytest.ini`: sets `pythonpath = src`.

## Commands

- Tests: `python -m pytest -q`
- CLI: `python src/dreame_sched.py parse|read|check`

## Safety rules

- Never write to the robot until the owner says the write rule is relaxed.
- Never print or commit a token. Keep `config/config.json` out of git.
- Keep this repo private until the owner publishes it.
- No personal names or workspace paths in tracked files.
- Mark every fact in `docs/` as observed, verified, unverified or not found.

## Open unknowns

The meaning of byte 2 (0x11) in room options, and how several rooms are packed into one options list. See `docs/ScheduleFormat.md`.
