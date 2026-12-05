# DreameVacuum

## What it is
A small Python CLI that reads and (later) edits a Dreame L40 Plus robot vacuum's schedules through Home Assistant. Read-only MVP today; a local web app is planned.

## Key paths
- `src/dreame_sched.py`: the CLI (parse, read, check).
- `tests/test_dreame_sched.py`: offline tests with synthetic fixtures.
- `config/config.example.json`: tracked template. `config/config.json` is the real, gitignored settings file.
- `pytest.ini`: sets `pythonpath = src`.

## Run and test
- Tests: `python -m pytest -q`
- CLI: `python src/dreame_sched.py parse|read|check`

## Safety rules
- Never write to the robot until the owner says the write rule is relaxed.
- Never print or commit the token. Keep `config/config.json` out of git.
- Keep this repo private until the owner publishes it.
- No personal names or workspace paths in tracked files.

## Open unknowns
The weekday order of `repeats` and the room encoding in `options` are not yet decoded. Decode them from a real schedule string before relying on either field.
