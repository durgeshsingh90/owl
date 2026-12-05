"""
Smart IT feasibility test for Playwright automation.

What it does (and does NOT do):
  1. Opens your real Chrome (or Edge) with a dedicated automation profile.
  2. You complete SSO/MFA yourself in the window.
  3. Opens the Create Change form and records every visible field
     (labels, ids, ng-model, placeholders) into recon.json.
  4. Types a test value into the Summary field, reads it back, then clears it.
  5. Takes screenshots at each step.
  It NEVER clicks Save/Submit. Closing the window discards the draft.

Usage:
  pip install playwright
  python feasibility_test.py                 # uses installed Google Chrome
  python feasibility_test.py --channel msedge
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

DEFAULT_URL = "https://mastercard-smartit.onbmc.com/smartit/app/#/create/changePV"
TEST_TEXT = "PLAYWRIGHT FEASIBILITY TEST - DO NOT SAVE"

# Runs inside the page: collects every visible form control with the
# attributes we can later use as stable selectors.
RECON_JS = r"""
() => {
  const visible = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const text = el => (el ? (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ') : '');
  const labelFor = el => {
    if (el.labels && el.labels.length) return text(el.labels[0]);
    const lb = el.getAttribute('aria-labelledby');
    if (lb) return lb.split(' ').map(id => text(document.getElementById(id))).join(' ').trim();
    const wrap = el.closest('label');
    if (wrap) return text(wrap);
    // Smart IT often puts the label in a sibling/parent container
    let p = el.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const l = p.querySelector('label, .control-label, .field-label, [class*="label"]');
      if (l && !l.contains(el) && text(l)) return text(l);
    }
    return '';
  };
  const sel = 'input, textarea, select, [role="combobox"], [role="textbox"], [contenteditable="true"]';
  const out = [];
  document.querySelectorAll(sel).forEach((el, i) => {
    if (!visible(el)) return;
    if (el.type === 'hidden') return;
    out.push({
      index: i,
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || '',
      role: el.getAttribute('role') || '',
      label: labelFor(el),
      id: el.id || '',
      name: el.getAttribute('name') || '',
      ng_model: el.getAttribute('ng-model') || el.getAttribute('data-ng-model') || '',
      aria_label: el.getAttribute('aria-label') || '',
      placeholder: el.getAttribute('placeholder') || '',
      required: el.required || el.getAttribute('aria-required') === 'true',
      readonly: el.readOnly || false,
      classes: el.className && typeof el.className === 'string' ? el.className : '',
    });
  });
  const buttons = [...document.querySelectorAll('button, [role="button"], a.btn')]
    .filter(visible).map(b => text(b)).filter(Boolean);
  return { url: location.href, title: document.title, fields: out, buttons: [...new Set(buttons)] };
}
"""


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def find_summary(page):
    """Try the most likely ways Smart IT exposes the Summary field."""
    candidates = [
        ("label 'Summary'", lambda: page.get_by_label("Summary", exact=False)),
        ("placeholder 'Summary'", lambda: page.get_by_placeholder("Summary", exact=False)),
        ("ng-model *summary*", lambda: page.locator("[ng-model*='summary' i], [data-ng-model*='summary' i]")),
        ("name/id *summary*", lambda: page.locator("input[name*='summary' i], input[id*='summary' i], textarea[id*='summary' i]")),
    ]
    for desc, make in candidates:
        try:
            loc = make()
            n = loc.count()
            if n == 1 and loc.is_visible():
                return desc, loc
            if n > 1:
                log(f"  {desc}: {n} matches (ambiguous, skipping)")
        except Exception as e:  # noqa: BLE001 - diagnostic script
            log(f"  {desc}: error {e!r}")
    return None, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--channel", default="chrome", help="chrome | msedge | chromium")
    ap.add_argument("--profile", default=str(Path.home() / ".changebot-profile"))
    ap.add_argument("--out", default="feasibility_out")
    ap.add_argument("--no-prompt", action="store_true", help="for local testing only")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    result = {"started": datetime.now().isoformat(), "checks": {}}

    with sync_playwright() as pw:
        log(f"Launching {args.channel} with profile {args.profile}")
        ctx = pw.chromium.launch_persistent_context(
            args.profile,
            channel=None if args.channel == "chromium" else args.channel,
            headless=False if not args.no_prompt else True,
            viewport={"width": 1600, "height": 1000},
        )
        ctx.tracing.start(screenshots=True, snapshots=True)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        try:
            # ---- 1. SSO -------------------------------------------------
            page.goto(args.url, wait_until="domcontentloaded")
            if not args.no_prompt:
                print("\n>>> Complete SSO/MFA in the browser window.")
                print(">>> When the 'Create Change' form is fully visible, come back here and press Enter.")
                input()
            page.wait_for_load_state("networkidle", timeout=30_000)
            result["checks"]["sso_login"] = "smartit/app" in page.url or args.no_prompt
            result["final_url"] = page.url
            log(f"Current URL: {page.url}")
            page.screenshot(path=str(out / "01_after_login.png"), full_page=True)

            # ---- 2. Recon -----------------------------------------------
            frames = []
            for fr in page.frames:
                try:
                    data = fr.evaluate(RECON_JS)
                    data["frame_url"] = fr.url
                    frames.append(data)
                except Exception as e:  # noqa: BLE001
                    frames.append({"frame_url": fr.url, "error": repr(e)})
            (out / "recon.json").write_text(json.dumps(frames, indent=2))
            total = sum(len(f.get("fields", [])) for f in frames)
            result["checks"]["fields_found"] = total
            result["checks"]["iframes"] = len(page.frames) - 1
            log(f"Recon: {total} visible fields across {len(frames)} frame(s) -> recon.json")

            # ---- 3. Fill + read back Summary ----------------------------
            desc, summary = find_summary(page)
            if summary is None:
                log("Summary field NOT located automatically (see recon.json; we will map it manually).")
                result["checks"]["summary_fill"] = "not_located"
            else:
                log(f"Summary located via {desc}")
                summary.click()
                summary.fill(TEST_TEXT)
                summary.press("Tab")
                time.sleep(0.5)
                got = summary.input_value() if summary.evaluate("e => 'value' in e") else summary.inner_text()
                ok = got.strip() == TEST_TEXT
                result["checks"]["summary_fill"] = "ok" if ok else f"mismatch: {got!r}"
                result["checks"]["summary_locator"] = desc
                log(f"Read-back {'OK' if ok else 'MISMATCH'}: {got!r}")
                page.screenshot(path=str(out / "02_summary_filled.png"), full_page=True)
                summary.fill("")
                log("Summary cleared.")

            if not args.no_prompt:
                print("\n>>> Test done. Nothing was saved. Press Enter to close the browser (draft is discarded).")
                input()
        except PWTimeout as e:
            result["error"] = f"timeout: {e}"
            log(result["error"])
        except Exception as e:  # noqa: BLE001
            result["error"] = repr(e)
            log(f"Error: {e!r}")
            try:
                page.screenshot(path=str(out / "99_error.png"), full_page=True)
            except Exception:  # noqa: BLE001
                pass
        finally:
            ctx.tracing.stop(path=str(out / "trace.zip"))
            ctx.close()

    result["finished"] = datetime.now().isoformat()
    (out / "result.json").write_text(json.dumps(result, indent=2))
    print("\n===== RESULT =====")
    print(json.dumps(result["checks"], indent=2))
    if "error" in result:
        print("error:", result["error"])
    print(f"Outputs in: {out.resolve()}")
    return 0 if "error" not in result else 1


if __name__ == "__main__":
    sys.exit(main())
