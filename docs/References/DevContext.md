# DoraDeck dev context

- The CSP in `src/doradeck_edit.py` (`csp(nonce)`) must keep `data:` in `img-src`, or CSS data-URI icons such as the select chevrons silently vanish.
- Page scale is one CSS variable (`--ui` in `src/editor_ui.html`); the pale-to-deep colour ramp (`--su0..3`, `--cy1..3`, `--wk1/2/7`) is shared by the selects and the map badges, so change colours there only.
- The Dreame service `vacuum_set_custom_cleaning` requires `suction_level` AND `repeats` on every call (HTTP 400 otherwise); `set_room_cleaning` fills the missing one with 1.
- Auto source-watch (`--watch`) is opt-in only, never a launcher default: several sessions edit this tree and each edit would restart the shared app.
