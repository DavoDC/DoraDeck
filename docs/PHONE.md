# Phone layout

DoraDeck is viewed on a phone over the tailnet, so the phone layout is a first-class design, checked in DevTools iPhone 16 emulation (393x852). The general rules and numbers live in the workspace mobile standard (`web-standard-notes/mobile.md`); this page records how DoraDeck applies them.

## Layout (width 700 px and below)

- Tabs sit in a fixed bottom bar (thumb zone), equal width, with the active tab marked by a top border and safe-area padding.
- The header is one row: logo, title, a single status row (live state, battery, saved-data). The robot name and state pills are hidden because the Overview already says them.
- The schedule draft bar sits above the tab bar.
- Buttons and selects are at least 44 px high, inputs and selects are 16 px so iOS does not zoom.
- History shows every column (Day, Start, End, Result, Type, Floor, Rooms, Area, Time, Note); the Day cell is sticky and the rest scrolls sideways inside the table box (the owner asked for them all, 2026-12-18).
- The Map Table keeps the Room column sticky and scrolls the other columns inside its box.
- The Schedule week shows day columns near full width.
- The Map is a touch map: one finger pans, two fingers pinch-zoom around the midpoint, a double tap on empty map zooms in or back to fit. On a coarse pointer only Fit remains (44 px), the +/- buttons are hidden. Observed by `python scripts/gesture_check.py` (real CDP touch events, exit 1 on a failed gesture).

## Reach it safely

For phone access use only HTTPS `tailscale serve`, never a raw TCP forwarder (a port proxy, `ssh -g -L`, `tailscale serve --tcp`) or Funnel. The server treats a Host of localhost as local, so a forwarded client skips the allowlist and could control the robot.

There is no login for local access, so any user or program on the same PC can use the editor.

## Check it

`python scripts/phone_check.py` loads the app against fixtures in real Chrome mobile emulation, measures horizontal scroll, header height, text under 11 px, tap targets under 44 px and inputs under 16 px on every tab, and writes screenshots to `data/phone-check/`. Open the PNGs and write down what you see; numbers alone miss gaps and clipped copy. Flags: `--tab`, `--width`, `--height`, `--json`, `--out`.

Known gaps: the fixture has no activity data, so the Overview timeline is not covered.
