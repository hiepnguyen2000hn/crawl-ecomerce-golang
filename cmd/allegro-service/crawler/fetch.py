"""Fetch one Allegro listing URL and print the offers as JSON on stdout.

Invoked as a subprocess by allegro-service. Everything about how this runs was
settled by measurement on 2026-10-20 against allegro.pl -- see README.md in this
service for the evidence. The short version, because each line below is load
bearing and looks arbitrary otherwise:

  * Allegro is behind DataDome, which challenges every session that has never
    solved a challenge. It is not detecting automation -- headers, UA, client
    hints and navigator.webdriver were all measured to be irrelevant.
  * The cleared state lives ONLY in the Chrome profile directory. It cannot be
    exported: a cold launch carrying the exact same `datadome` cookie via
    storage_state is still challenged, even with indexed_db=True. So this uses
    launch_persistent_context against a profile a human solved once.
  * HEADLESS IS BLOCKED. Same profile, same IP, same binary: headed passes,
    headless gets the challenge shell. On a server, wrap in `xvfb-run`.
  * The IP does not matter. A Tokyo datacenter proxy returned a full page.
    No residential proxy needed.
  * No GPU needed. SwiftShader software rendering passes.

Exit codes are how the Go side tells a dead session from an empty result; they
are three distinct conditions and collapsing them loses the one piece of
information the operator needs:

    0  OK          offers found, printed on stdout
    2  CHALLENGED  DataDome shell -- the profile needs a human re-solve
    3  EMPTY       real page, zero cards -- parser drift or a dead URL
    4  USAGE       bad arguments or missing profile
"""
import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BLOCK_MARKERS = ("captcha-delivery.com", "DataDome Device Check", "geo.captcha-delivery")

# A fully rendered listing is ~3.3MB; the DataDome shell is ~1.5KB. Anything in
# between is a half-loaded page, which is neither a pass nor a block.
MIN_LISTING_BYTES = 200_000

EXIT_OK, EXIT_CHALLENGED, EXIT_EMPTY, EXIT_USAGE = 0, 2, 3, 4

# Every field comes off an aria-label rather than a CSS class. Allegro ships
# hashed class names that churn constantly; the accessibility labels do not --
# "899,00 zł aktualna cena", "4,54 na 5, 13 ocen produktu". Measured fill rates
# over 122 offers: title/url/price 122, product_id/offer_id 120, delivery 120,
# price_with_delivery 95, rating/review_count 83, bought_recently 67. The sparse
# ones are genuinely absent on cards with no reviews or no delivery estimate.
EXTRACT_JS = r"""
() => {
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const money = (s) => {
    if (!s) return null;
    const m = clean(s).match(/(\d[\d  .]*,\d{2}|\d[\d  .]*)\s*(?:zł|PLN)/);
    if (!m) return null;
    const v = parseFloat(m[1].replace(/[  .]/g, '').replace(',', '.'));
    return Number.isFinite(v) ? v : null;
  };
  const aria = (card, re) =>
    Array.from(card.querySelectorAll('[aria-label]'))
      .map((e) => e.getAttribute('aria-label'))
      .find((l) => re.test(l)) || null;

  const cards = Array.from(document.querySelectorAll('article'))
    .filter((a) => a.querySelector('a[href*="/produkt/"], a[href*="/oferta/"]'));

  return cards.map((card, i) => {
    const link = card.querySelector('a[href*="/produkt/"], a[href*="/oferta/"]');
    const raw = link ? link.href : null;
    let url = null, productId = null, offerId = null;
    if (raw) {
      const u = new URL(raw);
      offerId = u.searchParams.get('offerId');
      url = u.origin + u.pathname;
      const idm = u.pathname.match(/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/);
      productId = idm ? idm[1] : null;
    }

    const h = card.querySelector('h2, h3');
    const img = card.querySelector('img');
    const title = clean(h ? h.innerText : '') || (img ? clean(img.alt) : null) || null;

    const priceLabel = aria(card, /aktualna cena/);
    const withDelivery = Array.from(card.querySelectorAll('p'))
      .map((e) => clean(e.textContent))
      .find((t) => /z dostawą/.test(t)) || null;

    const ratingLabel = aria(card, /na 5/);
    const rm = ratingLabel ? ratingLabel.match(/([\d,]+)\s*na 5,\s*(\d+)\s*ocen/) : null;

    const boughtLabel = aria(card, /kupiło ostatnio/);
    const bm = boughtLabel ? boughtLabel.match(/(\d+)/) : null;

    const deliveryLabel = aria(card, /^dostawa/);

    return {
      position: i + 1,
      product_id: productId,
      offer_id: offerId,
      title,
      url,
      price: money(priceLabel),
      price_with_delivery: money(withDelivery),
      currency: priceLabel ? 'PLN' : null,
      rating: rm ? parseFloat(rm[1].replace(',', '.')) : null,
      review_count: rm ? parseInt(rm[2], 10) : null,
      bought_recently: bm ? parseInt(bm[1], 10) : null,
      super_seller: !!aria(card, /Super Sprzedawca/),
      smart: !!aria(card, /Allegro Smart/),
      delivery: deliveryLabel ? clean(deliveryLabel.replace(/\s*zobacz szczegóły\s*$/, '')) : null,
      sponsored: !!aria(card, /Promowane|Reklama/),
    };
  });
}
"""

CONSENT_SELECTORS = (
    '[data-role="accept-consent"]',
    'button:has-text("OK, zgadzam się")',
    'button:has-text("Przejdź do serwisu")',
)


def is_blocked(html: str) -> bool:
    return any(m in html for m in BLOCK_MARKERS)


def goto(page, url: str, timeout_ms: int) -> None:
    """Navigate without insisting on a load event.

    DataDome interrupts the first navigation to bounce through `?dd_referrer=`,
    which aborts `domcontentloaded` and raises. That redirect is the normal path
    in, not a failure, so commit and let settle() do the waiting.
    """
    try:
        page.goto(url, wait_until="commit", timeout=timeout_ms)
    except Exception as e:
        print(f"nav interrupted: {str(e).splitlines()[0][:80]}", file=sys.stderr)


def settle(page, retries: int, settle_ms: int) -> str:
    """Wait for the page to stop moving, then return its HTML.

    `content()` raises "page is navigating" for the first few seconds while
    DataDome bounces us, and the challenge shell is also what you see
    mid-redirect. Seeing the shell once therefore means nothing -- only still
    seeing it after every retry is a real block.
    """
    html = ""
    for _ in range(retries):
        page.wait_for_timeout(settle_ms)
        try:
            html = page.content()
        except Exception:
            continue
        if not is_blocked(html) and len(html) >= MIN_LISTING_BYTES:
            return html
    return html


def dismiss_consent(page) -> None:
    for sel in CONSENT_SELECTORS:
        try:
            loc = page.locator(sel)
            if loc.count():
                loc.first.click(timeout=3000)
                page.wait_for_timeout(1500)
                return
        except Exception:
            continue


def lazy_scroll(page, steps: int) -> None:
    """Cards below the fold do not render until scrolled into view."""
    for _ in range(steps):
        page.mouse.wheel(0, 1300)
        page.wait_for_timeout(400)


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch one allegro.pl listing URL as JSON")
    ap.add_argument("url", help="e.g. https://allegro.pl/listing?string=laptop")
    ap.add_argument("--profile", required=True, help="Chrome profile dir that has solved the challenge")
    ap.add_argument("--proxy", default=None, help="http://user:pass@host:port (optional; the IP does not matter)")
    ap.add_argument("--nav-timeout-ms", type=int, default=60000)
    ap.add_argument("--settle-ms", type=int, default=3000)
    ap.add_argument("--retries", type=int, default=10)
    ap.add_argument("--scroll-steps", type=int, default=8)
    ap.add_argument(
        "--headless",
        action="store_true",
        help="MEASURED TO BE BLOCKED. Only for reproducing that; use xvfb-run instead.",
    )
    args = ap.parse_args()

    profile = Path(args.profile)
    if not profile.is_dir():
        print(
            f"profile dir not found: {profile}\n"
            "A human must solve the DataDome challenge once; see this service's README "
            "(`solve.py`). There is no way to skip this step and no way to ship the "
            "cleared state as a file -- it only exists inside the profile directory.",
            file=sys.stderr,
        )
        return EXIT_USAGE

    launch_kw = {
        "channel": "chrome",
        "headless": args.headless,
        "no_viewport": True,
    }
    if args.proxy:
        launch_kw["proxy"] = {"server": args.proxy}

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(str(profile), **launch_kw)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            goto(page, args.url, args.nav_timeout_ms)
            html = settle(page, args.retries, args.settle_ms)

            if is_blocked(html):
                print(
                    f"DataDome challenge after {args.retries} settle attempts "
                    f"({len(html)} bytes). The profile's session is gone -- a human has to "
                    "re-solve it. Do NOT change engine, UA or headers: all three were "
                    "measured irrelevant.",
                    file=sys.stderr,
                )
                return EXIT_CHALLENGED

            dismiss_consent(page)
            lazy_scroll(page, args.scroll_steps)
            offers = page.evaluate(EXTRACT_JS)
        finally:
            ctx.close()

    if not offers:
        print(
            f"no cards on a {len(html)}-byte page that is not the challenge shell. "
            "Either the URL has no results, or Allegro changed its markup and the "
            "aria-label selectors need revisiting.",
            file=sys.stderr,
        )
        return EXIT_EMPTY

    json.dump({"url": args.url, "bytes": len(html), "offers": offers},
              sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
