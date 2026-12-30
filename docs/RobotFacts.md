# Dreame L40 Plus: verified facts

These facts come from the manufacturer's user manual for the L40 Plus (robot model RLL42SD, base station model RCLD1). The manual text itself is copyrighted, so this note restates the facts in our own words and does not copy it. Get the manual from the manufacturer's site.

## Wi-Fi

- The robot supports 2.4 GHz Wi-Fi only. The manual says it does not support a 5 GHz connection.
- The radio runs in the 2400 to 2483.5 MHz band with output under 20 dBm.
- Pairing uses the Dreamehome app. The app reads a QR code on the robot, then asks for the Wi-Fi details.
- The Wi-Fi indicator blinks slowly while waiting to be connected, blinks quickly while connecting, and stays solid when connected.
- To disconnect the robot from Wi-Fi, hold the Reset button for 3 seconds. Pairing can then be repeated in the app.
- The cloud account is needed for app pairing and remote control.

## Wired connections

- Neither the robot nor the base station has an Ethernet port or a USB data port. The specifications list only Wi-Fi networking.
- The base station is rated 220 to 240 V input, 20 V 1 A output, and 700 W while emptying.
- The base station should be placed in an open spot with a good Wi-Fi signal. Keep 1.5 m clear in front and 0.5 m clear on each side.

## Buttons without the app

- Spot Cleaning button: press to start a spot clean.
- Power / Clean button: hold 3 seconds to turn on or off; press to start cleaning once on.
- Dock button: press to send the robot back to the base; hold 3 seconds to toggle Child Lock.
- Pressing any button pauses a running clean or a return to the base.
- The buttons work with no Wi-Fi. Cleaning with no Wi-Fi was tested by a user in 2026-12, but the manual itself does not describe this case.

## Other manual facts

- Paused for more than 10 minutes, the robot enters sleep mode.
- Do Not Disturb mode blocks resuming a clean and blocks auto-empty. It is off by default. Scheduled cleans still run during the Do Not Disturb window.
- The compatible optional brush is the TriCut brush, model RMB10.
- Only the base station's own supply unit (RCLD1) may be used with auto-empty. Third-party supply units are not allowed.

## Warranty terms (summary)

- Warranty period: the period the manufacturer states for the product, counted from the start date the manufacturer applies, unless local law says otherwise.
- Not covered: problems from use that does not follow the manual, tampering or modification by anyone not authorised by the manufacturer, accidental damage, normal wear, and claims the manufacturer cannot verify.
- Check the manufacturer's current warranty terms for your region before relying on them, since they can change.
- Opening the robot, rooting its firmware or fitting non-approved hardware can void the warranty.

## Multi-floor houses (app FAQ, not the printed manual)

- The robot keeps one saved map per floor. To clean another floor, move the robot there and select that floor's map in the app.
- A floor cleaned for the first time needs its map created first: Map Management > Create > Save on the plugin homepage.
- The self-cleaning function only works if the base station (or self-wash base) is on the same floor as the robot. Otherwise turn self-cleaning off for that floor.
- The app has a Multi-floor Maps switch (Map Editing > Multi-Floor Map Management). Off means only the map in use is saved. On allows 2 to 4 saved maps, each with its own edit tools and a Create Map button.
- Save conditions in the app: the first map saves only if the robot starts from the base and returns to it; further maps save only if the robot returns automatically to its original position after the clean. A jumbled map or odd route means delete that map and map again.
- Edit tools (Room Partition, No-Go Zone, Furniture, Cleaning Order) show only on the map marked Current Map. A map that is not current offers Rename, Delete and Apply. Applying a map while the robot is docked and idle starts nothing, and editing a map while the robot is stationary is harmless (owner-observed). Apply the map for the floor the robot is on before any clean.
- Maps can be backed up and restored from the same screen; back up before adding a floor.
- Per the printed manual, moving the robot unexpectedly can make it re-position, and it recreates a map if re-positioning fails.

## Not in the manual

- Behaviour when offline in every case (only the button cases above are covered).
- Sharing the robot with a second account.
- Region options for the app.

## Offline schedules (observed 2026-12-07)

- Two observed tests (2026-12-07, 2026-12-08): a one-off task and a daily recurring task, both saved while online, ran on time after Wi-Fi was turned off (app showed Offline), and each run appeared in Cleaning History once the robot reconnected. Both were offline only about 10 minutes before the run. The robot appears to keep schedules locally and run them from its own clock.
- Not established: long term clock drift while offline, whether an online sync is needed after a time zone or daylight saving change, and why one earlier daily task did not run while the robot had been offline since midnight. Treat as open until a repeated test settles it.

## Cleaning history sensor (observed 2026-12-13, 29 real runs)

`sensor.<robot>_cleaning_history` holds one attribute per run: `timestamp`, `cleaning_time`, `cleaned_area`, `status`, `completed`, `cleanup_method`, `water_tank`, `pet`, `interrupt_reason`, `blocked_rooms`, `multiple_cleaning_time`. What the values mean:
- `completed` (true or false) is the outcome. `status` is the task type: "Cleaning" (whole home) and "Room cleaning" (chosen rooms), never "completed".
- `interrupt_reason` is set only on unfinished runs ("Abnormal docking", "Robot fallen").
- `multiple_cleaning_time` is a Unix timestamp, about the run's end time, not a repeat count.
- `blocked_rooms` is `{room id: reason}`; ids, not names.
- `cleanup_method` was "Customized cleaning" for all 29 runs, so it tells nothing; `water_tank` was always "Not installed" and `pet` always false.
- There is no per-run route, room list, suction or water setting, so the app's path view cannot be built from this sensor.

## "Mop detached" with no pads fitted (observed 2026-12-30)

Robot: L40 Plus, firmware 4.3.9_1178 (the app called it the latest). Mop pads had been off since new. All schedules were vacuum only.

- Observed: a 13:00 scheduled run stopped with "Mop detached. Please install it before resuming cleaning." (app log, 2 days). The 14:00 run on the same days went ahead.
- Observed: Home Assistant's mop pad sensor read "installed" again some hours after a run, then "not installed" at the next run start. On one day this raised `mop_removed`; on another day the same change raised nothing.
- Not found: a cause, or a setting that turns the check off. A schedule mode change does not apply, as the tasks were already vacuum only.
- Unverified fixes: fit both pads, leave the robot docked a few minutes, then remove them; restart the robot.
- Separate issue the same day: Home Assistant had stopped receiving data. Restarting it brought the data back; the integration was also updated from v2.0.3 to v2.0.5.
