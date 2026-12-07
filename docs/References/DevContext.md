# DoraDeck dev context

- The CSP in `src/doradeck_edit.py` (`csp(nonce)`) must keep `data:` in `img-src`, or CSS data-URI icons such as the select chevrons silently vanish.
- Page scale is one CSS variable (`--ui` in `src/editor_ui.html`); the pale-to-deep colour ramp (`--su0..3`, `--cy1..3`, `--wk1/2/7`) is shared by the selects and the map badges, so change colours there only.
- The Dreame service `vacuum_set_custom_cleaning` requires `suction_level` AND `repeats` on every call (HTTP 400 otherwise); `set_room_cleaning` fills the missing one with 1.
- Auto source-watch (`--watch`) is opt-in only, never a launcher default: several sessions edit this tree and each edit would restart the shared app.
- Preview source: `_robot_schedule` in `src/doradeck_edit.py` reads the robot via `transport.read()` and falls back to the HA attribute only when read is missing, off or fails; the response carries `source`.
- Read cache: a robot read is reused for `READ_TTL` (20 s) only when `last_read_source` is "robot"; a Home Assistant fallback is never cached, and any apply drops the cache.
- Read source: `ContainerTransport.read` sets `last_read_source` to "robot" or "ha" (`src/dreame_write.py`); a send whose read-back came from "ha" returns `verified_unknown`, and the page shows it as unconfirmed (`src/editor_ui.html`).
- Stale-list guard: `sync(..., expect=)` makes `scripts/ha_container_write.py` compare the live list with the reviewed one and print `{"refused": "changed"}` before any delete; `ContainerTransport` raises `WriteRefused(STALE_MSG)`.
- Partial failure: the container prints `{"deleted": [...]}` before exiting 1; `apply_changes` names only those ids, and says "may be deleted" for every planned id only when that list is unknown.
- Confirm plans: `plan_id()` binds the CSRF token and the exact inputs; `MAX_PLANS` bounds the list, and a plan is removed on use, even when the write then fails.
- Room pairs: `planner.set_room_setting(..., only=)` reads the partner value inside `_PLAN_LOCK`, so a stale pair cannot undo a concurrent edit; the robot's live value wins for the untouched field.
- Fixture mode: `OfflineTransport` (ENABLED = False) replaces the container transport; the startup banner prints sending OFF.
- Request log: every line ends with `took N.NNs` (`handle_one_request`).
- Map crop: `crop_cached` keys on the PNG bytes and layout and keeps at most 4 entries; the room table reads `/api/states` once per map.
- Writes: `src/atomic_io.py` is used by the planner file and cached files; `planner` updates run under `_PLAN_LOCK`.
- Tests that read `src/` files anchor the path to `Path(__file__)`, so pytest works from any cwd.
