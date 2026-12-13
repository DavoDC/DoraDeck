# Home Assistant and the Tasshack Dreame integration

This note covers running a Dreame robot vacuum through Home Assistant with the community integration at https://github.com/Tasshack/dreame-vacuum. It records what was checked, what is unverified, and the security notes from reading the source.

## What works

- The integration installs through HACS or the Home Assistant Marketplace. The Marketplace listing says the install is at the user's own risk and is not reviewed by the Home Assistant project.
- Cloud login uses the Dreamehome account. The integration also offers Xiaomi Home, MOVAhome and fully local connection.
- A robot reported as model `dreame.vacuum.r5345b` appeared as one device with many entities (several hundred in one check). The integration is the source for these counts, which can change between versions.
- The robot's saved map was imported with its room names, so rooms can be selected by name.
- With no mop pad fitted, the robot's mop pad sensor reads "Not installed" and rooms show the Sweeping mode.
- Some entities are disabled by default, including the start-mapping button and the map camera entities.

## Cloud region

The integration asks for a server region. The list checked on 2026-12-02 had no Australia entry. Login depends on the region matching the account. A wrong region fails the login and changes nothing else, so try the nearby options in turn and note the one that works.

## Map card and licence

- The Dreame Vacuum Card is a paid card. Its page says it is in limited preview until a per-device licence key is activated. The price is shown only at checkout.
- The key field sits on the integration's Options page. Leaving it empty does not stop the integration from working.
- The card's interface includes "Scheduled Cleanup" and "Scheduled room cleaning" strings. Whether the card's schedule editor works for the L40 Plus was not verified.
- Correction: an earlier note called this card MIT licensed. That was wrong. The integration itself is MIT licensed.

## Free dashboard alternatives

These exist on GitHub or in the HACS default list. None was verified to edit on-robot schedules.

- https://github.com/PiotrMachowski/lovelace-xiaomi-vacuum-map-card (map, room select, presets, works with Home Assistant vacuum entities)
- https://github.com/denysdovhan/vacuum-card (simple vacuum card)
- https://github.com/noambergauz/dreame-vacuum-map-card (Dreame map)

## Source security notes

- A source scan of the three free cards above found no network calls and no `eval` in their code, as of 2026-12-05. This is a scan, not an audit.
- The Dreame Vacuum Card is served by the integration as `frontend.js`. Its code is closed, so it cannot be scanned the same way.
- The integration logs in with the vendor account. Passwords and tokens belong in a password manager or a gitignored settings file, never in a repo.
- Dreame cloud use is a grey area of the vendor's terms. Read the current terms before linking an account to any third-party tool.
- A GitHub issue (https://github.com/Tasshack/dreame-vacuum/issues/1522) reported login failures after an update on a different model. Expect login breakage after updates and check the logs after each upgrade.
- No source was found showing that the vendor bans third-party integrations. This is a not-found result, not a guarantee.

## Cloud or local

Local mode is the only route that talks to the robot on the LAN without the vendor cloud. Its requirements are a 32-character token pulled from the cloud and a device that can be added to Xiaomi Home. The integration's documentation calls local mode strictly not recommended and it has no map support. Cloud is the practical route for this model.

## Running Home Assistant in Docker on Windows

- Docker Desktop does not support host networking for this setup. Use bridge mode and publish the port, for example `ports: ["8123:8123"]`.
- Bind the published port to loopback (127.0.0.1) if the host is not meant to serve other machines.
- Home Assistant versions from 2026.11 include HACS as a built-in feature. Check the version before installing HACS by hand.
- Remote access: use Tailscale Serve on a tailnet-only port. Never use Tailscale Funnel, because it publishes the service to the public internet. Do not set up router port forwarding.
- Keep Home Assistant's own login enabled.
- Discovery features may need host networking, so local LAN discovery can fail in bridge mode. A cloud integration does not need LAN discovery.

## Map services (read from the integration's services.yaml, 2026-12-06)

- Map-level services exist: select map, rename map, delete map, backup map, restore map (also from file), save, discard or replace a temporary map, and request map.
- Segment-level: rename segment and set cleaning sequence. Per-room custom cleaning settings exist too.
- NOT found in the service list: split (divide) a room, merge rooms, hide a room, or draw No-Go zones and virtual walls. Those edits stay in the vendor app.
- So a DoraDeck map feature can switch maps and rename rooms, but not partition them.

## Saved floor maps (read only, not yet checked on a real robot)

- The integration may expose each saved, non-active map as an extra camera entity named "Saved Map <name>". The live map camera is the active floor. Like the live map camera, these may be disabled by default, so enable them in Home Assistant first.
- DoraDeck lists the floors with one read of `/api/states`. The Map tab shows a floor switcher only when more than one floor exists, and `/api/map?map=<key>` and `/api/map.png?map=<key>` draw a saved floor. Any key that the listing did not return gets a 404, so DoraDeck never asks Home Assistant for an entity it did not list.
- A saved floor is read only. DoraDeck makes GET requests for its attributes and picture, makes no robot or service call for it, and shows its rooms as labels with no room selection, setup panel or room table. Switch floors in the Dreame app.
- Unverified assumptions, to check on a real install: the entity id contains `saved_map`; the floor name is the friendly name with the `Saved Map ` prefix removed (or a `map_name` attribute); the active floor is the vacuum's `selected_map` attribute; the saved camera's attributes carry rooms like the live map camera.
- Verified 2026-12-13: saved cameras are `camera.<device>_map_<n>` and each carries a `selected` attribute, true for the floor the robot has live. When the vacuum has no `selected_map` (integration reload, robot offline), the floor list names the live tab from the saved camera flagged `selected`, else from the single saved camera whose rooms equal the live camera's. The saved copy is then dropped, so a reload never shows a third "Current map" tab.
- Map picture icons: the integration draws the robot and charger icons into the camera PNG. Hide them in Settings, Devices & Services, Dreame Vacuum, Configure, Hidden map objects (add `robot` and `charger`). DoraDeck draws its own robot dot and its own sleeping "z" animation on top, which are intentional and stay.

## Room cleaning mode

- Each room object in the map camera attributes can carry an integer `cleaning_mode`: 0 Sweeping (Vac), 1 Mopping, 2 Sweeping and mopping, 3 Mopping after sweeping. Saved (non active) floor cameras carry it. The camera for the floor you applied often has no `cleaning_mode` key, so DoraDeck shows the mode as unknown there.
- Why it is missing (read from the integration source): the per-room values come only from a `cleanset` field inside the robot's map frame. The integration keeps it when a frame carries it (a freshly created or edited map does) and blanks suction, passes and mode when it never saw one. The Dreame app reads the same settings straight from the cloud, so it can show a mode the integration has not received. The schedule room options carry no mode (the flag byte is always 0x1), so they are no fallback. Applying the floor's map again, or any map edit, makes the robot send a new frame; until then Unknown is the honest answer.
- The service `dreame_vacuum.vacuum_set_custom_cleaning` takes lists `segment_id`, `suction_level` and `repeats` (all required) and an optional `cleaning_mode` list, for example `[0]`.
- One-way rule: DoraDeck only moves a room to Vac (0). `set_room_cleaning` in `src/dreame_write.py` refuses every other value before any send, and the room-edit endpoint accepts only 0. A mode is never sent with a guessed suction or pass count; the room's own saved values go with it.
- The robot is the only store for the mode. DoraDeck keeps no local copy.

## Open items

- Start, pause and dock from the Home Assistant dashboard were not recorded as verified in this note.
- Second-account sharing (a separate vendor account that only holds shared access to the robot) was not found in the integration's docs.
- The region list and the L40 Plus model string should be re-checked after any integration update.

## Switching floors from DoraDeck

- Service `dreame_vacuum.vacuum_select_map` takes one field, `map_id` (positive integer). It switches the active floor and starts nothing; the integration refuses it while the robot is cleaning or mapping.
- The map id is the saved floor camera's own `map_id` attribute, NOT its `_map_<n>` suffix: read on 2026-12-06, the first saved floor is id 1 and the second is id 13 while its camera is `_map_2`.
- DoraDeck's `POST /api/map-switch {key}` accepts only a floor that `/api/maps` listed, only while the robot is docked and online, takes the write lock, sends that one call and logs one line to `room-log.log` (field=floor, body, HTTP status, reply). The Map tab shows "Switch Dora to <floor>" on a saved floor, behind a confirm dialog.
- Unverified until the owner uses it once on the real robot: the success path. Claude does not test it on Dora.
- Service `dreame_vacuum.vacuum_clean_segment` (fields read live 2026-12-13, read-only): `segments` required (room ids), optional `repeats`, `suction_level`, `water_volume`. DoraDeck's `POST /api/start-clean {rooms}` sends only `entity_id` and `segments`, only while docked and online, behind the preview plan_id. Unverified: that leaving repeats and suction out makes the robot use each room's stored settings; the first live start is supervised by the owner.
