"""
aion2.py – Provider für Aion 2 (Global, Region EU)

Datenquelle: die inoffiziellen plaync-Endpoints, die NCSofts eigene
Charakterseite nutzt. Alle Feldnamen wurden gegen echte Live-Antworten
verifiziert (nicht geraten).

Endpoints (Region EU = Global-Shard "eu"):
  Server-Liste  GET aion2.plaync.com/<locale>/api/gameinfo/servers
                    ?region=eu&localeInfo=<locale>
                    → {serverList:[{raceId, serverId, serverName, serverShortName}]}
  Suche         GET api-search.plaync.com/aion2global/search/v2/character
                    ?keyword=&region=eu&localeInfo=&raceId=(1|2)&serverId=&page=&size=
                    → {list:[{characterId, name(<strong>…), race, pcId, level,
                              serverId, serverName, profileImageUrl, region}],
                       pagination:{…}}
  Info          GET aion2.plaync.com/api/character/info
                    ?region=eu&localeInfo=&serverId=&characterId=
                    → {profile:{…}, stat:{statList}, title:{titleList},
                       ranking, daevanion}
  Equipment     GET aion2.plaync.com/api/character/equipment?…(wie info)
                    → {equipment:{equipmentList, skinList},
                       petwing:{pet, wing, wingSkin}, skill:{skillList}}

Robustheit: Jeder Zugriff ist defensiv (fehlende Felder → Defaults), die
Rohantworten landen in GameCharacter.raw. Ändert NCSoft die Struktur, bricht
die Karte nicht – sie zeigt dann unvollständige Daten.

Grenzen der API (ehrlich dokumentiert):
  • Kein Gear-Score / Item-Level im Payload → item_level bleibt 0.
  • Es ist NICHT erkennbar, welche Stat-Titel ausgerüstet sind; nur der
    angezeigte Titel (profile.titleName) ist verlässlich.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from .base import BaseProvider, CharacterRef, Companion, EquipItem, GameCharacter, TitleEntry

_STRONG_RE = re.compile(r"</?strong>", re.IGNORECASE)

_SEARCH_URL = "https://api-search.plaync.com/aion2global/search/v2/character"
_ORIGIN = "https://aion2.plaync.com"
_PORTRAIT_ORIGIN = "https://profileimg.plaync.com"

# Arcana-Slots beginnen ab dieser Position.
_ARCANA_SLOT_MIN = 41

# raceId → Fraktion (Anzeige)
_FACTIONS = {1: "Elyos", 2: "Asmodier"}

# Server-Liste wird gecacht (ändert sich selten).
_SERVER_TTL = 24 * 3600


class Aion2Provider(BaseProvider):
    key = "aion2"
    name = "Aion 2"
    needs_server = True
    needs_faction = False  # Fraktion ergibt sich aus dem Server
    supports_verification = True  # Besitz-Nachweis über den angezeigten Titel

    def __init__(self, http, *, region: str = "eu", locale: str = "de-DE") -> None:
        super().__init__(http)
        self.region = region
        self.locale = locale
        self._servers: List[Dict[str, Any]] = []
        self._servers_at: float = 0.0
        self._classes: Dict[str, str] = {}   # engl. Slug → lokalisierter Name
        self._classes_at: float = 0.0

    # ── Hilfen ───────────────────────────────────────────────────────────────
    @property
    def _locale_path(self) -> str:
        return "/" + self.locale.lower()

    def _common_params(self) -> Dict[str, str]:
        return {"region": self.region, "localeInfo": self.locale}

    # ── Server-Liste (Name ↔ ID, Fraktion) ───────────────────────────────────
    async def _server_list(self) -> List[Dict[str, Any]]:
        if self._servers and (time.time() - self._servers_at) < _SERVER_TTL:
            return self._servers
        url = f"{_ORIGIN}{self._locale_path}/api/gameinfo/servers"
        data = await self.http.get_json(url, params=self._common_params())
        self._servers = (data or {}).get("serverList", []) or []
        self._servers_at = time.time()
        return self._servers

    async def servers(self, *, region: str = "eu") -> List[str]:
        return [s.get("serverName", "") for s in await self._server_list() if s.get("serverName")]

    async def item_detail(self, ref: CharacterRef, item_id: int, enchant: int,
                          slot_pos: int) -> Dict[str, Any]:
        """Volldetails eines ausgerüsteten Items (Basis-/Zusatzwerte, Zusatz-
        Skills, Mana-/Seelensteine, Götterstein, Set). Statnamen bleiben englisch
        und werden erst bei der Anzeige lokalisiert."""
        params = dict(self._common_params())
        params.update({
            "serverId": ref.server_id or "", "characterId": ref.char_id,
            "id": str(item_id), "enchantLevel": str(enchant), "slotPos": str(slot_pos),
        })
        d = await self.http.get_json(f"{_ORIGIN}/api/character/equipment/item", params=params)
        d = d or {}

        def _stat(s):
            return {"id": s.get("id", ""), "name": s.get("name", ""),
                    "value": str(s.get("value", "")), "extra": str(s.get("extra", "") or "")}

        god = d.get("godStoneStat") or []
        god0 = god[0] if god else None
        set_block = d.get("set") or None
        return {
            "name": d.get("name", ""),
            "grade": d.get("grade", ""),
            "grade_name": d.get("gradeName", ""),
            "category": d.get("categoryName", ""),
            "level": _int(d.get("level")),
            "enchant": _int(d.get("enchantLevel")),
            "icon": d.get("icon", ""),
            "soul_bind": str(d.get("soulBindRate", "") or ""),
            "main_stats": [_stat(s) for s in d.get("mainStats", []) or []],
            "sub_stats": [_stat(s) for s in d.get("subStats", []) or []],
            "sub_skills": [{"name": s.get("name", ""), "level": _int(s.get("level")),
                            "icon": s.get("icon", "")} for s in d.get("subSkills", []) or []],
            "stones": [{"id": s.get("id", ""), "name": s.get("name", ""),
                        "value": str(s.get("value", "")), "grade": s.get("grade", ""),
                        "icon": s.get("icon", "")} for s in d.get("magicStoneStat", []) or []],
            "god_stone": ({"name": god0.get("name", ""), "desc": god0.get("desc", ""),
                           "icon": god0.get("icon", "")} if god0 else None),
            "set": ({"name": set_block.get("name", ""),
                     "count": _int(set_block.get("equippedCount"))} if set_block else None),
        }

    def profile_url(self, char: GameCharacter, *, locale: str = "de-DE") -> Optional[str]:
        """shugo.gg-Charakterseite, z. B.
        https://shugo.gg/de/character/global/eu-azphel/XardasDark"""
        server = (char.server or "").lower().replace(" ", "")
        name = char.name or ""
        if not (server and name):
            return None
        lang = (locale.split("-")[0] or "de").lower()
        return (f"https://shugo.gg/{lang}/character/global/"
                f"{self.region}-{server}/{urllib.parse.quote(name)}")

    async def current_title_id(self, ref: CharacterRef) -> Optional[int]:
        """Liest die aktuell angezeigte Titel-ID FRISCH (use_etag=False)."""
        params = dict(self._common_params())
        params.update({"serverId": ref.server_id or "", "characterId": ref.char_id})
        info = await self.http.get_json(
            f"{_ORIGIN}/api/character/info", params=params, use_etag=False)
        tid = ((info or {}).get("profile", {}) or {}).get("titleId")
        return _int(tid) if tid is not None else None

    async def equipped_title_ids(self, ref: CharacterRef) -> set:
        """FRISCHER Satz ALLER ausgerüsteten Titel-IDs: angezeigter Titel
        (profile.titleId) + die Stat-Titel (title.titleList). Für den Besitz-
        Nachweis über 'hat sich ein Titel geändert?'."""
        params = dict(self._common_params())
        params.update({"serverId": ref.server_id or "", "characterId": ref.char_id})
        info = await self.http.get_json(
            f"{_ORIGIN}/api/character/info", params=params, use_etag=False)
        ids = set()
        tid = _int(((info or {}).get("profile", {}) or {}).get("titleId"))
        if tid:
            ids.add(tid)
        for t in (info or {}).get("title", {}).get("titleList", []) or []:
            i = _int(t.get("id"))
            if i:
                ids.add(i)
        return ids

    # ── Klassen-Katalog (engl. Anzeigetext → lokalisierter Name) ──────────────
    async def _class_map(self) -> Dict[str, str]:
        """Der Charakter-Endpoint liefert den Klassennamen als englischen
        Anzeigetext (`className`, z. B. „Spiritmaster"). Der Klassen-Katalog
        hat je Sprache ein `text`-Feld, verknüpft über den stabilen Slug `name`
        (z. B. „Elementalist"). Für die Lokalisierung komponieren wir
        text_en → text_<locale>: einmal den englischen, einmal den Ziel-Katalog.
        Bei Ziel-Sprache Englisch entfällt das (Identität)."""
        if self._classes and (time.time() - self._classes_at) < _SERVER_TTL:
            return self._classes
        if self.locale.lower().startswith("en"):
            self._classes = {}
            self._classes_at = time.time()
            return self._classes
        try:
            en = await self._fetch_classes("en-us")
            loc = await self._fetch_classes(self.locale.lower())
            # slug → text_en  und slug → text_locale  ⇒  text_en → text_locale
            self._classes = {
                text_en: loc.get(slug, text_en)
                for slug, text_en in en.items() if text_en
            }
            self._classes_at = time.time()
        except Exception:  # noqa: BLE001 – Lokalisierung ist best effort
            pass
        return self._classes

    async def _fetch_classes(self, locale_path: str) -> Dict[str, str]:
        url = f"{_ORIGIN}/{locale_path}/api/gameinfo/classes"
        data = await self.http.get_json(url, params={"region": self.region, "localeInfo": locale_path})
        return {
            c.get("name", ""): c.get("text", "")
            for c in (data or {}).get("classList", []) or [] if c.get("name")
        }

    async def _resolve_server(self, server: str) -> Optional[Dict[str, Any]]:
        """Findet einen Server per Name oder Kürzel (case-insensitive)."""
        wanted = server.strip().lower()
        for s in await self._server_list():
            if s.get("serverName", "").lower() == wanted or s.get("serverShortName", "").lower() == wanted:
                return s
        # Teiltreffer als Fallback
        for s in await self._server_list():
            if wanted and wanted in s.get("serverName", "").lower():
                return s
        return None

    # ── Suche ────────────────────────────────────────────────────────────────
    async def search(
        self, name: str, server: str, *, faction: str = "", region: str = "eu"
    ) -> List[CharacterRef]:
        srv = await self._resolve_server(server)
        if srv is None:
            raise ValueError(f"Server „{server}“ nicht gefunden (Region {self.region}).")

        params = dict(self._common_params())
        params.update({
            "keyword": name,
            "raceId": str(srv.get("raceId", 0)),
            "serverId": str(srv.get("serverId", 0)),
            "page": "1",
            "size": "20",
        })
        data = await self.http.get_json(_SEARCH_URL, params=params)
        results: List[CharacterRef] = []
        for item in (data or {}).get("list", []) or []:
            cid = item.get("characterId") or ""
            # Suche liefert die ID bereits URL-kodiert (…%3D); einmal dekodieren,
            # damit sie bei Folge-Requests nicht doppelt kodiert wird.
            cid = urllib.parse.unquote(cid)
            if not cid:
                continue
            results.append(CharacterRef(
                provider=self.key,
                char_id=cid,
                server=item.get("serverName", srv.get("serverName", "")),
                server_id=str(item.get("serverId", srv.get("serverId", ""))),
                region=self.region,
            ))
        return results

    # ── Vollständiger Snapshot ────────────────────────────────────────────────
    async def fetch(self, ref: CharacterRef) -> GameCharacter:
        params = dict(self._common_params())
        params.update({"serverId": ref.server_id or "", "characterId": ref.char_id})

        info = await self.http.get_json(f"{_ORIGIN}/api/character/info", params=params)
        equip = await self.http.get_json(f"{_ORIGIN}/api/character/equipment", params=params)

        profile = (info or {}).get("profile", {}) or {}
        char = GameCharacter(ref=ref)
        char.name = profile.get("characterName", "")
        char.level = _int(profile.get("characterLevel"))
        # Klassenname lokalisieren (Katalog), sonst englischer Slug.
        class_slug = profile.get("className", "")
        class_map = await self._class_map()
        char.char_class = class_map.get(class_slug, class_slug)
        # Klassen-Icon (shugo hostet sie unter dem engl. Klassennamen).
        if class_slug:
            char.extra["class_icon"] = (
                f"https://shugo.gg/images/classes/{class_slug.lower().replace(' ', '')}.png")
        char.combat_power = _int(profile.get("combatPower"))
        char.faction = _FACTIONS.get(_int(profile.get("raceId")), profile.get("raceName", ""))
        char.server = profile.get("serverName", ref.server)
        char.region = self.region
        char.guild = profile.get("regionName", "")  # NC legt die Legion unter regionName ab
        char.portrait_url = _portrait(profile.get("profileImage", ""))
        char.title = profile.get("titleName", "")

        # Angezeigter Titel (profile.titleName) + die ausgerüsteten Stat-Titel.
        # title.titleList enthält GENAU die ausgerüsteten Stat-Titel (je einer
        # pro Kategorie Attack/Defense/Etc), nicht den gesamten Katalog.
        if char.title:
            char.titles.append(TitleEntry(
                name=char.title,
                title_id=_int(profile.get("titleId")),
                grade=profile.get("titleGrade", ""),
                equipped=True,
                displayed=True,
            ))
        for t in (info or {}).get("title", {}).get("titleList", []) or []:
            char.titles.append(TitleEntry(
                name=t.get("name", ""),
                title_id=_int(t.get("id")),
                grade=t.get("grade", ""),
                equipped=True,
                displayed=False,
                category=t.get("equipCategory", ""),
                stats=[s.get("desc", "") for s in (t.get("equipStatList") or []) if s.get("desc")],
            ))

        # Gear Score / iStufe steht als Stat-Eintrag type=="ItemLevel" in der
        # statList (am Ende der Liste). Genau diese Zahl zeigt auch shugo an.
        stat_list = (info or {}).get("stat", {}).get("statList", []) or []
        for s in stat_list:
            if s.get("type") == "ItemLevel":
                char.item_level = _int(s.get("value"))
                break
        char.extra["stats"] = stat_list
        char.extra["owned_titles"] = (info or {}).get("title", {}).get("ownedCount", 0)

        # Ausrüstung + Arcana
        equipment_block = (equip or {}).get("equipment", {}) or {}
        for it in equipment_block.get("equipmentList", []) or []:
            slot = EquipItem(
                slot=it.get("slotPosName", ""),
                slot_pos=_int(it.get("slotPos")),
                name=it.get("name", ""),
                item_id=_int(it.get("id")),
                grade=it.get("grade", ""),
                enchant=_int(it.get("enchantLevel")),
                exceed=_int(it.get("exceedLevel")),
                icon=it.get("icon", ""),
            )
            if slot.slot_pos >= _ARCANA_SLOT_MIN:
                char.arcana.append(slot)
            else:
                char.equipment.append(slot)
        char.equipment.sort(key=lambda e: e.slot_pos)
        char.arcana.sort(key=lambda e: e.slot_pos)

        # Pet & Flügel
        petwing = (equip or {}).get("petwing", {}) or {}
        pet = petwing.get("pet") or {}
        if pet.get("name"):
            char.pet = Companion(
                name=pet.get("name", ""),
                comp_id=_int(pet.get("id")),
                level=_int(pet.get("level")),
                icon=pet.get("icon", ""),
            )
        wing = petwing.get("wing") or {}
        if wing.get("name"):
            char.wings = Companion(
                name=wing.get("name", ""),
                comp_id=_int(wing.get("id")),
                grade=wing.get("grade", "") or "",
                enchant=_int(wing.get("enchantLevel")),
                icon=wing.get("icon", "") or "",
            )

        char.raw = {"info": info, "equipment": equip}
        char.fetched_at = time.time()
        return char


# ─────────────────────────────────────────────────────────────────────────────
# Helfer
# ─────────────────────────────────────────────────────────────────────────────
def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _strip_tags(text: str) -> str:
    return _STRONG_RE.sub("", text or "").strip()


def _portrait(url: str) -> str:
    if not url:
        return ""
    if url.startswith("http"):
        return url
    return _PORTRAIT_ORIGIN + url
