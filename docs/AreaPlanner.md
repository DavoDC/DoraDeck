# Area planner

How the editor's "Load weekly plan" button builds a plan: it measures each room on the robot's map, converts area to minutes, and spreads the rooms over the week so the days are as even as possible.

## Area from the map (observed)

- The map camera in Home Assistant gives a PNG and attributes: per-room bounding boxes, label points, colour index and visibility, plus three calibration points. Observed.
- The calibration points give the exact pixel scale (1000 map units = 80 px on the tested map, so one pixel is 12.5 mm square). Map units are assumed to be millimetres: unverified, but a measured run of a known area agreed within a few percent.
- Floor pixels are classified by hue into the robot's four room colours, then given to the room of that colour whose box contains them (nearest label point when boxes overlap).
- The rendered map hides parts of rooms behind name pills and icons. Hidden pixels are filled back only where the same room lies on both sides along a row or a column. Where more than half of a room is hidden, the planner marks its area rough. Observed on one map; very small rooms are the weakest.
- A room's area can be overridden in `config/planner.json` (`area_override_m2`), for example from a run's Cleaning Details.

## Minutes and the plan

- Minutes per room = area times `min_per_m2` plus an optional per-room overhead (for example chairs). The default `min_per_m2` of 2.15 comes from one measured run. Unverified beyond that run.
- Rooms in `daily_base` run every day. Rooms in `cleans_per_week` with 2 run on days 3 or 4 apart. `pinned_days` and `forbidden_days` are honoured.
- The search minimises the longest day, then the spread. It is exact for ordinary weeks; a node budget stops pathological inputs and flags the result `exact: false`.
- The plan is only a draft. It goes through the same review and send steps as any edit.

## Settings

Copy `config/planner.example.json` to `config/planner.json` (gitignored). Every value there is a reference value: nothing is hardcoded in the code.

## Checking it

`python src/planner.py areas` prints each room's area and minutes from the saved map. `python src/planner.py plan` prints the balanced week. If you keep `config/area_reference.json` (gitignored) with areas from your own notes, a test compares the measured areas against them.

## Suction and cycles

`room_settings` in `config/planner.json` maps a room name to `[suction, cycles]` (suction 0 Quiet, 1 Standard, 2 Intense, 3 Max; cycles 1 to 3). The loaded plan carries these into every task that cleans the room. Rooms not listed are sent without a setting, so the robot default applies. The map's own per-room suction is not inherited: it is a robot-wide value that changes when someone edits a room in the app, so the plan states its settings in the config instead.

## Removing the numbered order badges

The map image draws a number badge per room when a custom cleaning order is set. The Map tab has a "Remove cleaning order numbers" button: it saves the current order to `config/snapshots/order-*.json`, then asks Home Assistant to set an empty cleaning sequence (the integration's documented way to turn the custom order off). Unverified on this install: the service name comes from the integration docs, and a forum post says the app's own Cleaning Sequence switch may need to be off too. Same gates as a send: writes enabled, live robot, confirm.

## Rooms table on the Map tab

The Map tab shows a Rooms table beside the map: area (m², `~` when partly hidden on the map), minutes for one clean, the suction and cycles the weekly plan sends (a dash means the robot default), and the map's current cleaning order. It comes from `/api/map` (`table`), is read-only, and falls back to a table without areas if the planner or its config fails.

## Two tasks a day

Load weekly plan builds 13:00 tasks for the rooms cleaned 3 or more times a week (and daily base rooms with no saved count); days with the same set of rooms share one task. Rooms cleaned once or twice get a 14:00 task per day, so the robot gets a break between the two runs. A plan needing more than ten tasks on the robot is refused. `check_plan` accepts both run times. The code is `edit_core.plan_edit` and `dreame_sched.EXTRA_TIME`.

## Rooms table moved to the Map table tab

The rooms table is now its own tab, Map table, and the Map tab holds the map beside the Room setup and Cleaning order panels. Every cell is editable: Suction and Cycles save to `room_settings`, Per week saves to `cleans_per_week` (1 to 6 or Daily; a daily base room shows Daily until a count is saved for it, and the saved count wins), and Order is sent to the robot at once. Columns sort, a Totals row sums area, minutes, cycles and weekly cleans, and a short panel on the right explains the colours. These plan settings reach the robot only through Load weekly plan; Home Assistant does not expose per-room settings to read back.
