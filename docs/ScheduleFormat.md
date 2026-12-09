# Robot cleaning schedule format

This note describes the cleaning schedule string that a Dreame robot vacuum stores on the robot itself. Everything here is observed on a live robot and read from public integration source code. None of it is an official specification from the manufacturer, so treat every field as observed until more samples confirm it.

## Where the string lives

The Dreame property model exposes the schedule as siid 8, piid 2. Schedules written through the vendor app use the same property, so they are stored on the robot and should keep running with Wi-Fi and the home computer off. This is inferred from the shared property, not tested here. The Tasshack integration reads it as `status.schedule` and validates it in `custom_components/dreame_vacuum/dreame/device.py` (function `_schedule_changed`). Deleting a task uses action siid 8, aiid 1. The setter checks that the string has at least 9 dash-separated fields and a colon in the time field. The integration notes a TODO to turn the setter into a service.

## Task layout

Tasks are joined by a semicolon. Each task has eight dash-separated fields:

`id-state-time-repeats-once-map_id-suction-water-options`

| Field | Meaning (observed) |
|---|---|
| id | Task number. |
| state | 1 or 2 means enabled. 3 means invalid. A disabled task is most likely 0 (inferred from the Tasshack decoder, UNVERIFIED on a real robot: confirm with the first supervised write). |
| time | Start time as HH:MM. |
| repeats | Seven characters, one per weekday. Observed: Sunday first, 1 means the task runs that day. For example 0111110 is Monday to Friday. |
| once | 0 for a repeating task. |
| map_id | The map the task belongs to. |
| suction | Suction level number. |
| water | Water level number. It has no effect when no mop pad is fitted. |
| options | A comma-separated list of room option integers, or `0`. |

## Options and room selection

The value `0` in the options field means no room list, which the robot treats as Global cleaning (every room on the map). A parser should map `0` to "all rooms" and warn about it, because a Global task cleans the whole house every time it runs.

Each room option integer is read as a 32-bit value with bytes counted from the low end, starting at 1. This reading is our interpretation of the observations, not a documented format.

- Byte 1 (low byte): the map room id.
- Byte 2: cycles in the low nibble (0x11 = x1, 0x12 = x2, 0x13 = x3, all three seen). The high nibble was 1 in every vacuum task, so it is probably the cleaning mode (mop untested, never written).
- Byte 3: suction. 0 Quiet, 1 Standard, 2 Intense, 3 Max. Decoded 2026-12-05 from app tasks that changed one thing at a time (see the table below).
- Byte 4 (top byte): 0x43 in the observed data.

| Room | Setting in the app | Integer | Bytes 4 to 1 |
|---|---|---|---|
| 4 | Vacuum Quiet x1 | 1124077828 | 43 00 11 04 |
| 4 | Vacuum Standard x1 | 1124143364 | 43 01 11 04 |
| 2 | Vacuum Intense x3 | 1124209410 | 43 02 13 02 |
| 2 | Vacuum Max x3 | 1124274946 | 43 03 13 02 |
| 10 | Vacuum Standard x2 | 1124143626 | 43 01 12 0a |
| 7 | Vacuum Quiet x1 | 1124077831 | 43 00 11 07 |
| 3 | Vacuum Max x2 | 1124274691 | 43 03 12 03 |
| 12 | Vacuum Intense x1 | 1124208908 | 43 02 11 0c |

Rooms in a multi-room task showed byte 3 as a count in an earlier reading (1124208898 and 1124208907 both have byte 3 = 2), but that is the same byte as suction: those two rooms were set to Intense, so the old "room count" reading was wrong and the integers still rebuild exactly. Source check: Tasshack (commit fec086c) only splits the options on commas and never decodes them, so this decode rests on the live data alone.

Several rooms are packed as one integer per room, in cleaning order, each with its own settings. A live two-room task (rooms 2 and 11 give 1124208898 and 1124208907) rebuilds exactly with the same Intense x1 settings on both. Rebuilding those two strings and a live single-room string from room ids reproduces them exactly (see the tests). Three or more rooms are not yet confirmed on a live task.

Confirmed 2026-12-05 from app tasks read back (a Max x2 task and an Intense x1 task): every suction 0 to 3 and cycles 1 to 3 now has a live sample, so the decode is enough to write from. Room ids are small integers assigned by the robot per map.

## Reading the schedule over the Home Assistant REST API

Use the standard entity state endpoint with a long-lived access token in the Authorization header as a bearer token. The schedule is among the attributes of the vacuum entity returned by that call. Print the attribute names first to find the exact key for a given integration version, then parse the string as described above. Never print the token. Keep it in a gitignored settings file.

## Open questions

- Still unconfirmed: the mode nibble for Mop and Vac and Mop (never written, vacuum only). Room settings may send a mop mode only when `allowed_cleaning_modes` in config lists it (default vacuum only); schedule building stays vacuum only regardless of that setting. Cycles x2 confirmed 2026-12-05 (Friday task, Standard x2 = byte 2 0x12). The app's New setup screen is one setting set per selected room, shown over the map with Clear settings.
- Confirmed 2026-12-05: DoraDeck's whole-list write created task 13 and a later edit moved it from 16:00 to 17:00 under the same id; the Dreame app showed both, so the write, in-place edit and read-back are proven. Deleting by omission and multi-change sends are not yet tried live.
- Whether three or more rooms follow the same per-room layout.
- How a write is accepted by the robot: the integration only exposes the schedule as a read property and a delete action, so the write route needed proving on a real robot. PROVEN 2026-12-05: one `set_property(8, 2, <whole list>)` through the Dreame cloud was accepted by the L40 Plus and the read-back matched. Source check (Tasshack dreame-vacuum at commit fec086c): the schedule is property siid 8, piid 2 (`types.py`), the device layer accepts it through its generic `set_property` after checking that every task has at least 9 dash fields, a non-zero id and a `:` in the time (`device.py`, marked "TODO: Convert this to service"), and the protocol sends it as a cloud `set_properties` with the account device id (`protocol.py`). DoraDeck's string and call match all of that.
- Whether the robot stores schedules with the same fields across firmware versions.
