# Allegro: DataDome diagnostic run — 2026-12-31

## Outcome

Three distinct configured proxies were verified using an IP check in the same browser/proxy. All three subsequently showed the slider-success class, received HTTP 200 from the challenge check endpoint, and then received HTTP 403 from the protected listing and a hard-block response page. Each returned zero products. Widget completion was not site-access success.

| Browser | Verified egress IP | Browser timezone | Language | Drag ms | Y offset px | Final result |
|---|---|---|---|---|---|---|
| 1 | 168.199.166.201 | Asia/Tokyo | ja-JP | [1276] | [-6, 0] | 403 + hard-block |
| 2 | 45.39.75.98 | Asia/Singapore | en-SG | [1707] | [-6, 0] | 403 + hard-block |
| 3 | 92.113.231.174 | Asia/Singapore | en-SG | [1246] | [0, 7] | 403 + hard-block |

## What the official documentation establishes

- [Threat detection](https://docs.datadome.co/docs/threat-detection): decisions combine signature, behavioral and reputational detection; proxy IP reputation and browser/HTTP consistency are among the categories. Public descriptions do not identify the model/rule that rejected this test.
- [Response types](https://docs.datadome.co/docs/rule-responses): CAPTCHA, Device Check and Block are separate responses.
- [Device Check](https://docs.datadome.co/docs/device-check): an automatic client/device check may precede a challenge or blocking decision, without user interaction.
- [Observable response-page events](https://docs.datadome.co/docs/response-page-custom-javascript): slider completion does not confirm the final acceptance decision. Final outcome requires checking subsequent protected requests.

## Findings specific to the current source

- The same three proxy egress IPs were confirmed. GeoIP produced Tokyo/Japanese for one proxy and Singapore/English for the other two in this run. Platform was Linux x86_64 for all three.
- Native mouse-event traces confirm that the start and end height matched. The small vertical arcs came from the active Camoufox movement; this is an observation, not evidence that the arc triggered detection.
- Current challenges supplied a DOM target slider. Logs reported no separate background/piece image pair, so the new PuzzleCaptchaSolver branch was not exercised on the live site in this run. Its image and integration unit tests do not establish a live CAPTCHA pass rate.
- HTTP 200 from /captcha/check was insufficient: the following protected listing returned HTTP 403. This is why the crawler correctly returned blocked / zero products.
- No evidence isolates the rejection to kernel, drag speed, proxy reputation, or a specific fingerprint field. DataDome/Allegro operator-side detection logs would be required to attribute the exact cause.

## Reproduce and inspect

Run from the repository root with a working desktop display and WEBSHARE_API_KEY in process environment or root .env:

```bash
DISPLAY=:0 scripts/camoufox-yolo-captcha/.venv/bin/python \
  scripts/proxy-test/allegro_datadome_diagnostic.py \
  --keyword laptop --output-dir /tmp/allegro-datadome-next
```

The tool retains the three visible browsers after the run. It records response status/path without query strings, passive widget states, and pointer coordinates. It does not record cookie values, proxy passwords, request payloads or challenge token values.

Artifacts for this run: `/tmp/allegro-datadome-current/diagnostic-summary.json`, `drag-paths.png`, browser-N JSONL timelines, logs and screenshots.

Note: the initial diagnostic observer recorded the presence of the analytics completion attribute, which could be present before dragging. The conclusions above rely on the post-drag slider-success transition and subsequent network response, not attribute presence alone.

## Manual comparison on the same proxy

The manual run used the same proxy egress 168.199.166.201, Linux x86_64, Asia/Tokyo and ja-JP. Its first slider drag held the button for 1,625 ms with 64 mousemove events, 223 px horizontal travel and 12 px vertical displacement. The automatic baseline held for 557 ms with 21 mousemove events, 222 px horizontal travel and zero endpoint vertical displacement (a small -6 px arc in between).

Both runs reached slider-success. The automatic baseline then received listing HTTP 403 and hard-block. The manual run instead received listing HTTP 429, loaded allegrocaptcha.com plus reCAPTCHA Enterprise anchor/bframe, and later reached listing HTTP 200. A final screenshot confirms the laptop listing with its cookie-consent dialog.

The manual interaction included actions beyond the first slider, so the later HTTP 200 cannot be attributed solely to the mouse trajectory or duration. This comparison demonstrates that the current proxy/browser environment can reach the site in a manually operated session. It does not identify the exact internal detection rule, nor establish that copying a particular drag will work.

Current crawler coverage: the DataDome slider flow is present; the additional Allegro/reCAPTCHA challenge observed after HTTP 429 is not implemented. This needs explicit classification and user handoff rather than reporting a successful crawl or misclassifying every challenge as the same slider.

Artifacts: `/tmp/allegro-datadome-manual/manual-vs-auto.png`, `comparison.json`, the browser-1 JSONL timeline and final screenshot.

## Continued manual interaction on fresh IP 154.12.133.169

The native automated drag held the button for 297 ms (17 mousemove events), moved 222 px horizontally, and reached slider-success. The challenge check returned HTTP 200. A listing request later failed with NS_ERROR_ABORT; no successful listing response was recorded for the automatic attempt.

The user then clicked Retry in the same live browser, producing a new challenge. The subsequent manual drag held for 607 ms (21 mousemove events), moved 315 px horizontally and 4 px vertically, and reached slider-success. The check returned HTTP 200, followed by listing HTTP 308 then HTTP 200 and a populated page. No additional reCAPTCHA document was observed in this continued interaction.

The comparison therefore includes a retry, new challenge, elapsed time and changed session state. It does not isolate a missing mouse/pointer event as the cause. Existing logs captured mouse events only; pointer events, message shapes, request-start IDs and frame navigation were added to the diagnostic utility for a later controlled comparison. Message payload values and request bodies remain excluded.
