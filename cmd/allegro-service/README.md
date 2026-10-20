# allegro-service

Takes an Allegro listing URL off `allegro.jobs`, fetches it through a real
browser, writes one row per product card into `allegro_raw`, and publishes
`crawl.completed.allegro`.

```sh
# one-time, on a machine WITH a display:
python crawler/solve.py --profile ./profile    # solve the captcha by hand

# then:
go run ./cmd/allegro-service -f cmd/allegro-service/etc/allegro.yaml
```

Job payload:

```json
{ "job_id": "<uuid>", "url": "https://allegro.pl/listing?string=laptop" }
```

## The one thing you have to know

**Allegro requires a Chrome profile that a human has solved the DataDome
challenge in, and that profile cannot be exported as a file.** There is no
API key, no header trick, and no engine switch that replaces it. Budget one
captcha solve per deployment, roughly once a year.

If you are here because jobs are dead-lettering with `datadome challenge`:
re-run `crawler/solve.py` and copy the profile over. Do **not** start changing
the user agent, the headers, or the browser engine — all three were measured
irrelevant, and the measurements are below.

## What was measured, and what it rules out

All on 2026-10-20, against `https://allegro.pl/`, from a Hanoi residential line.
Each row changed exactly one variable.

| Variable | Result |
|---|---|
| HTTP headers / client hints | **irrelevant.** Ours were byte-coherent with real Chrome 149: UA said Linux, `sec-ch-ua` said 149, `sec-ch-ua-full-version-list` said `149.0.7827.155`. Nothing to detect. |
| IP / geography | **irrelevant.** The user's hand-driven Chrome on the same IP loaded the site fine. A Webshare **Tokyo datacenter** proxy returned a full page, 61 offers. No residential proxy needed. |
| Navigation path | **irrelevant.** Deep-linking `/listing` and starting at the homepage are challenged identically. |
| `navigator.webdriver` | **irrelevant.** Set to `undefined` via `--disable-blink-features=AutomationControlled`: still challenged. |
| `--enable-automation` | **irrelevant.** Dropped via `ignore_default_args`: still challenged. |
| GPU | **irrelevant.** Forcing SwiftShader software rendering (WebGL string changes from `Intel UHD 630` to `SwiftShader`) still passes — which is why a GPU-less VPS is fine. |
| Empty persistent profile | **challenged.** "Persistent" is not the point; "has solved a challenge" is. |
| `storage_state` with the right `datadome` cookie | **challenged.** The cookie travels, the cleared state does not. |
| `storage_state(indexed_db=True)` | **challenged.** DataDome keeps nothing in IndexedDB (the only database present is `firebase-heartbeat-database`). |
| **Profile that solved the challenge** | **passes.** 61 cards/page, 122 over two pages. |
| **Headless, same solved profile** | **challenged.** This is the only knob that breaks a working session. |

So: DataDome never detected automation. It declines to serve anyone without a
cleared-challenge cookie, human or bot. What we lacked was a credential, not a
disguise.

### Consequences for deployment

- **Headless is impossible.** Wrap in `xvfb-run` (`Allegro.Xvfb: true`); the
  Dockerfile installs xvfb for exactly this.
- **Any IP works.** Datacenter, wrong country, doesn't matter.
- **No GPU needed.**
- **The service is stateful.** The profile directory is the state. Mount it as a
  volume, back it up, and do not share one directory between replicas — Chrome
  locks a profile dir, and the session is tied to that specific directory. This
  is why the consumer runs without `Concurrency`: parallelism costs one human
  captcha solve per worker.

### Still unverified

Two things could not be measured on the dev machine and are the residual risk:

- **`xvfb` itself.** The headed-vs-headless result was measured on a real
  display; `xvfb-run` was not installed. Software rendering passing is good
  evidence it will work, but it is evidence, not proof.
- **Copying a profile between machines.** Tested only between directories on one
  host. Since both GPU and IP proved irrelevant, cross-machine copying is
  unlikely to matter — but verify it on first deploy:

```sh
python crawler/fetch.py "https://allegro.pl/listing?string=laptop" \
    --profile /var/lib/allegro/profile | head -c 300
# exit 0 and JSON offers = good. exit 2 = the profile did not survive the move.
```

## Exit codes (the contract between fetch.py and Go)

| Code | Meaning | What to do |
|---|---|---|
| 0 | offers on stdout | — |
| 2 | `CHALLENGED` — DataDome shell | re-solve the profile |
| 3 | `EMPTY` — real page, no cards | look at the parser; Allegro changed its markup |
| 4 | `USAGE` — bad args or missing profile | fix config |

`2` and `3` are deliberately distinct: one is an expired session, the other is
parser drift, and they need opposite responses. The Go side maps them to
`crawler.ErrChallenged` and `crawler.ErrEmpty`.

## Parsing

Every field is read off an `aria-label`, never a CSS class — Allegro's class
names are hashed and churn, the accessibility labels don't
(`"899,00 zł aktualna cena"`, `"4,54 na 5, 13 ocen produktu"`).

Fill rates over 122 offers, which is what a healthy parser looks like:

| field | rate | | field | rate |
|---|---|---|---|---|
| `title` / `url` / `price` | 122/122 | | `price_with_delivery` | 95/122 |
| `product_id` / `offer_id` | 120/122 | | `rating` / `review_count` | 83/122 |
| `delivery` | 120/122 | | `bought_recently` | 67/122 |

The sparse ones are genuinely absent on cards for products with no reviews or
no delivery estimate — not parse misses. If `title`/`url`/`price` ever drop
below 100%, the selectors have broken.

`sponsored` comes out near 100%, which looks like a bug and isn't: Allegro
really does mark almost every search result as promoted.

## Relation to `scripts/allegro-crawl`

That script is the prototype this service grew from. Its README credits
`ENGINE=chrome` for a "122 offers" run and recommends `cloakbrowser login` when
blocked; both are misattributions — that run had a solved session, and 122 is
61+61. Its `new_context(storage_state=...)` session mechanism cannot work for
the reason in the table above.
