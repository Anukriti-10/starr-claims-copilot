"""Download claim files from URLs safely (size cap, retries, no internal addresses)."""
from __future__ import annotations

import ipaddress
import socket
import time
from urllib.parse import urlparse

import httpx

from app.config import settings


class FetchError(Exception):
    pass


def _check_url(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise FetchError(f"unsupported URL: {url}")
    if settings.allow_private_urls:
        return
    # SSRF guard: refuse URLs that point inside our network (metadata service, localhost...)
    for info in socket.getaddrinfo(u.hostname, None):
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise FetchError(f"refusing internal address for {u.hostname}")


def _check_request(request: httpx.Request) -> None:
    _check_url(str(request.url))      # runs for every redirect too, so a public URL cannot bounce us inside


def download(url: str, attempts: int = 3) -> tuple[bytes, str]:
    _check_url(url)
    limit = settings.max_file_mb * 1024 * 1024
    last = None
    for i in range(attempts):
        try:
            with httpx.Client(timeout=30, follow_redirects=True, event_hooks={"request": [_check_request]}) as http, \
                    http.stream("GET", url) as r:
                r.raise_for_status()
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > limit:
                        raise FetchError(f"file larger than {settings.max_file_mb} MB")
                name = urlparse(str(r.url)).path.rsplit("/", 1)[-1] or "file"
                return bytes(buf), name
        except (httpx.HTTPError, FetchError) as exc:
            last = exc
            if isinstance(exc, FetchError):
                raise
            time.sleep(1.5 * (i + 1))
    raise FetchError(f"download failed for {url}: {last}")
