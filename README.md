# DreameVacuum

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/G2G31WKOCN)

Read your Dreame L40 Plus robot vacuum's on-robot schedules from the command line, through Home Assistant.

It decodes the raw schedule string the robot stores, prints every task as a readable table, and checks the tasks against a plan of run times. A local web app for viewing and editing schedules is planned.

## Status

Read-only MVP. It can parse a raw schedule string, read the vacuum entity from Home Assistant, and check the schedule against a plan. It never writes to the robot.

## Setup

1. Copy `config/config.example.json` to `config/config.json`.
2. In Home Assistant, open your profile, go to Security, and create a long-lived access token.
3. Paste the token into `ha_token` in `config/config.json`, and set `ha_url` and `entity_id` for your install.

`config/config.json` is gitignored, so the token stays on your machine. Environment variables `DORA_HA_URL`, `DORA_HA_TOKEN` and `DORA_HA_ENTITY` override the file.

## Usage

```
python src/dreame_sched.py parse "<raw schedule string>"
python src/dreame_sched.py read
python src/dreame_sched.py check "<raw schedule string>"
```

- `parse` decodes the raw string into a table of tasks.
- `read` fetches the vacuum entity from Home Assistant and prints any schedule attributes.
- `check` compares the decoded tasks with the planned run time.

Run the tests with `python -m pytest -q`.

## Safety

The tool never writes to the robot yet. Writes will only be added after a supervised small test on the real robot. The token is never printed.

## License

MIT. See [LICENSE](LICENSE).
