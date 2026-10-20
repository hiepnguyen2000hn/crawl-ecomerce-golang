# Unlike every other service here, this image is Debian-based and heavy
# (~1.5GB). That is forced, not a preference:
#
#   * Allegro is behind DataDome, which serves a 1.5KB challenge shell to any
#     plain HTTP client -- so there is no "just fetch the HTML" path and a real
#     browser is required.
#   * The browser must be real Google Chrome (Playwright `channel="chrome"`),
#     which has no Alpine/musl build.
#   * It must run HEADED. Measured on 2026-10-20 with a valid session, same
#     profile and same IP: headed passes, headless gets the challenge. Hence
#     xvfb for a virtual display.
#
# See README.md in this directory for the measurements behind each of those.

FROM golang:1.25-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -o /out/allegro-service ./cmd/allegro-service

FROM debian:bookworm-slim

# xvfb is not optional here -- see the header comment.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg xvfb python3 python3-pip python3-venv \
    && rm -rf /var/lib/apt/lists/*

# Google Chrome from Google's own repo. The Chromium that Playwright bundles is
# not the same browser and `channel="chrome"` will not find it.
RUN curl -fsSL https://dl.google.com/linux/linux_signing_key.pub \
        | gpg --dearmor -o /usr/share/keyrings/google-chrome.gpg \
    && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/google-chrome.gpg] http://dl.google.com/linux/chrome/deb/ stable main" \
        > /etc/apt/sources.list.d/google-chrome.list \
    && apt-get update && apt-get install -y --no-install-recommends google-chrome-stable \
    && rm -rf /var/lib/apt/lists/*

ENV VENV=/opt/venv
RUN python3 -m venv $VENV && $VENV/bin/pip install --no-cache-dir playwright==1.64.0

WORKDIR /app
COPY --from=build /out/allegro-service /usr/local/bin/allegro-service
COPY cmd/allegro-service/crawler /app/crawler
COPY cmd/allegro-service/etc /etc/allegro-service

# The solved profile is mounted here at runtime, never baked in: it is mutable
# state, it is per-deployment, and committing a session to an image would share
# one identity across every pull of it.
VOLUME /var/lib/allegro/profile

ENV ALLEGRO_PYTHON=$VENV/bin/python
CMD ["allegro-service", "-f", "/etc/allegro-service/allegro.docker.yaml"]
