# DoraDeck

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/G2G31WKOCN)

DoraDeck reads your Dreame L40 Plus robot vacuum's on-robot cleaning schedules from the command line, through Home Assistant. Dora is the author's nickname for the robot.

It decodes the raw schedule string the robot stores, prints every task as a readable table, and checks the tasks against a plan of run times. A local web app for viewing schedules is being added.

## Status

- Read-only command line tool. It can parse a raw schedule string, read the vacuum entity from Home Assistant, and check the schedule against a plan.
- A local web app is being added. It will show the schedule without changing the robot.
- It never writes to the robot. Writes are not planned until a supervised test on a real robot passes.

## Setup

You need Python, a Dreame L40 Plus connected to Home Assistant through the Tasshack Dreame Vacuum integration, and a Home Assistant long-lived access token.

1. Copy `config/config.example.json` to `config/config.json`.
2. In Home Assistant, open your profile, go to Security, and create a long-lived access token.
3. Paste the token into `ha_token` in `config/config.json`, and set `ha_url` and `entity_id` for your install.

`config/config.json` is gitignored, so the token stays on your machine. The environment variables `DORA_HA_URL`, `DORA_HA_TOKEN` and `DORA_HA_ENTITY` override the file.

## Usage

```
python src/dreame_sched.py parse "<raw schedule string>"
python src/dreame_sched.py read
python src/dreame_sched.py check "<raw schedule string>"
```

- `parse` decodes the raw string into a table of tasks.
- `read` fetches the vacuum entity from Home Assistant and prints any schedule attributes.
- `check` compares the decoded tasks with a planned run time.

Run the tests with `python -m pytest -q`.

## Documentation

Start with [docs/README.md](docs/README.md). It covers the schedule string format, the Home Assistant integration, verified robot facts, network setup for a 2.4 GHz-only robot, Valetudo status, and related projects.

## Safety

The tool never writes to the robot. Writes will only be added after a supervised small test on a real robot. The token is never printed and is kept in a gitignored file.

## License

MIT. See [LICENSE](LICENSE).
