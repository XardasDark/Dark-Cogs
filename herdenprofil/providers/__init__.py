"""
providers – Spiel-Provider für Herdenprofil

Jeder Provider normalisiert die Rohdaten eines Spiels auf das gemeinsame
Schema aus base.py. Neue Spiele werden hier registriert.
"""

from __future__ import annotations

from typing import Dict, List

from .aion2 import Aion2Provider
from .base import (
    BaseProvider,
    CharacterRef,
    Companion,
    EquipItem,
    GameCharacter,
    TitleEntry,
)

__all__ = [
    "BaseProvider",
    "CharacterRef",
    "Companion",
    "EquipItem",
    "GameCharacter",
    "TitleEntry",
    "Aion2Provider",
    "build_providers",
    "provider_choices",
    "provider_name",
    "PROVIDER_CLASSES",
]

# Registry: key → Provider-Klasse. Weitere Spiele hier ergänzen.
PROVIDER_CLASSES = {
    Aion2Provider.key: Aion2Provider,
}


def build_providers(http, *, aion_region: str = "eu", aion_locale: str = "de-DE") -> Dict[str, BaseProvider]:
    """Instanziiert alle Provider mit dem geteilten HTTP-Client."""
    return {
        Aion2Provider.key: Aion2Provider(http, region=aion_region, locale=aion_locale),
    }


def provider_choices() -> List[str]:
    return list(PROVIDER_CLASSES.keys())


def provider_name(key: str) -> str:
    """Anzeigename eines Providers (z. B. 'aion2' → 'Aion 2')."""
    cls = PROVIDER_CLASSES.get(key)
    return cls.name if cls else key
