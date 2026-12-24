# Setup

A full first-time setup, from nothing to a working DoraDeck. Allow about 30 minutes if Home Assistant is new to you, 5 if it is already running with the Tasshack integration.

DoraDeck does not talk to the robot or its cloud itself. It talks to your Home Assistant, and Home Assistant talks to the robot through the community [Tasshack Dreame Vacuum integration](https://github.com/Tasshack/dreame-vacuum). So the order is: Home Assistant, then the integration, then DoraDeck.

DoraDeck is tested on one setup: a Dreame L40 Plus on current Home Assistant with the Tasshack integration. Other robots or versions may differ, so treat the first run as supervised and report anything odd.

## What you need

- A Dreame L40 Plus robot vacuum, set up in the Dreame app and on your Wi-Fi (the robot supports 2.4 GHz only, see [NetworkIsolation.md](NetworkIsolation.md) if that is a problem).
- A computer running Windows 10 or 11 that stays on while you use DoraDeck, with [Python 3.11 or newer](https://www.python.org/downloads/). It is developed on the latest Python 3.
- A Home Assistant install you can reach from that computer (Home Assistant OS, Container, or Core all work).
- A few Python packages from `pip install -r requirements.txt`: `numpy` and `pillow` for the map and the weekly planner, and `pystray` for the tray icon (`pytest` is only for the tests).
- Only if you want to run the tests or the browser check scripts: `pip install -r requirements-dev.txt`, which adds `playwright` (the check scripts drive a real browser through it). The check scripts also need Google Chrome installed. DoraDeck itself needs neither.

## 1. Install Home Assistant

Skip this if you already run it. Follow the official guide at [home-assistant.io/installation](https://www.home-assistant.io/installation/) and finish the first-run wizard. Note the address you reach it on, for example `http://homeassistant.local:8123`.

## 2. Install HACS

HACS is the community store that installs the Tasshack integration. Skip this if you have it. Follow [hacs.xyz/docs/use/download/download](https://www.hacs.xyz/docs/use/download/download/), restart Home Assistant, and sign in to GitHub when HACS asks.

## 3. Install the Tasshack Dreame integration

1. In Home Assistant open HACS, search for **Dreame Vacuum**, and download it.
2. Restart Home Assistant.
3. Go to **Settings, Devices and services, Add integration**, search for **Dreame Vacuum**, and sign in. Pick the connection type and the server region that match your Dreame account. A wrong region only fails the login, so try the nearby ones in turn.
4. Confirm a vacuum entity appears, for example `vacuum.dora_l40`. Open it and check that it shows the battery and state. Its name is the `entity_id` you will give DoraDeck.
5. Make sure the robot's map and room names imported. Open the Dreame integration's map camera entity if it is disabled by default and enable it.

The integration's own page is the authority for these steps: [github.com/Tasshack/dreame-vacuum](https://github.com/Tasshack/dreame-vacuum). More notes on regions, cards and security are in [HomeAssistantIntegration.md](HomeAssistantIntegration.md). The integration logs in with your vendor account and polls the vendor cloud, so read Dreame's current terms before linking an account to any third-party tool.

## 4. Create a Home Assistant access token

1. In Home Assistant click your profile (bottom left), then the **Security** tab.
2. Under **Long-lived access tokens** choose **Create token**, name it `DoraDeck`, and copy it now. Home Assistant shows it once.

## 5. Install and configure DoraDeck

1. Download or clone this repo, then in its folder run `pip install -r requirements.txt`.
2. Copy `config/config.example.json` to `config/config.json`.
3. In `config/config.json` set `ha_url` (your Home Assistant address), `ha_token` (the token from step 4) and `entity_id` (the vacuum entity from step 3).

`config/config.json` is gitignored, so the token stays on your machine. The environment variables `DORA_HA_URL`, `DORA_HA_TOKEN` and `DORA_HA_ENTITY` override the file if you prefer them.

Optional files, all gitignored and all with an example beside them: `config/plan.json` (your base rooms and extra rooms per day) and `config/planner.json` (reference values for the weekly plan balancer, see [AreaPlanner.md](AreaPlanner.md)). Without them the synthetic examples are used.

## 6. Check it works, read only

```
python src/doradeck_edit.py --preflight
python src/dreame_sched.py probe
```

`--preflight` checks the config and the port. `probe` prints the robot, its schedule tasks, next run times and recent cleans. Both only read: a probe sends GET requests to Home Assistant and nothing else.

To look around without a robot or Home Assistant at all, run the offline demo on built-in made-up data:

```
python src/doradeck_edit.py --fixture tests/fixtures/ha_state_sample.json
```

## 7. Start the editor

Double-click `scripts/DoraDeck.bat`, or run `python src/doradeck_edit.py --launch`. It starts without a console window, opens the page at `http://localhost:8478`, and puts a tray icon in your notification area. Stop it from the tray menu, or with `python src/doradeck_edit.py --stop`.

## 8. Turning sending on (optional, supervised)

Saving in the editor changes the schedule on your real robot. Fixture (demo) mode never sends. Sending is off until you set `"allow_writes": true` in `config/config.json`; without it the editor shows and reviews changes but sends nothing. Every other action (rooms, floor, start, dock) asks for a preview and a confirm first. See [Usage.md](Usage.md) and the safety section in the [README](../README.md).

Do the first write as a supervised test: watch the robot, then read the schedule back and check it before relying on it.

## Troubleshooting

- **Nothing loads at `localhost:8478`:** run `python src/doradeck_edit.py --check`. It prints the URL and process id, or exits 1 if it is not running.
- **Home Assistant error 401 or 403:** the token is wrong or was deleted. Create a new one.
- **A room write fails with error 500:** the integration holds no saved settings for that room yet. Set the room once in the Dreame app or through the integration, then retry.
- **No map or no rooms:** enable the map camera entity in the integration, and let the robot finish one mapping run.
