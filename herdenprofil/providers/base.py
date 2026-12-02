"""
base.py – Provider-Framework

Definiert das *spielunabhängige* Charakter-Schema (dataclasses), auf das jeder
Provider seine Rohdaten normalisiert, sowie die abstrakte Provider-Basisklasse.

So liegt die Discord-/Karten-/Scheduler-Logik einmal vor; ein neues Spiel ist
nur eine neue Provider-Unterklasse (z. B. providers/wow_forever.py).

Serialisierung:
  Jede dataclass hat `to_dict()` / `from_dict()`, damit Snapshots 1:1 in Reds
  Config (JSON) abgelegt und wieder aufgebaut werden können.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


# ─────────────────────────────────────────────────────────────────────────────
# Referenz auf einen Charakter (stabil, zum Nachladen)
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class CharacterRef:
    provider: str                 # "aion2", später "wow_forever", "ffxiv"
    char_id: str                  # stabile ID beim Anbieter
    server: str = ""              # Anzeigename des Servers/Welt
    server_id: str = ""           # technische Server-ID (falls nötig)
    region: str = ""              # z. B. "eu"
    verified: bool = False        # Besitz per Titel-Nachweis bestätigt?

    def key(self) -> str:
        """Eindeutiger Cache-Schlüssel über alle Spiele hinweg (ohne verified)."""
        return f"{self.provider}:{self.region}:{self.server_id or self.server}:{self.char_id}"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "CharacterRef":
        ref = cls(**{k: d.get(k, "") for k in (
            "provider", "char_id", "server", "server_id", "region")})
        ref.verified = bool(d.get("verified", False))
        return ref


# ─────────────────────────────────────────────────────────────────────────────
# Bausteine eines Charakter-Snapshots
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class EquipItem:
    slot: str = ""                # Anzeigename des Slots
    slot_pos: int = 0             # numerische Position (Aion: Arcana ab 41)
    name: str = ""
    item_id: int = 0             # stabile Item-ID (für Namens-Lokalisierung)
    grade: str = ""              # Rarität-Slug ("Unique", "Epic", …)
    enchant: int = 0             # Verzauberung (+N)
    exceed: int = 0              # Breakthrough / Durchbruch
    icon: str = ""               # Icon-URL (optional)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "EquipItem":
        known = {f: d.get(f) for f in (
            "slot", "slot_pos", "name", "item_id", "grade", "enchant", "exceed", "icon")}
        return cls(**{k: v for k, v in known.items() if v is not None})


@dataclass
class TitleEntry:
    name: str = ""
    title_id: int = 0             # stabile Titel-ID (für Namens-Lokalisierung)
    grade: str = ""
    equipped: bool = False        # wird gerade getragen (Anzeige- oder Stat-Slot)
    displayed: bool = False       # der sichtbar angezeigte Titel
    category: str = ""            # Aion: "Attack" / "Defense" / "Etc"
    stats: List[str] = field(default_factory=list)  # Stat-Boni (Anzeigetexte)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TitleEntry":
        known = {f: d.get(f) for f in (
            "name", "title_id", "grade", "equipped", "displayed", "category", "stats")}
        return cls(**{k: v for k, v in known.items() if v is not None})


@dataclass
class Companion:
    """Pet oder Flügel."""
    name: str = ""
    comp_id: int = 0             # stabile ID (für Namens-Lokalisierung)
    grade: str = ""
    enchant: int = 0
    level: int = 0
    icon: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Companion":
        known = {f: d.get(f) for f in ("name", "comp_id", "grade", "enchant", "level", "icon")}
        return cls(**{k: v for k, v in known.items() if v is not None})


# ─────────────────────────────────────────────────────────────────────────────
# Der normalisierte Charakter-Snapshot (das, was Karte & Embed konsumieren)
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class GameCharacter:
    ref: CharacterRef
    name: str = ""
    server: str = ""
    region: str = ""
    faction: str = ""             # z. B. "Asmodier"/"Elyos"
    char_class: str = ""          # Klasse (lokalisiert)
    level: int = 0
    combat_power: int = 0         # Aion: CP (Headline)
    item_level: int = 0           # Aion: Gear Score
    title: str = ""               # angezeigter Titel
    guild: str = ""               # Legion/Gilde
    portrait_url: str = ""
    titles: List[TitleEntry] = field(default_factory=list)
    equipment: List[EquipItem] = field(default_factory=list)
    arcana: List[EquipItem] = field(default_factory=list)
    pet: Optional[Companion] = None
    wings: Optional[Companion] = None
    extra: Dict[str, Any] = field(default_factory=dict)   # spielspezifisch
    raw: Dict[str, Any] = field(default_factory=dict)     # Rohantwort (Debug/Robustheit)
    fetched_at: float = 0.0       # Unix-Zeit des letzten erfolgreichen Abrufs

    # ── Serialisierung ───────────────────────────────────────────────────────
    def to_dict(self) -> Dict[str, Any]:
        return {
            "ref": self.ref.to_dict(),
            "name": self.name,
            "server": self.server,
            "region": self.region,
            "faction": self.faction,
            "char_class": self.char_class,
            "level": self.level,
            "combat_power": self.combat_power,
            "item_level": self.item_level,
            "title": self.title,
            "guild": self.guild,
            "portrait_url": self.portrait_url,
            "titles": [t.to_dict() for t in self.titles],
            "equipment": [e.to_dict() for e in self.equipment],
            "arcana": [a.to_dict() for a in self.arcana],
            "pet": self.pet.to_dict() if self.pet else None,
            "wings": self.wings.to_dict() if self.wings else None,
            "extra": self.extra,
            "raw": self.raw,
            "fetched_at": self.fetched_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "GameCharacter":
        # Defensiv: akzeptiere auch die Custom-Group-Hülle {"data": {...}},
        # falls ein Snapshot nicht ausgepackt übergeben wurde.
        if isinstance(d, dict) and "ref" not in d and isinstance(d.get("data"), dict):
            d = d["data"]
        d = d or {}
        return cls(
            ref=CharacterRef.from_dict(d.get("ref", {})),
            name=d.get("name", ""),
            server=d.get("server", ""),
            region=d.get("region", ""),
            faction=d.get("faction", ""),
            char_class=d.get("char_class", ""),
            level=int(d.get("level", 0) or 0),
            combat_power=int(d.get("combat_power", 0) or 0),
            item_level=int(d.get("item_level", 0) or 0),
            title=d.get("title", ""),
            guild=d.get("guild", ""),
            portrait_url=d.get("portrait_url", ""),
            titles=[TitleEntry.from_dict(x) for x in d.get("titles", [])],
            equipment=[EquipItem.from_dict(x) for x in d.get("equipment", [])],
            arcana=[EquipItem.from_dict(x) for x in d.get("arcana", [])],
            pet=Companion.from_dict(d["pet"]) if d.get("pet") else None,
            wings=Companion.from_dict(d["wings"]) if d.get("wings") else None,
            extra=d.get("extra", {}) or {},
            raw=d.get("raw", {}) or {},
            fetched_at=float(d.get("fetched_at", 0.0) or 0.0),
        )

    def age_seconds(self) -> float:
        return time.time() - self.fetched_at if self.fetched_at else float("inf")


# ─────────────────────────────────────────────────────────────────────────────
# Abstrakte Provider-Basis
# ─────────────────────────────────────────────────────────────────────────────
class BaseProvider:
    """Gemeinsames Interface für alle Spiel-Provider.

    Unterklassen setzen `key`, `name` und implementieren `search` + `fetch`.
    """

    key: str = ""          # interner Slug, z. B. "aion2"
    name: str = ""         # Anzeigename, z. B. "Aion 2"
    needs_server: bool = True
    needs_faction: bool = False
    supports_verification: bool = False  # Besitz-Nachweis per Titel möglich?

    def __init__(self, http) -> None:
        self.http = http

    async def search(
        self, name: str, server: str, *, faction: str = "", region: str = "eu"
    ) -> List[CharacterRef]:
        """Sucht Charaktere und gibt Referenzen zurück (zum Verknüpfen)."""
        raise NotImplementedError

    async def fetch(self, ref: CharacterRef) -> GameCharacter:
        """Lädt einen vollständigen, normalisierten Charakter-Snapshot."""
        raise NotImplementedError

    # Optional von Providern überschreibbar (z. B. Server-Autocomplete)
    async def servers(self, *, region: str = "eu") -> List[str]:
        return []

    async def current_title_id(self, ref: CharacterRef) -> Optional[int]:
        """Liest FRISCH (ohne Cache) die aktuell angezeigte Titel-ID – für den
        Besitz-Nachweis. None, wenn kein Titel/nicht unterstützt."""
        return None

    async def item_detail(self, ref: CharacterRef, item_id: int, enchant: int,
                          slot_pos: int) -> Dict[str, Any]:
        """Volldetails eines Items (Werte/Steine/Set) als normalisiertes Dict."""
        return {}

    async def equipped_title_ids(self, ref: CharacterRef) -> set:
        """Frischer Satz aller ausgerüsteten Titel-IDs (für den Besitz-Nachweis)."""
        return set()

    def profile_url(self, char: "GameCharacter", *, locale: str = "de-DE") -> Optional[str]:
        """Externe Profil-Seite (z. B. shugo.gg) für „mehr Infos". None = keine."""
        return None
