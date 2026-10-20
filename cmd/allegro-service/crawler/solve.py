"""Seed the Chrome profile that fetch.py needs, by having a human solve the
DataDome challenge once.

This is unavoidable. Measured on 2026-10-20: DataDome challenges every session
that has never cleared a challenge, and the cleared state cannot be exported --
cookies-only `storage_state` is still challenged even with `indexed_db=True`, and
an empty persistent profile is challenged too. Only the specific profile
directory that solved it works. The resulting `datadome` cookie lasted ~1 year,
so this is a once-a-year chore, not a daily one.

Needs a real display, so run it on a desktop and copy the profile dir to the
server. The IP does not have to match: a Tokyo datacenter proxy was measured to
pass with a profile solved on a Hanoi residential line.

    python solve.py --profile /var/lib/allegro/profile

No Enter to press -- it polls the page and detects the cleared state itself, then
verifies on a real listing before declaring success. Verification matters: a
profile that still carries a challenge is worse than no profile, because every
later run would silently reuse it.
"""
import argparse
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from fetch import (
    EXTRACT_JS,
    MIN_LISTING_BYTES,
    dismiss_consent,
    goto,
    is_blocked,
    lazy_scroll,
)

HOME = "https://allegro.pl/"
VERIFY_URL = "https://allegro.pl/listing?string=laptop"


def main() -> int:
    ap = argparse.ArgumentParser(description="Solve Allegro's DataDome challenge once, by hand")
    ap.add_argument("--profile", required=True, help="profile dir to create/seed")
    ap.add_argument("--proxy", default=None, help="http://user:pass@host:port (optional)")
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for the human (default 300)")
    args = ap.parse_args()

    profile = Path(args.profile)
    profile.mkdir(parents=True, exist_ok=True)

    launch_kw = {"channel": "chrome", "headless": False, "no_viewport": True}
    if args.proxy:
        launch_kw["proxy"] = {"server": args.proxy}

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(str(profile), **launch_kw)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            print(f">>> Solve the challenge in the window that just opened ({HOME}).", file=sys.stderr)
            print(f">>> No need to press anything; waiting up to {args.wait}s.", file=sys.stderr)
            goto(page, HOME, 60000)

            deadline = time.time() + args.wait
            cleared = False
            while time.time() < deadline:
                page.wait_for_timeout(3000)
                try:
                    html = page.content()
                except Exception:
                    continue
                if not is_blocked(html) and len(html) >= MIN_LISTING_BYTES:
                    cleared = True
                    break
                print(f"    still challenged ({len(html)} bytes), {int(deadline - time.time())}s left",
                      file=sys.stderr)

            if not cleared:
                print("[!] not cleared in time. Nothing was saved.", file=sys.stderr)
                return 1

            dismiss_consent(page)

            # Verify on a real listing rather than trusting the homepage: the
            # homepage clearing does not by itself prove the listing will load.
            print(f"[+] verifying on {VERIFY_URL}", file=sys.stderr)
            goto(page, VERIFY_URL, 60000)
            html = ""
            for _ in range(10):
                page.wait_for_timeout(3000)
                try:
                    html = page.content()
                except Exception:
                    continue
                if not is_blocked(html) and len(html) >= MIN_LISTING_BYTES:
                    break
            lazy_scroll(page, 4)
            cards = len(page.evaluate(EXTRACT_JS))

            if is_blocked(html) or cards == 0:
                print(f"[!] verification failed (blocked={is_blocked(html)}, cards={cards}). "
                      "The profile is not usable; solve it again.", file=sys.stderr)
                return 1

            print(f"[+] verified: {cards} cards parsed.", file=sys.stderr)
            print(f"[+] profile ready at {profile}", file=sys.stderr)
            print("[+] copy this whole directory to the server; mount it as the "
                  "service's Allegro.ProfileDir.", file=sys.stderr)
            return 0
        finally:
            ctx.close()


if __name__ == "__main__":
    sys.exit(main())
