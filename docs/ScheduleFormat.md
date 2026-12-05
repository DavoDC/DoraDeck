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
- Byte 2: always 0x11 in the observed data. Its meaning is unknown.
- Byte 3: the number of rooms.
- Byte 4 (top byte): 0x43 in the observed data.

Several rooms are packed as one integer per room, in cleaning order, and byte 3 of every integer holds the total number of rooms in the task. This was decoded from a live two-room task (rooms 2 and 11 give 1124208898 and 1124208907, both with count 2). Rebuilding those two strings and a live single-room string from room ids reproduces them exactly (see the tests). Three or more rooms are not yet confirmed on a live task.

## Reading the schedule over the Home Assistant REST API

Use the standard entity state endpoint with a long-lived access token in the Authorization header as a bearer token. The schedule is among the attributes of the vacuum entity returned by that call. Print the attribute names first to find the exact key for a given integration version, then parse the string as described above. Never print the token. Keep it in a gitignored settings file.

## Open questions

- The meaning of byte 2 (0x11) in room options. Hypothesis, UNVERIFIED: it packs the per-room suction and cycles. Evidence so far: the Dreame app task screen has Cleaning Mode (Vacuum, Mop, Vac and Mop), Suction Power (Quiet, Standard, Intense, Max) and Cycles (x1 to x3) per room, and a task made by DoraDeck with the app showing Vacuum, Standard, x1 is room integer 1124143364 (bytes 43 01 11 04). Data points (read live 2026-12-05, suction and water fields in the string stay 0 in both, so the settings live in the room integer): Wash house, Vacuum Standard x1 = 1124143364 (bytes 43 01 11 04, room 4); Kitchen, Vacuum Intense x3 = 1124209410 (bytes 43 02 13 02, room 2). Byte 1 is the room id in both. Byte 3 went 1 to 2 and byte 2 went 0x11 to 0x13, but two points changing two settings at once cannot say which byte is suction and which is cycles. To decode: change ONE setting per app task (same room), starting from Vacuum Standard x1. To decode: make tasks in the app with other settings, read them back, diff the integers. Never write a guessed value.
- Confirmed 2026-12-05: DoraDeck's whole-list write created task 13 and a later edit moved it from 16:00 to 17:00 under the same id; the Dreame app showed both, so the write, in-place edit and read-back are proven. Deleting by omission and multi-change sends are not yet tried live.
- Whether three or more rooms follow the same per-room layout.
- How a write is accepted by the robot: the integration only exposes the schedule as a read property and a delete action, so the write route needed proving on a real robot. PROVEN 2026-12-05: one `set_property(8, 2, <whole list>)` through the Dreame cloud was accepted by the L40 Plus and the read-back matched. Source check (Tasshack dreame-vacuum at commit fec086c): the schedule is property siid 8, piid 2 (`types.py`), the device layer accepts it through its generic `set_property` after checking that every task has at least 9 dash fields, a non-zero id and a `:` in the time (`device.py`, marked "TODO: Convert this to service"), and the protocol sends it as a cloud `set_properties` with the account device id (`protocol.py`). DoraDeck's string and call match all of that.
- Whether the robot stores schedules with the same fields across firmware versions.
