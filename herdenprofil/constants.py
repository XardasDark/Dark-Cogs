"""
constants.py – Statische Konstanten für den Herdenprofil-Cog

Enthält:
  - Config-Identifier & Custom-Group-Namen
  - Embed-Farben
  - Rarität-Farbpalette (für Embed & Pillow-Karte identisch)
  - Grenzen & Defaults für den Hintergrund-Refresh
"""

from __future__ import annotations

from typing import Dict

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────────────────
# Eigener, stabiler Identifier (keine Kollision mit anderen Cogs).
CONFIG_ID = 0x48_45_52_44_50  # "HERDP"

# Custom-Group für zwischengespeicherte Charakter-Snapshots (global, spielweit).
CHAR_GROUP = "CHARACTER"

# Custom-Group für dauerhaft gecachte Übersetzungen (ID → deutscher Name).
# Item-/Titelnamen ändern sich nie, daher wird pro ID nur einmal abgefragt.
TRANSLATE_GROUP = "TRANSLATE"

# WICHTIG: Niemals einen Config-Key "defaults" registrieren – kollidiert mit
# einem Group-Attribut und wirft "'dict' object is not callable".

# ─────────────────────────────────────────────────────────────────────────────
# REFRESH / RATE-LIMIT-DEFAULTS
# ─────────────────────────────────────────────────────────────────────────────
DEFAULT_REFRESH_HOURS = 12          # Hintergrund-Aktualisierung je Charakter
MIN_REFRESH_HOURS = 1
SCHEDULER_TICK_SECONDS = 300        # Wie oft die Refresh-Queue geprüft wird
LEADERBOARD_TICK_SECONDS = 60       # Wie oft fällige Auto-Leaderboards geprüft werden
DEFAULT_LEADERBOARD_MINUTES = 60    # Standard-Intervall für Auto-Leaderboards
MIN_LEADERBOARD_MINUTES = 5         # Untergrenze (kein Spam / günstig, da aus Cache)
LIVE_CACHE_SECONDS = 60             # Kein Live-Fetch häufiger als das pro Char
HOST_MIN_INTERVAL = 1.05            # Harte Drossel: Sekunden zwischen Requests/Host
HTTP_TIMEOUT = 20                   # Sekunden pro HTTP-Request
MAX_RETRIES = 3                     # Backoff-Versuche bei 429/5xx

# ─────────────────────────────────────────────────────────────────────────────
# GEBURTSTAGE
# ─────────────────────────────────────────────────────────────────────────────
BIRTHDAY_TZ = "Europe/Berlin"       # Zeitzone, in der „heute" bestimmt wird
BIRTHDAY_HOUR = 9                   # Ab dieser Uhrzeit (lokal) wird gepostet
BIRTHDAY_TICK_SECONDS = 600         # Wie oft geprüft wird, ob der Tagespost fällig ist
DEFAULT_BIRTHDAY_MESSAGE = "🎂 Alles Gute zum Geburtstag, {mentions}! 🎉"

# ─────────────────────────────────────────────────────────────────────────────
# EMBED-FARBEN
# ─────────────────────────────────────────────────────────────────────────────
COLOR_BRAND = 0x9A7CE0    # Amethyst – Marke/Erfolg
COLOR_DANGER = 0xED4245   # Rot – Fehler
COLOR_INFO = 0x5865F2     # Blurple – Info/Admin
COLOR_NEUTRAL = 0x89939F  # Slate

# ─────────────────────────────────────────────────────────────────────────────
# RARITÄT-FARBEN  (hex-Strings für Pillow, int für Embeds via int(...,16))
# Aion-Grade kommen als engl. Slug ("Unique", "Epic", "Special", "Rare", ...).
# ─────────────────────────────────────────────────────────────────────────────
GRADE_COLORS: Dict[str, str] = {
    "unique": "#e8a24a",     # Gold – höchste reguläre Stufe
    "legendary": "#e0603c",  # Orange-Rot
    "legend": "#bd7ced",     # Lila (shugo zeigt "Legend"≈Epic)
    "epic": "#bd7ced",       # Lila
    "heroic": "#4a8fe8",     # Blau
    "special": "#45cece",    # Türkis (z. B. Runen)
    "rare": "#58c06a",       # Grün
    "normal": "#9aa4b2",     # Grau
    "common": "#9aa4b2",
    "basic": "#9aa4b2",
}
GRADE_FALLBACK = "#9aa4b2"

# ─────────────────────────────────────────────────────────────────────────────
# BESITZ-VERIFIKATION (Aion 2)
# Feste Auswahl-Titel mit ihren ECHTEN API-Titel-IDs (direkt aus der Aion-API
# ausgelesen – stabil, unabhängig von Namen/Lokalisierung). Für den Nachweis muss
# der Spieler EINEN davon NEU ausrüsten (angezeigter Titel ODER Stat-Slot), den er
# vorher nicht trug. Verifiziert, wenn genau eine dieser IDs neu dazukommt.
# ─────────────────────────────────────────────────────────────────────────────
AION_VERIFY_TITLES: Dict[int, str] = {
    23010005: "Verräter und Überlebender",
    21010001: "Vom Wind umhüllt",
    23010014: "Einer für alle",
    23010022: "Gezähmt",
    21020002: "Sicher und wohlauf",
}


def grade_color(grade: str) -> str:
    """Hex-Farbe für einen (lokalisierten oder englischen) Grade-Slug."""
    if not grade:
        return GRADE_FALLBACK
    return GRADE_COLORS.get(grade.strip().lower(), GRADE_FALLBACK)
