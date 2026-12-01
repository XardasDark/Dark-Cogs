"""
http.py – Rate-limited HTTP-Client für Provider

Schützt vor temporären Sperren der Spiel-APIs:

  • Pro Host eine harte Mindestpause zwischen Requests (HOST_MIN_INTERVAL),
    serialisiert über einen asyncio.Lock – egal wie viele Provider/Tasks
    gleichzeitig anfragen, es verlässt nie mehr als 1 Request/HOST_MIN_INTERVAL
    denselben Host.
  • Respektiert den `Retry-After`-Header bei 429.
  • Exponentielles Backoff mit Jitter bei 429/500/502/503/504.
  • Bedingte Anfragen via ETag (If-None-Match): bei 304 wird der letzte
    JSON-Body aus einem kleinen In-Memory-Cache zurückgegeben – spart Quota.

Der Client hält eine einzige aiohttp.ClientSession; `close()` im cog_unload.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

import aiohttp

from . import constants as C

log = logging.getLogger("red.dark-cogs.herdenprofil.http")

# Ein unauffälliger Browser-nahen User-Agent; die plaync-Endpoints erwarten
# Standard-Header. Kein Spoofing von Auth – nur ein höflicher UA.
_USER_AGENT = (
    "Mozilla/5.0 (compatible; Herdenprofil/0.1; +https://github.com/XardasDark/Dark-Cogs)"
)


class RateLimitError(Exception):
    """Wird geworfen, wenn nach allen Retries weiterhin gedrosselt wird."""

    def __init__(self, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.retry_after = retry_after


class HttpClient:
    """Geteilter, rate-limiter aiohttp-Client für alle Provider."""

    def __init__(self) -> None:
        self._session: Optional[aiohttp.ClientSession] = None
        # Pro Host: Lock (serialisiert) + Zeitpunkt des letzten Requests.
        self._host_locks: Dict[str, asyncio.Lock] = {}
        self._host_last: Dict[str, float] = {}
        # ETag-Cache: url -> (etag, geparster JSON-Body)
        self._etag_cache: Dict[str, Any] = {}

    # ── Lebenszyklus ─────────────────────────────────────────────────────────
    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=C.HTTP_TIMEOUT)
            self._session = aiohttp.ClientSession(
                timeout=timeout, headers={"User-Agent": _USER_AGENT}
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    # ── Drossel ──────────────────────────────────────────────────────────────
    def _lock_for(self, host: str) -> asyncio.Lock:
        lock = self._host_locks.get(host)
        if lock is None:
            lock = asyncio.Lock()
            self._host_locks[host] = lock
        return lock

    async def _throttle(self, host: str) -> None:
        """Wartet, bis seit dem letzten Request an diesen Host genug Zeit verging."""
        last = self._host_last.get(host, 0.0)
        wait = (last + C.HOST_MIN_INTERVAL) - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._host_last[host] = time.monotonic()

    # ── Anfrage ──────────────────────────────────────────────────────────────
    async def get_json(
        self,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        use_etag: bool = True,
    ) -> Any:
        """GET → geparstes JSON. Drosselt, respektiert Retry-After, backoff.

        Wirft RateLimitError nach erschöpften Retries, aiohttp-Fehler bei Netz-
        problemen, ValueError bei Nicht-2xx (außer 304).
        """
        session = await self._ensure_session()
        host = urlsplit(url).netloc
        cache_key = _cache_key(url, params)

        req_headers: Dict[str, str] = dict(headers or {})
        if use_etag and cache_key in self._etag_cache:
            etag, _body = self._etag_cache[cache_key]
            if etag:
                req_headers["If-None-Match"] = etag

        attempt = 0
        while True:
            # Serialisiert pro Host + hält die Mindestpause ein.
            async with self._lock_for(host):
                await self._throttle(host)
                async with session.get(url, params=params, headers=req_headers) as resp:
                    status = resp.status

                    if status == 304 and cache_key in self._etag_cache:
                        return self._etag_cache[cache_key][1]

                    if status == 429 or status in (500, 502, 503, 504):
                        retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                        attempt += 1
                        if attempt > C.MAX_RETRIES:
                            raise RateLimitError(
                                f"{host} drosselt weiterhin (HTTP {status}) nach "
                                f"{C.MAX_RETRIES} Versuchen.",
                                retry_after=retry_after,
                            )
                        delay = retry_after if retry_after is not None else _backoff(attempt)
                        log.warning(
                            "HTTP %s von %s – Versuch %s/%s, warte %.1fs",
                            status, host, attempt, C.MAX_RETRIES, delay,
                        )
                        # außerhalb des Locks schlafen, damit andere Hosts weiterlaufen
                        sleep_for = delay
                    else:
                        if status >= 400:
                            text = await resp.text()
                            raise ValueError(
                                f"HTTP {status} von {url}: {text[:200]}"
                            )
                        data = await resp.json(content_type=None)
                        etag = resp.headers.get("ETag")
                        if use_etag and etag:
                            self._etag_cache[cache_key] = (etag, data)
                        return data

            # Retry-Pfad: Lock freigegeben, dann backoff schlafen.
            await asyncio.sleep(sleep_for)

    async def get_text(
        self, url: str, *, params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[str]:
        """GET → Text (z. B. HTML). Gedrosselt wie get_json, Backoff bei 429/5xx.

        Gibt None bei 404/anderen 4xx zurück (statt zu werfen), damit die
        Lokalisierung einzelne fehlende Seiten einfach überspringen kann.
        """
        session = await self._ensure_session()
        host = urlsplit(url).netloc
        req_headers = dict(headers or {})
        attempt = 0
        while True:
            async with self._lock_for(host):
                await self._throttle(host)
                async with session.get(url, params=params, headers=req_headers) as resp:
                    status = resp.status
                    if status == 429 or status in (500, 502, 503, 504):
                        retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                        attempt += 1
                        if attempt > C.MAX_RETRIES:
                            raise RateLimitError(
                                f"{host} drosselt weiterhin (HTTP {status}).",
                                retry_after=retry_after,
                            )
                        sleep_for = retry_after if retry_after is not None else _backoff(attempt)
                    elif status >= 400:
                        return None
                    else:
                        return await resp.text()
            await asyncio.sleep(sleep_for)

    async def get_bytes(self, url: str) -> Optional[bytes]:
        """GET → rohe Bytes (z. B. Icons/Portraits). Gedrosselt pro Host.

        Gibt None bei 4xx zurück. Für Bilder genügt ein einfacher Versuch ohne
        aufwändiges Backoff – fehlende Icons sind unkritisch."""
        session = await self._ensure_session()
        host = urlsplit(url).netloc
        async with self._lock_for(host):
            await self._throttle(host)
            async with session.get(url) as resp:
                if resp.status == 200:
                    return await resp.read()
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Helfer
# ─────────────────────────────────────────────────────────────────────────────
def _cache_key(url: str, params: Optional[Dict[str, Any]]) -> str:
    if not params:
        return url
    parts = "&".join(f"{k}={params[k]}" for k in sorted(params))
    return f"{url}?{parts}"


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _backoff(attempt: int) -> float:
    """Exponentielles Backoff mit Jitter: ~1s, 2s, 4s … + bis zu 1s Jitter."""
    base = min(2.0 ** (attempt - 1), 30.0)
    return base + random.random()
