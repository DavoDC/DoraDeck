# DoraDeck

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/G2G31WKOCN)

Your Dreame robot vacuum on one clear page. DoraDeck is a free, local dashboard for the Dreame L40 Plus (nicknamed Dora) running through Home Assistant: status, map, per-room settings, cleaning history and the weekly schedule together, on a bigger and calmer screen than the phone app. When you change the schedule, it shows exactly what will change before anything is sent.

Status: Active development

Warning: once sending is switched on, saving in the editor changes the schedule on the real robot. Make the first write a small supervised test, and read the schedule back afterwards.

![DoraDeck week view showing the robot's schedule](assets/schedule.png)

## Why you will want it

- **One page for the whole robot.** Status, battery, map, per-room settings, cleaning history and schedule in one local page and a tray icon, instead of hopping between app screens and Home Assistant cards.
- **See the real schedule.** The robot keeps its schedule as one cryptic string. DoraDeck decodes it into a week with room names, times and next run.
- **Edit with a safety net.** Add, change or delete tasks in a draft, review the exact difference, then send. If the robot's list changed after you reviewed, nothing is sent.
- **Plan the week for you.** It measures each room on the robot's map and balances the week by minutes.
- **Nothing happens by surprise.** Every robot action asks for a preview and a confirm first, and a saved schedule change goes to the real robot.
- **Free, light and local.** It runs on your own computer and talks only to your own Home Assistant.

## A closer look

![Per-room settings table](assets/map-table.png)

![Cleaning history grouped by day](assets/history.png)

All screenshots here are the built-in demo with made-up rooms, not a real home.

## How it works

DoraDeck does not talk to the robot or the Dreame cloud itself. It talks to your Home Assistant, and Home Assistant talks to the robot through the community [Tasshack Dreame Vacuum integration](https://github.com/Tasshack/dreame-vacuum). Double-click `scripts/DoraDeck.bat` and the page opens at `http://localhost:8478`, reachable from your own computer only. There is also a read-only command line for quick looks, and an offline demo mode that never touches a robot.

## What makes this difficult

**The schedule is one opaque value.** The robot stores every task in a single string, and a write replaces the whole list. DoraDeck decodes the string field by field, and always rebuilds the full list from the robot's current state before sending, so one edit can never silently drop another task.

**A write could go wrong on real hardware.** Sending is gated in code: a per-launch token, a single-use reviewed plan the server rebuilds itself, a check that the robot's list has not changed since you reviewed it, and a read-back afterwards. Room, floor and start actions need their own single-use confirm.

**The map is not a picture, it is data.** Rooms, areas and the live robot position come from the map the integration exposes. DoraDeck crops and fits it, labels rooms, measures their areas, and uses those to balance the weekly plan by minutes.

**Offline testing has to be real.** Every screen runs against saved fixtures with made-up rooms, and a real browser check fails on any console error, so the UI is exercised without a robot.

## Get started

You need Python, Home Assistant, and the Tasshack Dreame Vacuum integration installed first. The full walkthrough from nothing to a working page is in [docs/Setup.md](docs/Setup.md). Commands, tabs and reminders are in [docs/Usage.md](docs/Usage.md).

To look around without a robot, run the offline demo: `python src/doradeck_edit.py --fixture tests/fixtures/ha_state_sample.json`. The editor opens in your browser on port 8478.

## Safety

Saving in the editor changes the schedule on the real robot. Fixture (demo) mode never sends. Sending is off until you set `"allow_writes": true` in `config/config.json`; without it the editor shows and reviews changes but sends nothing. Every other robot action (rooms, floor, start, dock) asks for a preview and a confirm first. Read-only use (`parse`, `read`, `check`, `probe`) never writes. Make the first write a small supervised test, and read the result back before relying on it. The full list of safeguards is in [docs/Usage.md](docs/Usage.md).

For phone access use only HTTPS `tailscale serve`, never a raw TCP forwarder (a port proxy, `ssh -g -L`, `tailscale serve --tcp`) or Funnel. The server treats a Host of localhost as local, so a forwarded client skips the allowlist and could control the robot.

There is no login for local access, so any user or program on the same PC can use the editor.

## Documentation

Start with [docs/README.md](docs/README.md). It covers the schedule string format, the Home Assistant integration, verified robot facts, network setup for a 2.4 GHz-only robot, Valetudo status, and related projects.

## Credits

DoraDeck needs the [Tasshack Dreame Vacuum integration](https://github.com/Tasshack/dreame-vacuum) (MIT licensed) and learned the schedule format from reading it. Thank you to its author. DoraDeck is an independent project and is not affiliated with or endorsed by Tasshack or Dreame.

## Status

Active development. The command line, the editor, the map, the history and the settings pages work today. Real-robot writes are still a supervised test.

## License

PolyForm Noncommercial 1.0.0. Free to use, study and change for personal and other noncommercial purposes; selling it or using it in a business needs separate permission. See [LICENSE](LICENSE).

Use at your own risk. It is tested and the writes are gated, but you are responsible for your robot.
