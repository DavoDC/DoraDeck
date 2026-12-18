"""phone_check: judge every DoraDeck tab under real mobile emulation (iPhone 16, 393 x 852, scale 3, touch) with machine findings.

Usage: python scripts/phone_check.py [--out DIR] [--tab overview] [--width 393] [--json]
Reuses ui_check's offline fixture server (synthetic map, fake transport, nothing is ever sent). Per tab it writes
<out>/phone-<tab>.png (the first screen, what a thumb sees) and <out>/phone-<tab>-full.png, prints one line of numbers,
and exits 1 on any finding. Findings are facts, not taste: still LOOK at the PNGs (docs/PHONE.md, the look step).
Checks: layout viewport equals device width, no sideways page scroll, no visible text under 11px, tap targets at
least 44 x 44, inputs 16px or more (iOS zooms below), header no taller than a third of the screen, the active tab
button fully inside the tab strip, nothing visible cut off by its own box (clipped text).
"""
import argparse
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import ui_check as u  # noqa: E402
import doradeck_edit  # noqa: E402

TABS = ("overview", "map", "table", "schedule", "history", "settings")
IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
MIN_TEXT, MIN_TAP, MIN_INPUT = 11, 44, 16

# One page.evaluate: returns {findings: [...], nums: {...}}. Runs in the page, so it sees real boxes.
JS = r"""
({minText, minTap, minInput}) => {
  const out = [], vw = window.innerWidth;
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'
      && !e.closest('[hidden],[aria-hidden=true]'); };
  const name = e => (e.getAttribute('aria-label') || e.innerText || e.id || e.className || e.tagName).toString().trim().replace(/\s+/g, ' ').slice(0, 40);
  const nums = {innerWidth: vw, scrollWidth: document.documentElement.scrollWidth,
                header: Math.round((document.querySelector('header') || {getBoundingClientRect: () => ({height: 0})}).getBoundingClientRect().height)};
  if (vw > 430) out.push('viewport: layout width ' + vw + ' is not the device width (meta missing?)');
  if (nums.scrollWidth > vw + 1) out.push('hscroll: page is ' + nums.scrollWidth + 'px wide in a ' + vw + 'px viewport');
  if (nums.header > window.innerHeight / 3) out.push('header: ' + nums.header + 'px tall (over a third of the screen)');
  const small = new Map(), tiny = [], clipped = [];
  for (const e of document.querySelectorAll('body *')) {
    if (!vis(e)) continue;
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (own) {
      const px = parseFloat(getComputedStyle(e).fontSize) * (parseFloat(getComputedStyle(document.body).zoom) || 1);
      if (px < minText) small.set(name(e), px.toFixed(1));
      if (e.scrollWidth > e.clientWidth + 2 && getComputedStyle(e).overflowX === 'hidden' && getComputedStyle(e).textOverflow !== 'ellipsis' && e.clientWidth > 0) clipped.push(name(e));
    }
    if (e.matches('button,a[href],select,input:not([type=hidden]),[role=tab],[role=button],summary,label[for]')) {
      const r = e.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight * 4) continue;
      if (r.height < minTap - .5 || r.width < minTap - .5) tiny.push(name(e) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
      if (e.matches('select,input:not([type=checkbox]):not([type=radio])') && parseFloat(getComputedStyle(e).fontSize) < minInput) out.push('input-size: ' + name(e) + ' is ' + getComputedStyle(e).fontSize);
    }
  }
  if (small.size) out.push('small-text: ' + [...small].slice(0, 6).map(([k, v]) => k + ' ' + v + 'px').join('; ') + (small.size > 6 ? ' (+' + (small.size - 6) + ')' : ''));
  if (tiny.length) out.push('tap-target: ' + tiny.length + ' under ' + minTap + 'px: ' + tiny.slice(0, 6).join('; ') + (tiny.length > 6 ? ' ...' : ''));
  if (clipped.length) out.push('clipped-text: ' + clipped.slice(0, 5).join('; '));
  const strip = document.querySelector('.tabs'), act = strip && strip.querySelector('[aria-selected=true]');
  if (strip && act) { const a = act.getBoundingClientRect(), s = strip.getBoundingClientRect();
    if (a.left < s.left - 1 || a.right > s.right + 1) out.push('active-tab: "' + name(act) + '" is cut off by the tab strip'); }
  if (strip) { const hidden = [...strip.children].filter(c => { const r = c.getBoundingClientRect(), s = strip.getBoundingClientRect(); return r.right > s.right + 1 || r.left < s.left - 1; }).map(name);
    nums.tabsHidden = hidden.length; if (hidden.length) out.push('tabs-hidden: ' + hidden.join(', ') + ' need a sideways swipe to reach'); }
  const lostCols = [...document.querySelectorAll('.htab thead th')].filter(t => getComputedStyle(t).display === 'none').map(name);
  if (lostCols.length) out.push('hidden-column: History hides ' + lostCols.join(', ') + ' on the phone (every column must be reachable, scroll sideways instead)');
  nums.tapTiny = tiny.length; nums.smallText = small.size;
  return {findings: out, nums};
}
"""


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "data" / "phone-check"))
    ap.add_argument("--tab", choices=TABS, action="append")
    ap.add_argument("--width", type=int, default=393)
    ap.add_argument("--height", type=int, default=852)
    ap.add_argument("--json", action="store_true", help="print findings as JSON (for the hourly loop)")
    ap.add_argument("--probe", help="CSS selector: print each match's tag, class, top and height (find what makes a gap)")
    ap.add_argument("--fixture", default=str(ROOT / "tests" / "fixtures" / "ha_state_sample.json"))
    args = ap.parse_args(argv[1:])
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[fail] playwright is not installed (pip install playwright).")
        return 2
    t0 = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    u._isolate()
    settings = {"url": "http://127.0.0.1:1", "token": "x", "entity": "vacuum.dora_l40"}
    srv = doradeck_edit.make_server("127.0.0.1", 0, settings, args.fixture, transport=u.FakeTransport(),
                                    log_dir=str(out / "logs"), map_source=u.synthetic_map)
    srv.RequestHandlerClass.history_fixture = str(ROOT / "tests" / "fixtures" / "ha_history_sample.json")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://localhost:{srv.server_address[1]}/"
    report, problems, console_urls = {}, [], {}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": args.width, "height": args.height}, device_scale_factor=3,
                                  is_mobile=True, has_touch=True, user_agent=IPHONE_UA)
        page = ctx.new_page()
        page.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}") if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        # a reload aborts the polls in flight (ERR_ABORTED): that is the harness, not the page
        page.on("requestfailed", lambda r: problems.append(f"requestfailed: {r.url}") if "ABORTED" not in str(r.failure) else None)
        for tab in args.tab or TABS:
            page.goto(url + "#" + tab)
            page.reload()
            page.wait_for_timeout(1600)
            page.wait_for_function("document.body.dataset.tab === %s" % json.dumps(tab), timeout=5000)
            res = page.evaluate(JS, {"minText": MIN_TEXT, "minTap": MIN_TAP, "minInput": MIN_INPUT})
            if args.probe:
                for row in page.evaluate("s=>[...document.querySelectorAll(s)].map(e=>{const r=e.getBoundingClientRect();return e.tagName+'.'+e.className+' top '+Math.round(r.top)+' h '+Math.round(r.height)})", args.probe):
                    print("probe:", row)
            page.screenshot(path=str(out / f"phone-{tab}.png"))
            page.screenshot(path=str(out / f"phone-{tab}-full.png"), full_page=True)
            report[tab] = res
        browser.close()
    srv.shutdown()
    srv.server_close()
    total = sum(len(r["findings"]) for r in report.values()) + len(problems)
    if args.json:
        print(json.dumps({"tabs": report, "console": problems, "total": total}, indent=1))
    else:
        for tab, r in report.items():
            n = r["nums"]
            print(f"{tab:9} scrollW {n['scrollWidth']}/{n['innerWidth']} header {n['header']}px tapTiny {n['tapTiny']} smallText {n['smallText']} tabsHidden {n.get('tabsHidden', 0)}")
            for f in r["findings"]:
                print("   -", f)
        for pr in problems:
            print("   - console:", pr)
        print(f"FINDINGS: {total} ({time.time() - t0:.1f}s) PNGs in {out}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
