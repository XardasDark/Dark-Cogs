"""
translate.py – Lokalisierung von Item-, Titel-, Flügel- und Pet-Namen über shugo.gg

Die plaync-API liefert für die Global-/EU-Shard nur englische Namen. shugo.gg
pflegt eine eigene Übersetzungs-Datenbank und stellt sie als Bulk-Kataloge
bereit (die auch shugos eigene Charakterseite nutzt):

    Items/Flügel/Pets:  https://shugo.gg/data/i18n/<lang>/items/names.json
        { "<itemId>": "Deutscher Name",
          "wing:<id>": "Kromedes Flügel",
          "pet:<id>":  "Stämmiger Hamster", … }
    Titel:              https://shugo.gg/data/i18n/<lang>/titles.json
        { "titles": { "<id>": { "name": "…", "how": "…" } }, "statLabels": {…} }

Design:
  • Pro Sprache werden die beiden Kataloge EINMAL geladen und im Speicher
    gehalten (TTL ~7 Tage). Alle Lookups sind danach lokal und sofort – kein
    Request pro Item. Das ist deutlich leichter für shugo als Einzelabrufe.
  • Die /data/-Endpunkte verlangen Browser-typische Header (sonst 403).
  • Best effort: Lädt ein Katalog nicht, bleiben die englischen Namen stehen.
  • Arcana haben bei shugo (bewusst) keine deutsche Übersetzung und werden – wie
    auf shugo selbst – englisch angezeigt.

Hinweis: bewusste externe Abhängigkeit von shugo.gg. Bei Ausfall/Formatänderung
greift automatisch der englische Fallback.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from .providers.base import GameCharacter

log = logging.getLogger("red.dark-cogs.herdenprofil.translate")

_ITEMS_URL = "https://shugo.gg/data/i18n/{lang}/items/names.json"
_TITLES_URL = "https://shugo.gg/data/i18n/{lang}/titles.json"
_STATMETA_URL = "https://shugo.gg/data/i18n/{lang}/items/stat-meta.json"  # Stat-ID → lok. Label
_CATALOG_TTL = 7 * 24 * 3600  # eine Woche

# shugos /data/-Endpunkte antworten nur mit Browser-typischen Headern.
_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "de-DE,de;q=0.9",
    "Referer": "https://shugo.gg/",
    "X-Requested-With": "XMLHttpRequest",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
}


class ShugoTranslator:
    def __init__(self, http, store=None, *, locale: str = "de-DE") -> None:
        self.http = http
        self.lang = (locale.split("-")[0] or "de").lower()
        self._items: Optional[Dict[str, str]] = None
        self._titles: Optional[Dict[str, Any]] = None
        self._stats: Dict[str, str] = {}      # Stat-ID → lokalisiertes Label
        self._loaded_at: float = 0.0

    # ── Kataloge laden (lazy, gecacht) ────────────────────────────────────────
    async def _ensure_catalogs(self) -> None:
        if self._items is not None and (time.time() - self._loaded_at) < _CATALOG_TTL:
            return
        headers = dict(_HEADERS)
        headers["Referer"] = f"https://shugo.gg/{self.lang}/"  # steuert die Sprache
        try:
            items = await self.http.get_json(
                _ITEMS_URL.format(lang=self.lang), headers=headers, use_etag=False)
            titles = await self.http.get_json(
                _TITLES_URL.format(lang=self.lang), headers=headers, use_etag=False)
            self._items = items if isinstance(items, dict) else {}
            self._titles = (titles or {}).get("titles", {}) if isinstance(titles, dict) else {}
            try:
                meta = await self.http.get_json(
                    _STATMETA_URL.format(lang=self.lang), headers=headers, use_etag=False)
                stats = (meta or {}).get("stats", {}) if isinstance(meta, dict) else {}
                self._stats = {k: v.get("l", "") for k, v in stats.items() if isinstance(v, dict)}
            except Exception:  # noqa: BLE001 – Statnamen bleiben englisch
                self._stats = self._stats or {}
            self._loaded_at = time.time()
            log.info("shugo-Kataloge geladen (%s): %s Items, %s Titel, %s Stats",
                     self.lang, len(self._items), len(self._titles), len(self._stats))
        except Exception as exc:  # noqa: BLE001 – Fallback auf englische Namen
            log.warning("shugo-Kataloge konnten nicht geladen werden: %s", exc)
            if self._items is None:
                self._items = {}
                self._titles = {}

    # ── Einzel-Lookups ────────────────────────────────────────────────────────
    def _item(self, item_id: int) -> Optional[str]:
        return (self._items or {}).get(str(item_id))

    def _wing(self, wing_id: int) -> Optional[str]:
        return (self._items or {}).get(f"wing:{wing_id}")

    def _pet(self, pet_id: int) -> Optional[str]:
        return (self._items or {}).get(f"pet:{pet_id}")

    def _title(self, title_id: int) -> Optional[str]:
        entry = (self._titles or {}).get(str(title_id))
        if isinstance(entry, dict):
            return entry.get("name")
        return entry if isinstance(entry, str) else None

    async def title_name(self, title_id: int) -> Optional[str]:
        """Lokalisierter Titelname (lädt den Katalog bei Bedarf)."""
        await self._ensure_catalogs()
        return self._title(title_id)

    async def stat_label(self, stat_id: str) -> Optional[str]:
        """Lokalisierter Statname (z. B. 'AGI' → 'Präzision')."""
        await self._ensure_catalogs()
        return self._stats.get(stat_id)

    # ── öffentliche API ───────────────────────────────────────────────────────
    async def localize(self, char: GameCharacter) -> None:
        """Übersetzt Namen eines Charakters in-place (best effort).

        Reguläre Items, Titel, Flügel und Pet erhalten deutsche Namen; Arcana
        bleiben englisch (keine shugo-Übersetzung vorhanden)."""
        await self._ensure_catalogs()
        if not self._items and not self._titles:
            return  # Kataloge nicht verfügbar → englische Namen behalten

        for it in list(char.equipment) + list(char.arcana):
            if it.item_id:
                name = self._item(it.item_id)
                if name:
                    it.name = name
        for t in char.titles:
            if t.title_id:
                name = self._title(t.title_id)
                if name:
                    t.name = name
                    if t.displayed:
                        char.title = name
        if char.pet and char.pet.comp_id:
            name = self._pet(char.pet.comp_id)
            if name:
                char.pet.name = name
        if char.wings and char.wings.comp_id:
            name = self._wing(char.wings.comp_id)
            if name:
                char.wings.name = name
