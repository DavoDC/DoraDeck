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
| state | 1 or 2 means enabled. 3 means invalid. |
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

Only the single-room case is recorded so far. How several rooms are packed into one task is not confirmed, so a writer should not assume the layout for multi-room tasks until a multi-room sample has been decoded.

## Reading the schedule over the Home Assistant REST API

Use the standard entity state endpoint with a long-lived access token in the Authorization header as a bearer token. The schedule is among the attributes of the vacuum entity returned by that call. Print the attribute names first to find the exact key for a given integration version, then parse the string as described above. Never print the token. Keep it in a gitignored settings file.

## Open questions

- The meaning of byte 2 (0x11) in room options.
- The packing of several rooms into one options list.
- Whether the robot stores schedules with the same fields across firmware versions.
