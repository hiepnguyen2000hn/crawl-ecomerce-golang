# Allegro with WebSkrap

Allegro's local and Docker configs now call `cmd/allegro-service/crawler/fetch_webskrap.py`. It uses pinned **WebSkrap 4.7.0**, Chromium/CDP and the library's `solve_datadome=True` implementation. The old Camoufox entry point remains at `fetch.py`.

The adapter uses WebSkrap's document recorder, `settle(..., solve_datadome=True)` and final challenge check in the same order as `WebSkrapSession.fetch`. Keeping the page alive allows the existing Allegro product/review extractors to run and lets a headed diagnostic stay open. The library's slider algorithm is unmodified. Image/audio challenges, hard blocks and additional unsupported challenges remain failures; no other solver is substituted.

## Install locally

```bash
python3 -m venv scripts/webskrap/.venv
scripts/webskrap/.venv/bin/python -m pip install -r scripts/webskrap/requirements.txt
```

A locally installed Google Chrome is selected when present. Otherwise WebSkrap uses downloaded Chromium/Chrome for Testing:

```bash
scripts/webskrap/.venv/bin/webskrap install
```

Optional `ALLEGRO_BROWSER_CHANNEL=chrome` or `chromium` selects a channel. The OS sandbox and HTTPS certificate validation stay enabled. Browser profile data can be retained with `--profile PATH`.

## Headed test

The root `.env` supplies `WEBSHARE_API_KEY` if it is absent from the process environment. Explicit `--proxy` or `--proxy-file` takes priority. A configured but unavailable proxy source stops the run instead of falling back to direct networking.

```bash
DISPLAY=:0 scripts/webskrap/.venv/bin/python \
  cmd/allegro-service/crawler/fetch_webskrap.py \
  --keyword laptop --pages 1 --max-items 3 \
  --headed --keep-open --fresh-proxy \
  --profile /tmp/allegro-webskrap-test-profile \
  --with-comments --max-comment-products 1 --max-comments 3 \
  --diagnostics-dir /tmp/allegro-webskrap-test
```

Stdout preserves the Go service contract `{url, bytes, offers}`. Diagnostics go to stderr and optional `summary.json`/`final.png`. Exit codes are 0 (products), 2 (library `blocked`), 3 (empty), 4 (invalid CLI/proxy config), or 1 (other runtime error). `--keep-open` is for headed tests; it deliberately postpones process exit while the browser remains open.

The library's refusal is propagated; the adapter does not rotate to another proxy on the same refused run. `--fresh-proxy` selects one IP absent from recent local diagnostic history. Comments remain bounded and best-effort so a refused product detail page does not discard listing data.

## Local validation, 2026-12-31

- Proxy egress verified as `45.41.160.168`.
- Native Linux Chrome, timezone America/Chicago, language en-US, headed.
- `solve_datadome=True` was enabled.
- The protected listing returned HTTP 403 after the challenge. WebSkrap returned `blocked`, adapter exit code 2, zero products/comments.
- Browser was retained for inspection. This run does **not** establish a successful DataDome pass.
- Diagnostics: `/tmp/allegro-webskrap-live-1/summary.json`, `final.png` and `/tmp/allegro-webskrap-live-1.log`.

The two crawler engines share `allegro_dom.py` (product/review extraction) and `allegro_proxy.py` (proxy loading). These modules do not require the Camoufox/YOLO dependency stack.

## Docker

The Dockerfile installs WebSkrap and Chrome for Testing in the image. Build/start the updated worker with:

```bash
docker compose up -d --build --no-deps allegro-service
```

Docker image build and VPS deployment were not performed during this local test.
