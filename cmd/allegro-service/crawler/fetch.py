#!/usr/bin/env python3
"""
Allegro listing crawler powered by Camoufox (os="linux", humanize=True) + YOLO26 (ONNX) captcha solver.
Invoked as a subprocess by `cmd/allegro-service` or directly via CLI.

Extracts full product records from Allegro search/listing pages:
  - product_id, offer_id, title, url, image_url
  - brand (Marka / Producent / parsed from title), model (Model / Kod producenta / parsed from title)
  - condition (Stan), seller (Sprzedawca / logotype)
  - price, price_with_delivery, currency
  - rating, review_count, bought_recently, super_seller, smart, delivery, sponsored
  - specs (JSON map of all <dl><dt>/<dd> technical attributes on the card: processor, RAM, disk, screen, etc.)
  - position, page

Exit codes (contract with Go `crawler.Subprocess`):
  0  OK          offers found, printed as JSON on stdout
  2  CHALLENGED  blocked by DataDome after solver retries
  3  EMPTY       real page, zero cards
  4  USAGE       bad arguments
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import random
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunparse

# Import YOLO26 + Camoufox solver from scripts/camoufox-yolo-captcha
REPO_ROOT = Path(__file__).resolve().parents[3]
SOLVER_DIR = REPO_ROOT / "scripts" / "camoufox-yolo-captcha"
if str(SOLVER_DIR) not in sys.path:
    sys.path.insert(0, str(SOLVER_DIR))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from camoufox.sync_api import Camoufox  # noqa: E402
from captcha_solver import YOLO26CaptchaDetector, drag_slider  # noqa: E402
from puzzle_solver import PuzzleSolver, PuzzleMatchError, drag_distance  # noqa: E402

# The file is also loaded by diagnostic scripts via importlib.
CRAWLER_DIR = str(Path(__file__).resolve().parent)
if CRAWLER_DIR not in sys.path:
    sys.path.insert(0, CRAWLER_DIR)
from allegro_dom import (CONSENT_SELECTORS, EXTRACT_JS, COMMENTS_JS, MORE_REVIEWS_SELECTORS,
                         comment_targets, select_top_comments, build_page_url)
from allegro_proxy import (parse_proxy_line, load_proxies, webshare_proxies_from_json,
                           fetch_webshare_proxies, build_proxy)

BLOCK_MARKERS = (
    "captcha-delivery.com",
    "DataDome Device Check",
    "geo.captcha-delivery",
    "allegrocaptcha.com",
)

# Webshare-style proxy line: "host:port:user:pass" with an optional leading index.
MIN_LISTING_BYTES = 200_000
EXIT_OK, EXIT_CHALLENGED, EXIT_EMPTY, EXIT_USAGE = 0, 2, 3, 4

def extract_comments_from_product(
    page: Any, product_url: str, max_comments: int, detector: YOLO26CaptchaDetector
) -> list[dict[str, Any]]:
    """Open a product page, settle/solve DataDome, scroll to reviews, and extract
    up to max_comments top reviews. Best-effort: any failure returns []."""
    try:
        try:
            page.goto(product_url, wait_until="commit", timeout=60000)
        except Exception as e:
            print(f"(comment nav warning: {str(e).splitlines()[0][:80]})", file=sys.stderr)

        html, _ = settle_or_solve(page, detector)
        if is_blocked(html):
            # Blocked product page: bail early instead of burning the scroll/click
            # budget, so one challenged product doesn't eat the comment phase.
            return []
        # Reviews lazy-load near the bottom of the product page; scroll down in
        # steps with waits to trigger loading before extracting.
        for _ in range(14):
            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(450)
        page.wait_for_timeout(1500)

        raw: list[dict[str, Any]] = []
        for _ in range(3):
            clicked = False
            for sel in MORE_REVIEWS_SELECTORS:
                try:
                    loc = page.locator(sel)
                    if loc.count():
                        loc.first.click(timeout=2500)
                        page.wait_for_timeout(1200)
                        clicked = True
                        break
                except Exception:
                    continue
            raw = page.evaluate(COMMENTS_JS)
            if len(raw) >= max_comments or not clicked:
                break

        return select_top_comments(raw, max_comments)
    except Exception as e:
        print(f"(comment extract error for {product_url}: {str(e).splitlines()[0][:100]})", file=sys.stderr)
        return []


def host_os_name() -> str:
    sys_name = platform.system().lower()
    if "linux" in sys_name:
        return "linux"
    if "darwin" in sys_name:
        return "macos"
    return "windows"


def is_blocked(html: str) -> bool:
    return any(m in html for m in BLOCK_MARKERS)


def is_slider_captcha_challenge(html: str, page: Any) -> bool:
    if "t=bv" in html or "'t':'bv'" in html:
        return False
    if "geo.captcha-delivery.com/captcha/" in html or "'rt':'c'" in html:
        return True
    for frame in page.frames:
        if "captcha-delivery.com/captcha/" in frame.url and "t=bv" not in frame.url:
            return True
    return False


def slider_viewport_geometry(ctx: Any) -> dict[str, Any]:
    """Playwright boxes include iframe borders/scrolling/transforms in viewport CSS pixels."""
    geometry = {}
    for role, attribute in (
        ("handleRect", "data-allegro-slider-handle"),
        ("trackRect", "data-allegro-slider-track"),
        ("targetRect", "data-allegro-slider-target"),
        ("canvasRect", "data-allegro-puzzle-background"),
        ("pieceRect", "data-allegro-puzzle-piece"),
    ):
        locator = ctx.locator(f'[{attribute}="1"]').first
        geometry[role] = locator.bounding_box(timeout=2000) if locator.count() else None
    return geometry


def solve_datadome_captcha(page: Any, detector: YOLO26CaptchaDetector, max_attempts: int = 3) -> dict[str, Any] | None:
    for attempt in range(1, max_attempts + 1):
        page.wait_for_timeout(1800)

        target_frame = None
        for frame in page.frames:
            if "captcha-delivery.com" in frame.url:
                target_frame = frame
                break
        ctx = target_frame if target_frame is not None else page

        try:
            dom_info = ctx.evaluate(
                r"""() => {
                const bodyText = (document.body && document.body.innerText) || '';
                if (bodyText.includes('You have been blocked')) {
                    return { hardBlocked: true };
                }
                const visible = (el) => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect();
                    return r.width >= 8 && r.height >= 8 && getComputedStyle(el).visibility !== 'hidden';
                };
                const markerAttrs = ['data-allegro-slider-handle', 'data-allegro-slider-track', 'data-allegro-slider-target', 'data-allegro-puzzle-background', 'data-allegro-puzzle-piece'];
                for (const attr of markerAttrs) {
                    document.querySelectorAll(`[${attr}]`).forEach(el => el.removeAttribute(attr));
                }
                const explicitBg = Array.from(document.querySelectorAll(
                    '#captcha-bg, .captcha-bg, #puzzle-background, canvas[id*="background"], img[id*="background"]'
                )).find(visible);
                const canvases = Array.from(document.querySelectorAll('canvas')).filter(visible)
                    .sort((a,b) => b.getBoundingClientRect().width*b.getBoundingClientRect().height-a.getBoundingClientRect().width*a.getBoundingClientRect().height);
                const canvas = explicitBg || canvases.find(el => {
                    const r = el.getBoundingClientRect(); return r.width > 100 && r.height > 80;
                });
                const canvasRect = canvas ? canvas.getBoundingClientRect() : null;
                const explicitPiece = Array.from(document.querySelectorAll(
                    '#captcha-piece, .captcha-piece, #puzzle-piece, .puzzle-piece, .captcha__puzzle-piece, #slider-piece, canvas[id*="piece"], canvas[id*="slice"], img[id*="piece"], img[id*="slice"]'
                )).find(el => el !== canvas && visible(el));
                const piece = explicitPiece || (canvasRect && canvases.find(el => {
                    const r = el.getBoundingClientRect();
                    return el !== canvas && r.width < canvasRect.width*0.8 && r.height <= canvasRect.height;
                }));
                const pieceRect = piece ? piece.getBoundingClientRect() : null;
                if (canvas) canvas.setAttribute('data-allegro-puzzle-background', '1');
                if (piece) piece.setAttribute('data-allegro-puzzle-piece', '1');

                // .sliderTarget is the destination, not the draggable handle.
                let handle = Array.from(document.querySelectorAll('#slider-handle')).find(visible)
                    || Array.from(document.querySelectorAll('.slider')).find(visible);
                let track = handle && handle.closest('.sliderContainer, .slider-track');
                let target = track && track.querySelector('.sliderTarget');

                if (handle && !track) {
                    let p = handle.parentElement;
                    while (p && p !== document.body) {
                        const pr = p.getBoundingClientRect();
                        if (pr.width >= handle.getBoundingClientRect().width * 2.5 && pr.width <= 500) {
                            track = p;
                            break;
                        }
                        p = p.parentElement;
                    }
                }

                if (handle) handle.setAttribute('data-allegro-slider-handle', '1');
                if (track) track.setAttribute('data-allegro-slider-track', '1');
                if (target) target.setAttribute('data-allegro-slider-target', '1');
                return {
                    hardBlocked: false,
                    hasCanvas: !!(canvasRect && canvasRect.width > 100 && canvasRect.height > 80),
                    canvasRect: canvasRect ? {x: canvasRect.x, y: canvasRect.y, width: canvasRect.width, height: canvasRect.height} : null,
                    pieceRect: pieceRect ? {x: pieceRect.x, y: pieceRect.y, width: pieceRect.width, height: pieceRect.height} : null,
                    handleRect: handle ? (() => { const r = handle.getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width, height: r.height}; })() : null,
                    trackRect: track ? (() => { const r = track.getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width, height: r.height}; })() : null,
                    targetRect: target ? (() => { const r = target.getBoundingClientRect(); return {x: r.x, y: r.y, width: r.width, height: r.height}; })() : null,
                };
            }"""
            )
        except Exception as e:
            print(f"[!] Frame DOM inspect error (attempt {attempt}): {e}", file=sys.stderr)
            continue

        if dom_info.get("hardBlocked"):
            return {"solved": False, "reason": "hard_blocked_by_datadome"}

        try:
            geometry = slider_viewport_geometry(ctx)
        except Exception as exc:
            print(f"(captcha attempt {attempt}: viewport geometry unavailable: {type(exc).__name__})", file=sys.stderr)
            continue
        handle_rect = geometry.get("handleRect")
        track_rect = geometry.get("trackRect")
        target_rect = geometry.get("targetRect")
        canvas_rect = geometry.get("canvasRect")

        if not handle_rect:
            print(f"(captcha attempt {attempt}: slider handle not ready)", file=sys.stderr)
            continue

        start_x = handle_rect["x"] + handle_rect["width"] / 2.0
        start_y = handle_rect["y"] + handle_rect["height"] / 2.0

        detection = None
        inference_ms = 0.0
        piece_rect = geometry.get("pieceRect")
        if dom_info.get("hasCanvas") and canvas_rect and piece_rect:
            try:
                started = time.perf_counter()
                background_bytes = ctx.locator('[data-allegro-puzzle-background="1"]').first.screenshot(scale="css", timeout=5000)
                piece_bytes = ctx.locator('[data-allegro-puzzle-piece="1"]').first.screenshot(scale="css", timeout=5000)
                match = PuzzleSolver().match(background_bytes, piece_bytes,
                    search_start_x=max(0, piece_rect["x"]-canvas_rect["x"]+2))
                distance_x = drag_distance(match, canvas_rect, piece_rect, track_rect, handle_rect)
                inference_ms = (time.perf_counter()-started)*1000
                mode = match.method
                print(f"(PuzzleSolver: confidence={match.confidence:.3f}, gap_x={match.x:.1f}, distance={distance_x:.1f}px)", file=sys.stderr)
            except PuzzleMatchError as exc:
                print(f"(PuzzleSolver rejected: {exc})", file=sys.stderr)
                continue
            except Exception as exc:
                print(f"(PuzzleSolver image capture failed: {type(exc).__name__})", file=sys.stderr)
                continue
        elif dom_info.get("hasCanvas") and canvas_rect:
            clip_bytes = page.screenshot(
                clip={
                    "x": canvas_rect["x"],
                    "y": canvas_rect["y"],
                    "width": canvas_rect["width"],
                    "height": canvas_rect["height"],
                }
            )
            detection = detector.detect_from_bytes(clip_bytes)
            nparr = np.frombuffer(clip_bytes, np.uint8)
            img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
            img_w = img.shape[1] if img is not None else canvas_rect["width"]
            scale_x = canvas_rect["width"] / float(img_w)
            gap_center_css_x = detection.x_center * scale_x
            piece_init_offset_x = max(0.0, (handle_rect["x"] + handle_rect["width"] / 2.0) - canvas_rect["x"])
            distance_x = gap_center_css_x - piece_init_offset_x
            mode = f"puzzle_{detection.method}"
            inference_ms = detection.inference_ms
        elif target_rect:
            print("(PuzzleSolver: no background/piece image pair; using DOM target slider)", file=sys.stderr)
            distance_x = target_rect["x"] + target_rect["width"] / 2.0 - (handle_rect["x"] + handle_rect["width"] / 2.0)
            mode = "target"
        elif track_rect:
            distance_x = (track_rect["x"] + track_rect["width"] - handle_rect["width"] / 2.0) - (
                handle_rect["x"] + handle_rect["width"] / 2.0
            )
            mode = "track_dom"
        else:
            print(f"(captcha attempt {attempt}: no measurable target or track; skipping drag)", file=sys.stderr)
            continue

        end_rect = target_rect or track_rect
        distance_y = (end_rect["y"] + end_rect["height"]/2.0 - start_y) if end_rect else 0.0
        if distance_x <= 1:
            print(f"(captcha attempt {attempt}: no positive movement; waiting for challenge result)", file=sys.stderr)
            continue
        print(f"(captcha attempt {attempt}: drag from {start_x:.0f},{start_y:.0f} by {distance_x:.0f}px; mode={mode})", file=sys.stderr)
        drag_ms = drag_slider(
            page=page,
            start_x=start_x,
            start_y=start_y,
            distance_x=distance_x,
            distance_y=distance_y,
            overshoot_px=0.0,
            hold_delay_ms=0,
        )

        print(f"(captcha attempt {attempt}: drag completed in {drag_ms:.0f}ms)", file=sys.stderr)
        page.wait_for_timeout(3500)
        try:
            html_after = page.content()
        except Exception:
            html_after = ""

        if not is_blocked(html_after) and len(html_after) >= MIN_LISTING_BYTES:
            return {
                "solved": True,
                "attempt": attempt,
                "distance_x": round(distance_x, 2),
                "drag_ms": round(drag_ms, 2),
                "mode": mode,
                "inference_ms": round(inference_ms, 2),
            }

    return {"solved": False, "attempts": max_attempts}


def settle_or_solve(page: Any, detector: YOLO26CaptchaDetector, retries: int = 10) -> tuple[str, dict[str, Any] | None]:
    html = ""
    captcha_meta = None
    for _ in range(retries):
        page.wait_for_timeout(2000)
        try:
            html = page.content()
        except Exception:
            continue
        if not is_blocked(html) and len(html) >= MIN_LISTING_BYTES:
            return html, captcha_meta
        if is_slider_captcha_challenge(html, page):
            print("[!] Interactive slider detected; selecting PuzzleSolver, image detector, or DOM target.", file=sys.stderr)
            captcha_meta = solve_datadome_captcha(page, detector)
            if captcha_meta and captcha_meta.get("reason") == "hard_blocked_by_datadome":
                try:
                    html = page.content()
                except Exception:
                    pass
                return html, captcha_meta
            try:
                html = page.content()
            except Exception:
                html = ""
            if not is_blocked(html) and len(html) >= MIN_LISTING_BYTES:
                return html, captcha_meta
    return html, captcha_meta


def dismiss_consent(page: Any) -> None:
    for sel in CONSENT_SELECTORS:
        try:
            loc = page.locator(sel)
            if loc.count():
                loc.first.click(timeout=3000)
                page.wait_for_timeout(1200)
                return
        except Exception:
            continue


def lazy_scroll(page: Any, steps: int = 6) -> None:
    for _ in range(steps):
        page.mouse.wheel(0, 1300)
        page.wait_for_timeout(350)


def crawl_once(
    camoufox_kwargs: dict[str, Any], target_url: str, args: Any, detector: YOLO26CaptchaDetector
) -> tuple[list[dict[str, Any]], int, bool]:
    """One crawl attempt with a single browser/proxy context: fetch listing
    page(s), extract offers, then (optionally) per-product comments. Returns
    (offers, last_html_bytes, blocked). `blocked` is True if DataDome challenged
    the listing with no offers collected, so the caller can retry a new proxy."""
    all_offers: list[dict[str, Any]] = []
    last_html_bytes = 0
    blocked = False

    with Camoufox(**camoufox_kwargs) as browser:
        page = browser.new_page()
        for page_no in range(1, max(1, args.pages) + 1):
            page_url = build_page_url(target_url, page_no)
            try:
                page.goto(page_url, wait_until="commit", timeout=60000)
            except Exception as e:
                print(f"(navigation commit warning: {str(e).splitlines()[0][:80]})", file=sys.stderr)

            html, _ = settle_or_solve(page, detector)
            last_html_bytes = len(html)

            if is_blocked(html):
                print(f"blocked by DataDome on page {page_no} ({len(html)} bytes)", file=sys.stderr)
                blocked = True
                if not all_offers:
                    return all_offers, last_html_bytes, blocked
                break

            if page_no == 1:
                dismiss_consent(page)
            lazy_scroll(page)

            offers = page.evaluate(EXTRACT_JS)
            for o in offers:
                o["page"] = page_no
            all_offers.extend(offers)

            if args.max_items > 0 and len(all_offers) >= args.max_items:
                all_offers = all_offers[: args.max_items]
                break

        # Per-product comments: reuse the DataDome-warmed context. Best-effort and
        # BOUNDED — capped to --max-comment-products and a wall-clock budget — so
        # the comment phase can never run past the Go subprocess timeout and lose
        # the already-collected listing data. Every offer gets a comments list.
        if args.with_comments and all_offers:
            for o in all_offers:
                o.setdefault("comments", [])
            targets = comment_targets(all_offers, args.max_comment_products)
            started = time.monotonic()
            for o in targets:
                if (args.comment_budget_seconds > 0
                        and time.monotonic() - started > args.comment_budget_seconds):
                    print("(comment budget exhausted; remaining offers left without comments)",
                          file=sys.stderr)
                    break
                o["comments"] = extract_comments_from_product(
                    page, o["url"], args.max_comments, detector
                )

    return all_offers, last_html_bytes, blocked


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch Allegro listing URL(s) with Camoufox + YOLO26")
    ap.add_argument("url", nargs="?", help="Allegro listing URL (e.g. https://allegro.pl/listing?string=laptop)")
    ap.add_argument("--keyword", default="", help="Search keyword if URL is not provided")
    ap.add_argument("--pages", type=int, default=1, help="Number of pages to crawl (default: 1)")
    ap.add_argument("--max-items", type=int, default=0, help="Max offers to return (0 = unlimited)")
    ap.add_argument("--profile", default="", help="Optional profile directory")
    ap.add_argument("--proxy", default="", help="Optional single proxy URL")
    ap.add_argument("--proxy-file", default="", help="Webshare-style proxy list file for random rotation")
    ap.add_argument("--proxy-api-key", default=os.getenv("WEBSHARE_API_KEY", ""),
                    help="Webshare API key to fetch the proxy pool (default: env WEBSHARE_API_KEY)")
    ap.add_argument("--proxy-retries", type=int, default=5,
                    help="Max proxies to try from the pool on block (default: 5)")
    ap.add_argument("--headed", action="store_true", help="Show browser window (default is headless=True)")
    ap.add_argument("--with-comments", action="store_true", help="Also scrape top product reviews per offer")
    ap.add_argument("--max-comments", type=int, default=5, help="Max comments per product (default: 5)")
    ap.add_argument("--max-comment-products", type=int, default=10,
                    help="Max products to scrape comments for per run (default: 10)")
    ap.add_argument("--comment-budget-seconds", type=int, default=150,
                    help="Wall-clock budget for the whole comment phase (default: 150)")
    args = ap.parse_args()

    target_url = args.url
    if not target_url and args.keyword:
        target_url = f"https://allegro.pl/listing?{urlencode({'string': args.keyword})}"
    if not target_url:
        print("error: either url or --keyword is required", file=sys.stderr)
        return EXIT_USAGE

    detector = YOLO26CaptchaDetector()
    target_os = host_os_name()

    headless_env = os.getenv("PLAYWRIGHT_HEADLESS", "true").strip().lower()
    headless = False if args.headed else (headless_env not in ("0", "false", "no"))

    base_kwargs: dict[str, Any] = {
        "headless": headless,
        "os": target_os,
        "humanize": True,
    }

    # Build the proxy pool for random rotation + retry-on-block. Source priority:
    # Webshare API key -> proxy file -> single --proxy -> direct. Each source only
    # kicks in if the previous yielded nothing.
    proxies: list[str] = []
    if args.proxy_api_key:
        proxies = fetch_webshare_proxies(args.proxy_api_key)
        if not proxies:
            print("(webshare api returned no proxies; falling back)", file=sys.stderr)
    if not proxies and args.proxy_file:
        proxies = load_proxies(args.proxy_file)
        if not proxies:
            print(f"(proxy file '{args.proxy_file}' empty/unreadable; falling back)", file=sys.stderr)
    if not proxies and args.proxy:
        proxies = [args.proxy]

    if proxies:
        random.shuffle(proxies)
        attempts: list[str | None] = proxies[: max(1, args.proxy_retries)]
    else:
        attempts = [None]

    all_offers: list[dict[str, Any]] = []
    last_html_bytes = 0
    any_blocked = False

    for i, proxy in enumerate(attempts, 1):
        kwargs = dict(base_kwargs)
        if proxy:
            kwargs["proxy"] = build_proxy(proxy)
            kwargs["geoip"] = True
        offers, last_html_bytes, blocked = crawl_once(kwargs, target_url, args, detector)
        any_blocked = any_blocked or blocked
        if offers:
            all_offers = offers
            break
        label = "proxy" if proxy else "direct"
        state = "blocked" if blocked else "empty"
        tail = "retrying" if i < len(attempts) else "giving up"
        print(f"(attempt {i}/{len(attempts)} via {label} -> {state}; {tail})", file=sys.stderr)

    if not all_offers:
        if any_blocked:
            print(f"blocked by DataDome after {len(attempts)} attempt(s)", file=sys.stderr)
            return EXIT_CHALLENGED
        print(f"no product cards found on {last_html_bytes}-byte page", file=sys.stderr)
        return EXIT_EMPTY

    json.dump(
        {"url": target_url, "bytes": last_html_bytes, "offers": all_offers},
        sys.__stdout__,
        ensure_ascii=False,
    )
    sys.__stdout__.write("\n")
    return EXIT_OK


if __name__ == "__main__":
    # Browser/model libraries may print progress on stdout; reserve it for JSON.
    with contextlib.redirect_stdout(sys.stderr):
        sys.exit(main())
