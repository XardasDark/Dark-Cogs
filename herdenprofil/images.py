"""
images.py – Bild-Cache für die Charakterkarte

Lädt Portraits und Item-/Arcana-/Pet-/Flügel-Icons genau EINMAL herunter und
legt sie auf der Platte (Cog-Datenverzeichnis) sowie im Speicher ab. Beim
Rendern werden die Bilder aus dem Cache geholt – kein erneuter Download pro
Karte. Das entlastet die Spiel-CDN und macht das Rendern schnell.

Icons sind unveränderlich (gleiche URL → gleiches Bild), daher ist ein
dauerhafter Cache ohne Verfallszeit korrekt.
"""

from __future__ import annotations

import hashlib
import logging
import os
from typing import Dict, Iterable, Optional

log = logging.getLogger("red.dark-cogs.herdenprofil.images")


class ImageCache:
    def __init__(self, http, cache_dir) -> None:
        self.http = http
        self.dir = str(cache_dir)
        try:
            os.makedirs(self.dir, exist_ok=True)
        except OSError:
            pass
        self._mem: Dict[str, bytes] = {}

    def _path(self, url: str) -> str:
        return os.path.join(self.dir, hashlib.sha1(url.encode("utf-8")).hexdigest())

    async def fetch(self, url: str) -> Optional[bytes]:
        if not url:
            return None
        if url in self._mem:
            return self._mem[url]
        path = self._path(url)
        try:
            if os.path.isfile(path):
                with open(path, "rb") as fp:
                    data = fp.read()
                if data:
                    self._mem[url] = data
                    return data
        except OSError:
            pass
        try:
            data = await self.http.get_bytes(url)
        except Exception as exc:  # noqa: BLE001 – fehlende Icons sind unkritisch
            log.debug("Icon-Download fehlgeschlagen (%s): %s", url, exc)
            data = None
        if data:
            try:
                with open(path, "wb") as fp:
                    fp.write(data)
            except OSError:
                pass
            self._mem[url] = data
        return data

    async def fetch_many(self, urls: Iterable[str]) -> Dict[str, bytes]:
        """Lädt mehrere URLs (deduped) und gibt {url: bytes} zurück."""
        out: Dict[str, bytes] = {}
        seen = set()
        for url in urls:
            if not url or url in seen:
                continue
            seen.add(url)
            data = await self.fetch(url)
            if data:
                out[url] = data
        return out
