"""Shared Webshare proxy parsing/loading; never print credentials."""
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

_PROXY_LINE_RE = re.compile(
    r"^\s*(?:\d+\s+)?(?P<host>[^:\s]+):(?P<port>\d+):(?P<user>[^:\s]+):(?P<pw>[^:\s]+)\s*$"
)

def parse_proxy_line(line: str) -> str | None:
    """Convert a Webshare "host:port:user:pass" line (optional leading index)
    into a "http://user:pass@host:port" URL. Returns None for blank/bad lines."""
    m = _PROXY_LINE_RE.match(line or "")
    if not m:
        return None
    return f"http://{m['user']}:{m['pw']}@{m['host']}:{m['port']}"


def load_proxies(path: str) -> list[str]:
    """Load a Webshare-style proxy list file into proxy URLs, skipping bad
    lines. Missing/unreadable file -> empty list (crawl proceeds direct)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        url = parse_proxy_line(line)
        if url:
            out.append(url)
    return out


WEBSHARE_API_URL = "https://proxy.webshare.io/api/v2/proxy/list/?mode=direct&page=1&page_size=100"


def webshare_proxies_from_json(data: dict[str, Any]) -> list[str]:
    """Parse a Webshare `/api/v2/proxy/list/` JSON response into proxy URLs,
    skipping entries flagged invalid or missing any field. Pure/testable."""
    out: list[str] = []
    for r in data.get("results", []) or []:
        if r.get("valid") is False:
            continue
        host = r.get("proxy_address")
        port = r.get("port")
        user = r.get("username")
        pw = r.get("password")
        if host and port and user and pw:
            out.append(f"http://{user}:{pw}@{host}:{port}")
    return out


def fetch_webshare_proxies(api_key: str, url: str = WEBSHARE_API_URL, timeout: int = 20) -> list[str]:
    """Fetch the proxy pool from the Webshare API using an API key. Network
    failure -> empty list (caller falls back to file/single/direct)."""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, headers={"Authorization": f"Token {api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"(webshare api error: {str(e)[:120]})", file=sys.stderr)
        return []
    return webshare_proxies_from_json(data)


def build_proxy(proxy_url: str) -> dict[str, Any]:
    """Build a Playwright/Camoufox proxy dict from a proxy URL.

    Firefox ignores credentials embedded in the server URL, so any user:pass
    must be split out into separate username/password fields. Webshare-style
    endpoints (http://user:pass@p.webshare.io:80 or socks5://...) are supported;
    a bare host:port is assumed to be an HTTP proxy.
    """
    if "://" not in proxy_url:
        proxy_url = "http://" + proxy_url
    parsed = urlparse(proxy_url)
    server = f"{parsed.scheme}://{parsed.hostname}"
    if parsed.port:
        server += f":{parsed.port}"
    proxy: dict[str, Any] = {"server": server}
    if parsed.username:
        proxy["username"] = unquote(parsed.username)
    if parsed.password:
        proxy["password"] = unquote(parsed.password)
    return proxy


