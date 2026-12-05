# Related projects and tools

Links to GitHub projects and tools that work with Dreame robot vacuums. Listing a project here does not mean it supports the L40 Plus. Check each project's supported-devices page first. Last checked 2026-12-01 and 2026-12-05.

## Repos

- Tasshack/dreame-vacuum (https://github.com/Tasshack/dreame-vacuum): Home Assistant integration with cloud or local connection, auto-generated entities, live and multi-floor maps, zone, spot and room cleaning, per-room settings, cleaning history and map backup. MIT licensed. It lists two L40 Plus model strings on its supported-devices page.
- Hypfer/Valetudo (https://github.com/Hypfer/Valetudo): cloud-free firmware with MQTT, Apache-2.0. See ValetudoStatus.md.
- malard/node-dreame (https://github.com/malard/node-dreame): Node.js client for the Dreame cloud with MQTT events. Possible base for a Node-RED flow. Its per-room schedule format is only partly mapped.
- reminazin/homebridge-dreame-vacuum (https://github.com/reminazin/homebridge-dreame-vacuum): exposes the vacuum to Apple Home and Siri through Homebridge. Alpha under the `@next` tag. No L40 Plus support found.
- rytilahti/python-miio (https://github.com/rytilahti/python-miio): general Python library with a Dreame module. It lists older models, not the L40 Plus.

## Dashboards and cards

- Dreame Vacuum Card (https://dreame-vacuum-card.tasshack.com/): a paid Lovelace map editor. See HomeAssistantIntegration.md for the licence details.
- noambergauz/dreame-vacuum-map-card (https://github.com/noambergauz/dreame-vacuum-map-card): free Dreame map card.
- PiotrMachowski/lovelace-xiaomi-vacuum-map-card (https://github.com/PiotrMachowski/lovelace-xiaomi-vacuum-map-card): free map card for Home Assistant vacuum entities.
- denysdovhan/vacuum-card (https://github.com/denysdovhan/vacuum-card): simple free vacuum card.

## Home Assistant add-ons and tools

- Home Assistant with HACS (the host for the Tasshack integration).
- Dreame Scheduler (HACS): presence-aware per-room scheduler. Its schedules live in Home Assistant, so it needs the Home Assistant host running. It does not replace schedules stored on the robot.
- Vacuum Agent (Home Assistant Marketplace): covers several brands, including Dreame.
- Matter Hub add-on: robot vacuums bridged over Matter are not reliably handled by Apple Home or Alexa, so it has limited value here.
