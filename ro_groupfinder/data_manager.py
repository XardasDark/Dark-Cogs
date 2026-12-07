"""
data_manager.py – Datenverwaltung für den RO Group Finder

Verantwortlich für:
  - Laden und Speichern von groups.json (aktive Gruppen pro Guild)
  - Laden und Speichern von settings.json (Guild-Einstellungen)
  - Laden von goals.json und classes.json (read-only, nach reload aktuell)
  - Hilfsfunktionen für Gruppenoperationen (Slot belegen, Warteliste, etc.)

Alle Datei-Pfade sind relativ zum Ordner des Cogs (ro_groupfinder/data/).
"""

import json
import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional, Dict, List, Any

log = logging.getLogger("red.ro_groupfinder")

# zoneinfo ist ab Python 3.9 in der Stdlib; darunter über backports.zoneinfo.
try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover  (Python < 3.9)
    try:
        from backports.zoneinfo import ZoneInfo, ZoneInfoNotFoundError  # type: ignore
    except ImportError:
        ZoneInfo = None                 # type: ignore
        ZoneInfoNotFoundError = Exception  # type: ignore

from .constants import (
    DEFAULT_CLEANUP_DAYS,
    DEFAULT_EXPIRY_WARNING_DAYS,
    DEFAULT_REMINDER_MINUTES,
    DEFAULT_WAITLIST_TIMEOUT_MINUTES,
    DEFAULT_GROUP_FINISH_AFTER_START_HOURS,
    DEFAULT_THREAD_CLOSE_HOURS,
    DEFAULT_THREAD_DELETE_HOURS,
    DEFAULT_READONLY_ENFORCED,
    DEFAULT_CLOSED_POST_ACTION,
    DEFAULT_TIMEZONE,
    DEFAULT_GAME_KEY,
    DEFAULT_CHAR_PLACEHOLDER,
    DEFAULT_MAX_PLAYERS,
    MAX_PLAYERS_HARD_CAP,
    MIN_PLAYERS,
    EXPIRED_SNAPSHOT_RETENTION_DAYS,
    GROUP_HISTORY_MAX,
    GROUP_STATUS,
    DEFAULT_NOTIFICATION_PREFS,
)

# ─────────────────────────────────────────────────────────────────────────────
# PFADE
# ─────────────────────────────────────────────────────────────────────────────
# Trennung von Code und Daten:
#   • Gebündelte, schreibgeschützte Konfig (goals.json, classes.json) liegt im
#     Cog-Ordner und wird mit dem Code ausgeliefert.
#   • Veränderliche Laufzeitdaten (groups, settings, ...) liegen in Reds
#     Datenverzeichnis (cog_data_path) – AUSSERHALB des Cog-Codes. Dadurch kann
#     kein Update/Deploy sie überschreiben oder löschen.
_MODULE_DIR  = os.path.dirname(os.path.abspath(__file__))
_BUNDLED_DIR = os.path.join(_MODULE_DIR, "data")   # ausgelieferte Konfig (read-only)


def _resolve_runtime_dir() -> str:
    """
    Verzeichnis für veränderliche Laufzeitdaten in Reds Datenordner.
    Fällt (z.B. in Tests ohne laufenden Red-Bot) auf das alte Cog-Datenverzeichnis
    zurück, damit das Modul auch außerhalb des Bots importierbar bleibt.
    """
    try:
        from redbot.core.data_manager import cog_data_path
        path = str(cog_data_path(raw_name="ROGroupFinder"))
    except Exception:
        path = _BUNDLED_DIR
    os.makedirs(path, exist_ok=True)
    return path


_DATA_DIR      = _resolve_runtime_dir()                        # Laufzeitdaten (Red)
_GROUPS_FILE   = os.path.join(_DATA_DIR, "groups.json")
_SETTINGS_FILE = os.path.join(_DATA_DIR, "settings.json")
_USER_PREFS_FILE = os.path.join(_DATA_DIR, "user_prefs.json")
_SUBSCRIPTIONS_FILE = os.path.join(_DATA_DIR, "subscriptions.json")
_EXPIRED_FILE  = os.path.join(_DATA_DIR, "expired_snapshots.json")
_HISTORY_FILE  = os.path.join(_DATA_DIR, "group_history.json")   # Vorlagen bereits erstellter Gruppen (pro Guild)
_GOALS_FILE    = os.path.join(_BUNDLED_DIR, "goals.json")      # gebündelt (read-only, Alt-Fallback)
_CLASSES_FILE  = os.path.join(_BUNDLED_DIR, "classes.json")    # gebündelt (read-only, Alt-Fallback)
_PRESETS_DIR   = os.path.join(_BUNDLED_DIR, "presets")         # gebündelte Spiel-Presets (read-only)
_GAMES_FILE    = os.path.join(_DATA_DIR, "games.json")         # ALT: ein Spiel pro Guild (copy-on-apply) – nur noch Fallback
_PROFILES_FILE = os.path.join(_DATA_DIR, "profiles.json")      # NEU: mehrere Spiel-Profile pro Guild (je Gruppen-Channel)


# ─────────────────────────────────────────────────────────────────────────────
# INTERNE HILFSFUNKTIONEN
# ─────────────────────────────────────────────────────────────────────────────

def _quarantine(path: str) -> None:
    """
    Verschiebt eine unlesbare/korrupte Datei zur Seite (…-corrupt-<ts>), statt sie
    zu verlieren. So kann ein späteres Speichern sie nicht mit gültigen Daten
    vermischen, und die Datei bleibt zur Analyse erhalten.
    """
    try:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        os.replace(path, f"{path}.corrupt-{ts}")
        log.error("Korrupte Datei zur Quarantäne verschoben: %s.corrupt-%s", path, ts)
    except OSError:
        pass


def _load_json(path: str, default: Any) -> Any:
    """
    Lädt eine JSON-Datei robust.

    - Fehlt die Datei komplett → `default` (echte Neuinstallation).
    - Ist die Datei vorhanden aber unlesbar/korrupt → es wird NICHT stillschweigend
      `default` zurückgegeben (das würde beim nächsten Speichern alle Daten
      vernichten). Stattdessen wird zuerst das `.bak`-Backup wiederhergestellt.
      Klappt auch das nicht, wird die korrupte Datei in Quarantäne verschoben.
    """
    os.makedirs(_DATA_DIR, exist_ok=True)
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        log.error("Konnte %s nicht laden (%s) – versuche Backup.", path, e)

    bak = path + ".bak"
    if os.path.exists(bak):
        try:
            with open(bak, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Backup ist gültig → korrupte Hauptdatei sichern, Backup wird Wahrheit.
            _quarantine(path)
            _save_json(path, data)
            log.warning("Backup %s erfolgreich wiederhergestellt.", bak)
            return data
        except (json.JSONDecodeError, OSError) as e2:
            log.error("Auch Backup %s ist unlesbar (%s).", bak, e2)

    # Weder Datei noch Backup lesbar → korrupte Datei in Quarantäne, damit ein
    # späteres Speichern sie nicht mit gültigen Daten überschreibt/vermischt.
    _quarantine(path)
    return default


def _save_json(path: str, data: Any) -> None:
    """
    Speichert Daten als JSON-Datei – atomar und mit Backup.

    1. Die aktuelle gute Version wird vor dem Überschreiben nach `.bak` kopiert.
    2. Geschrieben wird zuerst in eine `.tmp`-Datei (inkl. fsync), danach wird sie
       per os.replace() atomar an ihren Platz geschoben. Dadurch kann ein Crash
       mitten im Schreiben nie eine halb geschriebene/korrupte Datei hinterlassen.
    """
    os.makedirs(_DATA_DIR, exist_ok=True)

    # 1) Letzte gute Version sichern (nur wenn vorhanden UND nicht (fast) leer).
    #    Ein leeres "{}"/"[]" (2 Bytes) darf ein gutes Backup NICHT überschreiben –
    #    sonst vernichtet ein versehentlich geleertes/überschriebenes groups.json
    #    (z.B. durch ein Deployment) auch noch die letzte Rettungskopie.
    if os.path.exists(path):
        try:
            if os.path.getsize(path) > 2:
                shutil.copy2(path, path + ".bak")
        except OSError as e:
            log.warning("Backup von %s fehlgeschlagen (%s).", path, e)

    # 2) Atomar schreiben.
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_bundled_json(path: str, default: Any) -> Any:
    """
    Liest eine ausgelieferte (read-only) JSON-Datei – OHNE Backup-/Quarantäne-Logik
    von `_load_json`, da Preset-Dateien im Cog-Ordner liegen und nie geschrieben
    werden. Fehlt/korrupt → `default`.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return default


def migrate_legacy_data() -> None:
    """
    Einmalige Migration der Laufzeitdaten vom alten Cog-Datenordner (_BUNDLED_DIR)
    in Reds Datenverzeichnis (_DATA_DIR).

    Non-destruktiv:
      • kopiert eine Datei nur, wenn sie am Ziel NOCH NICHT existiert,
      • und die Quelle nicht (fast) leer ist (leeres {}/[] wird übersprungen).
    Läuft der Cog bereits im neuen Layout (oder im Fallback ohne Red), passiert
    nichts. Wird beim cog_load aufgerufen.
    """
    if os.path.abspath(_DATA_DIR) == os.path.abspath(_BUNDLED_DIR):
        return  # Fallback-Modus (kein Red-Datenpfad) – nichts zu migrieren

    runtime_files = (
        "groups.json", "settings.json", "subscriptions.json",
        "user_prefs.json", "expired_snapshots.json",
    )
    for name in runtime_files:
        src = os.path.join(_BUNDLED_DIR, name)
        dst = os.path.join(_DATA_DIR, name)
        try:
            if os.path.exists(dst):
                continue                     # Ziel existiert → niemals überschreiben
            if not os.path.exists(src) or os.path.getsize(src) <= 2:
                continue                     # nichts (bzw. nur leeres {}) zu migrieren
            shutil.copy2(src, dst)
            log.warning("Laufzeitdatei migriert: %s → %s", src, dst)
        except OSError as e:
            log.error("Migration von %s fehlgeschlagen: %s", name, e)


def migrate_games() -> None:
    """
    Einmalige Zuweisung des Default-Presets an Bestandsguilds.

    Jede Guild, die den Cog bereits nutzt (taucht in settings.json ODER groups.json
    auf) und noch keinen games.json-Eintrag hat, bekommt das Default-Preset
    (ragnarok_zero) zugewiesen. Dadurch feuert der First-Run-Guard bei bestehenden
    Servern nicht; neue Guilds ohne Vordaten müssen `/gruppe-setup spiele` durchlaufen.

    Wird beim cog_load nach migrate_legacy_data() aufgerufen.
    """
    games = load_games()
    known_ids = set(load_settings().keys()) | set(load_groups().keys())
    preset = load_preset(DEFAULT_GAME_KEY)
    if preset is None:
        return  # Default-Preset fehlt → nichts zuzuweisen

    changed = False
    for gid in known_ids:
        if gid in games:
            continue
        games[gid] = dict(preset)
        changed = True
        log.warning("Bestandsguild %s automatisch auf Preset '%s' gesetzt.", gid, DEFAULT_GAME_KEY)
    if changed:
        save_games(games)


# ─────────────────────────────────────────────────────────────────────────────
# SPIEL-PRESETS & PRO-GUILD-SPIEL  (copy-on-apply)
# ─────────────────────────────────────────────────────────────────────────────

def list_presets() -> List[Dict]:
    """
    Scannt data/presets/*/meta.json und liefert die verfügbaren Spiel-Presets:
      [{ "key", "game_name", "char_placeholder" }, ...]
    """
    result: List[Dict] = []
    if not os.path.isdir(_PRESETS_DIR):
        return result
    for key in sorted(os.listdir(_PRESETS_DIR)):
        meta_path = os.path.join(_PRESETS_DIR, key, "meta.json")
        if not os.path.isfile(meta_path):
            continue
        meta = _read_bundled_json(meta_path, {})
        result.append({
            "key":              key,
            "game_name":        meta.get("game_name", key),
            "char_placeholder": meta.get("char_placeholder", DEFAULT_CHAR_PLACEHOLDER),
        })
    return result


def load_preset(preset_key: str) -> Optional[Dict]:
    """
    Lädt ein gebündeltes Preset vollständig (meta + classes + goals), oder None,
    falls der Preset-Ordner/die meta.json nicht existiert.
    """
    pdir = os.path.join(_PRESETS_DIR, preset_key)
    meta_path = os.path.join(pdir, "meta.json")
    if not os.path.isfile(meta_path):
        return None
    meta = _read_bundled_json(meta_path, {})
    return {
        "game_key":         preset_key,
        "game_name":        meta.get("game_name", preset_key),
        "char_placeholder": meta.get("char_placeholder", DEFAULT_CHAR_PLACEHOLDER),
        "max_players":      meta.get("max_players", DEFAULT_MAX_PLAYERS),
        "requirements":     meta.get("requirements", []),
        "classes":          _read_bundled_json(os.path.join(pdir, "classes.json"), []),
        "goals":            _read_bundled_json(os.path.join(pdir, "goals.json"), []),
    }


def load_games() -> Dict:
    """Lädt die pro Guild angewandten Spiele (keyed by guild_id als String)."""
    return _load_json(_GAMES_FILE, {})


def save_games(games: Dict) -> None:
    """Speichert die pro Guild angewandten Spiele."""
    _save_json(_GAMES_FILE, games)


def get_game(guild_id: int) -> Optional[Dict]:
    """
    Gibt das für diese Guild angewandte Spiel zurück (copy-on-apply), oder None,
    wenn noch kein Spiel per Setup gewählt wurde.
    """
    return load_games().get(str(guild_id))


def apply_preset(guild_id: int, preset_key: str) -> Optional[Dict]:
    """
    Wendet ein Preset auf eine Guild an (copy-on-apply): eine Kopie der Klassen/Ziele
    und der meta-Daten wird in games.json[guild_id] geschrieben. Überschreibt eine
    evtl. vorhandene (ggf. angepasste) Guild-Konfiguration.

    Gibt den neuen Eintrag zurück, oder None, falls das Preset unbekannt ist.
    """
    preset = load_preset(preset_key)
    if preset is None:
        return None
    games = load_games()
    games[str(guild_id)] = dict(preset)
    save_games(games)
    return games[str(guild_id)]


# ─────────────────────────────────────────────────────────────────────────────
# SPIEL-PROFILE  (mehrere Spiele pro Guild, je an einen Gruppen-Channel gebunden)
# ─────────────────────────────────────────────────────────────────────────────
#
# Ein Profil bindet ein Spiel-Preset (copy-on-apply) an genau einen Gruppen-Channel
# und trägt dessen kanalgebundene Einstellungen (Forum, Archiv, Ping-Rolle,
# Overview-Nachricht). Schlüssel innerhalb einer Guild ist `group_channel_id`.
# profiles.json:  { "<guild_id>": [ { ...game..., group_channel_id, forum_channel_id,
#                   archive_channel_id, ping_role_id, overview_message_id }, ... ] }

# Nur diese Felder sind kanalgebunden; der Rest eines Profils sind die Spiel-Daten.
_PROFILE_CHANNEL_FIELDS = (
    "group_channel_id", "forum_channel_id", "archive_channel_id",
    "ping_role_id", "overview_message_id",
)


def load_profiles() -> Dict:
    """Lädt alle Spiel-Profile (keyed by guild_id als String → Liste von Profilen)."""
    return _load_json(_PROFILES_FILE, {})


def save_profiles(data: Dict) -> None:
    """Speichert alle Spiel-Profile."""
    _save_json(_PROFILES_FILE, data)


def list_profiles(guild_id: Optional[int]) -> List[Dict]:
    """Gibt alle Spiel-Profile einer Guild zurück (leer, falls keine)."""
    if guild_id is None:
        return []
    return list(load_profiles().get(str(guild_id), []))


def get_profile_by_channel(guild_id: Optional[int], channel_id: Optional[int]) -> Optional[Dict]:
    """Findet das Profil, dessen Gruppen-Channel == channel_id ist."""
    if guild_id is None or channel_id is None:
        return None
    for p in load_profiles().get(str(guild_id), []):
        if p.get("group_channel_id") == channel_id:
            return p
    return None


def get_profile_by_game(guild_id: Optional[int], game_key: str) -> Optional[Dict]:
    """Findet das erste Profil mit diesem Spiel-Key."""
    if guild_id is None:
        return None
    for p in load_profiles().get(str(guild_id), []):
        if p.get("game_key") == game_key:
            return p
    return None


def get_profile_for_group(group: Dict) -> Optional[Dict]:
    """Profil, zu dem eine Gruppe gehört (über ihren Gruppen-Channel)."""
    return get_profile_by_channel(group.get("guild_id"), group.get("channel_id"))


def add_or_update_profile(guild_id: int, game_key: str, group_channel_id: int,
                          forum_channel_id: Optional[int] = None) -> Optional[Dict]:
    """
    Legt ein Spiel-Profil für einen Gruppen-Channel an oder aktualisiert es
    (copy-on-apply der Preset-Daten). Existiert für den Channel bereits ein Profil,
    werden dessen Spiel-Daten ersetzt und die Kanal-Bindungen beibehalten.
    Gibt das Profil zurück, oder None wenn das Preset unbekannt ist.
    """
    preset = load_preset(game_key)
    if preset is None:
        return None
    data = load_profiles()
    gkey = str(guild_id)
    profiles = data.setdefault(gkey, [])
    existing = next((p for p in profiles if p.get("group_channel_id") == group_channel_id), None)
    if existing is None:
        profile = dict(preset)
        for field in _PROFILE_CHANNEL_FIELDS:
            profile.setdefault(field, None)
        profile["group_channel_id"] = group_channel_id
        profile["forum_channel_id"] = forum_channel_id
        profiles.append(profile)
    else:
        preserved = {f: existing.get(f) for f in _PROFILE_CHANNEL_FIELDS}
        existing.clear()
        existing.update(preset)
        existing.update(preserved)
        if forum_channel_id is not None:
            existing["forum_channel_id"] = forum_channel_id
        profile = existing
    save_profiles(data)
    return profile


def set_profile_field(guild_id: int, group_channel_id: int, key: str, value: Any) -> bool:
    """Setzt ein kanalgebundenes Feld eines Profils (forum/archive/ping/overview)."""
    data = load_profiles()
    for p in data.get(str(guild_id), []):
        if p.get("group_channel_id") == group_channel_id:
            p[key] = value
            save_profiles(data)
            return True
    return False


def remove_profile(guild_id: int, group_channel_id: int) -> bool:
    """Entfernt das Profil eines Gruppen-Channels. True, wenn etwas entfernt wurde."""
    data = load_profiles()
    gkey = str(guild_id)
    profiles = data.get(gkey, [])
    remaining = [p for p in profiles if p.get("group_channel_id") != group_channel_id]
    if len(remaining) == len(profiles):
        return False
    if remaining:
        data[gkey] = remaining
    else:
        data.pop(gkey, None)
    save_profiles(data)
    return True


def get_group_channel_ids(guild_id: Optional[int]) -> List[int]:
    """Alle konfigurierten Gruppen-Channel der Guild (Profile; sonst Alt-Setting)."""
    ids = [p["group_channel_id"] for p in list_profiles(guild_id) if p.get("group_channel_id")]
    if ids:
        return ids
    if guild_id is not None:
        legacy = get_guild_settings(guild_id).get("group_channel_id")
        if legacy:
            return [legacy]
    return []


def get_forum_channel_for_group(group: Dict) -> Optional[int]:
    """Forum-Channel-ID für die Gruppe (Profil; sonst Alt-Setting)."""
    prof = get_profile_for_group(group)
    if prof is not None and prof.get("forum_channel_id"):
        return prof["forum_channel_id"]
    return get_guild_settings(group.get("guild_id")).get("forum_channel_id")


def get_archive_channel_for_group(group: Dict) -> Optional[int]:
    """Archiv-Channel-ID für die Gruppe (Profil; sonst Alt-Setting)."""
    prof = get_profile_for_group(group)
    if prof is not None:
        return prof.get("archive_channel_id")
    return get_guild_settings(group.get("guild_id")).get("archive_channel_id")


def get_ping_role_for_channel(guild_id: Optional[int], channel_id: Optional[int]) -> Optional[int]:
    """Ping-Rollen-ID für einen Gruppen-Channel (Profil; sonst Alt-Setting)."""
    prof = get_profile_by_channel(guild_id, channel_id)
    if prof is not None:
        return prof.get("ping_role_id")
    if guild_id is not None:
        return get_guild_settings(guild_id).get("ping_role_id")
    return None


def migrate_to_profiles() -> None:
    """
    Einmalige, idempotente Migration vom Einzelspiel-Modell (games.json + Kanal-
    Felder in settings.json) auf Spiel-Profile. Für jede Guild mit angewandtem Spiel
    UND gesetztem Gruppen-Channel, die noch kein Profil hat, wird genau ein Profil
    angelegt. games.json/settings bleiben als Fallback erhalten.
    """
    games = load_games()
    if not games:
        return
    profiles = load_profiles()
    all_settings = load_settings()
    changed = False
    for gkey, game in games.items():
        if profiles.get(gkey):
            continue  # bereits Profile vorhanden
        s = all_settings.get(gkey, {})
        group_ch = s.get("group_channel_id")
        if not group_ch:
            continue  # ohne Gruppen-Channel kein sinnvolles Profil
        profile = dict(game)
        profile["group_channel_id"]   = group_ch
        profile["forum_channel_id"]   = s.get("forum_channel_id")
        profile["archive_channel_id"] = s.get("archive_channel_id")
        profile["ping_role_id"]       = s.get("ping_role_id")
        profile["overview_message_id"] = s.get("overview_message_id")
        profiles.setdefault(gkey, []).append(profile)
        changed = True
    if changed:
        save_profiles(profiles)
        log.info("ro_groupfinder: %d Guild(s) auf Spiel-Profile migriert.", len(profiles))


def migrate_class_roles() -> None:
    """
    Idempotente Nachrüstung des Mehrfachrollen-Feldes ``roles`` für Klassen in
    bereits angewandten Spiel-Daten (copy-on-apply).

    Presets werden kopiert, sobald ein Spiel angewandt wird – spätere Änderungen an
    der gebündelten classes.json (z. B. „Kantor kann jetzt auch DD") erreichen diese
    Kopien nicht. Diese Migration gleicht jede gespeicherte Klasse mit der Klasse
    gleichen Keys aus dem Preset ihres ``game_key`` ab und übernimmt deren ``roles``,
    sofern die gespeicherte Klasse noch keine eigenen gesetzt hat. Es werden nur
    Rollen ergänzt, nie entfernt – bestehende Anpassungen bleiben erhalten.
    """
    preset_cache: Dict[str, Dict[str, List[str]]] = {}

    def preset_role_map(game_key: Optional[str]) -> Dict[str, List[str]]:
        """class_key → roles aus dem gebündelten Preset (gecacht)."""
        if not game_key:
            return {}
        if game_key not in preset_cache:
            preset = load_preset(game_key)
            mapping: Dict[str, List[str]] = {}
            for cls in (preset or {}).get("classes", []):
                roles = cls.get("roles")
                if isinstance(roles, list) and roles and cls.get("key"):
                    mapping[cls["key"]] = [str(r) for r in roles]
            preset_cache[game_key] = mapping
        return preset_cache[game_key]

    def backfill(game: Dict) -> bool:
        """Ergänzt fehlende ``roles`` in game["classes"]; True, wenn geändert."""
        role_map = preset_role_map(game.get("game_key"))
        if not role_map:
            return False
        touched = False
        for cls in game.get("classes", []):
            if cls.get("roles"):
                continue  # bereits eigene Rollen → nichts überschreiben
            preset_roles = role_map.get(cls.get("key"))
            if preset_roles:
                cls["roles"] = list(preset_roles)
                touched = True
        return touched

    games = load_games()
    # Listen (nicht any()) – jeder Eintrag MUSS verarbeitet werden, kein Short-Circuit.
    if any([backfill(game) for game in games.values()]):
        save_games(games)

    profiles = load_profiles()
    if any([backfill(p) for plist in profiles.values() for p in plist]):
        save_profiles(profiles)


def migrate_preset_goals() -> None:
    """
    Idempotente Nachrüstung neuer Preset-Ziele in bereits angewandte Spiel-Daten
    (copy-on-apply).

    Wird dem gebündelten Preset ein neues Ziel hinzugefügt (z. B. „Raid"), erreicht
    das die vorhandenen Guild-Kopien nicht. Diese Migration hängt alle Ziele des
    Presets, deren ``key`` noch nicht vorhanden ist, hinten an. Bestehende (auch
    angepasste) Ziele bleiben unangetastet – es wird nur ergänzt, nie entfernt.
    """
    preset_cache: Dict[str, List[Dict]] = {}

    def preset_goals(game_key: Optional[str]) -> List[Dict]:
        if not game_key:
            return []
        if game_key not in preset_cache:
            preset = load_preset(game_key)
            preset_cache[game_key] = list((preset or {}).get("goals", []))
        return preset_cache[game_key]

    def backfill(game: Dict) -> bool:
        """Hängt fehlende Preset-Ziele an game["goals"] an; True, wenn geändert."""
        pgoals = preset_goals(game.get("game_key"))
        if not pgoals:
            return False
        goals = game.setdefault("goals", [])
        have  = {g.get("key") for g in goals}
        touched = False
        for pg in pgoals:
            if pg.get("key") and pg["key"] not in have:
                goals.append(dict(pg))
                have.add(pg["key"])
                touched = True
        return touched

    games = load_games()
    if any([backfill(game) for game in games.values()]):
        save_games(games)

    profiles = load_profiles()
    if any([backfill(p) for plist in profiles.values() for p in plist]):
        save_profiles(profiles)


def _resolve_game(guild_id: Optional[int], channel_id: Optional[int] = None) -> Dict:
    """
    Liefert die effektiven Spiel-Daten für einen Kontext:
      1. Profil, das zum Channel passt,
      2. sonst – genau ein Profil in der Guild → dieses,
      3. sonst Alt-Fallback (`_guild_game`: games.json bzw. Default-Preset).
    """
    prof = get_profile_by_channel(guild_id, channel_id)
    if prof is not None:
        return prof
    if guild_id is not None:
        profiles = load_profiles().get(str(guild_id), [])
        if len(profiles) == 1:
            return profiles[0]
    return _guild_game(guild_id)


def _guild_game(guild_id: Optional[int]) -> Dict:
    """
    Liefert die effektiven Spiel-Daten einer Guild (classes/goals/meta).

    Fallback-Kette, falls die Guild noch kein Spiel angewandt hat:
      1. Default-Preset (ragnarok_zero)
      2. Alt-Bestand: gebündelte classes.json/goals.json direkt im data/-Ordner
    So funktionieren Bestandsdaten auch ohne durchlaufene Migration/Setup weiter.
    """
    if guild_id is not None:
        game = load_games().get(str(guild_id))
        if game:
            return game
    preset = load_preset(DEFAULT_GAME_KEY)
    if preset is not None:
        return preset
    return {
        "game_key":         DEFAULT_GAME_KEY,
        "game_name":        DEFAULT_GAME_KEY,
        "char_placeholder": DEFAULT_CHAR_PLACEHOLDER,
        "classes":          _read_bundled_json(_CLASSES_FILE, []),
        "goals":            _read_bundled_json(_GOALS_FILE, []),
    }


def get_game_name(guild_id: Optional[int], channel_id: Optional[int] = None) -> str:
    """Anzeigename des Spiels (Profil per Channel; mit Fallback)."""
    return _resolve_game(guild_id, channel_id).get("game_name", DEFAULT_GAME_KEY)


def get_char_placeholder(guild_id: Optional[int], channel_id: Optional[int] = None) -> str:
    """Platzhaltertext für die In-Game-Namen-Eingabe (Profil per Channel; mit Fallback)."""
    return _resolve_game(guild_id, channel_id).get("char_placeholder", DEFAULT_CHAR_PLACEHOLDER)


def get_max_players(guild_id: Optional[int], channel_id: Optional[int] = None) -> int:
    """
    Maximale Gruppengröße der Guild (aus dem Spiel-Preset, Default 12).
    Immer auf [MIN_PLAYERS, MAX_PLAYERS_HARD_CAP] begrenzt – der harte Deckel (25)
    schützt die Discord-Auswahlmenüs (Slot-/Mitglieder-Selects), die nicht mehr als
    25 Optionen zulassen.
    """
    try:
        val = int(_resolve_game(guild_id, channel_id).get("max_players", DEFAULT_MAX_PLAYERS))
    except (TypeError, ValueError):
        val = DEFAULT_MAX_PLAYERS
    return max(MIN_PLAYERS, min(val, MAX_PLAYERS_HARD_CAP))


def get_requirement_defs(guild_id: Optional[int], channel_id: Optional[int] = None) -> List[Dict]:
    """
    Spielspezifische Zusatz-Anforderungen (Profil per Channel; z. B. Gear Score,
    Kampfkraft). Jeder Eintrag: { "key", "name", "emoji", "placeholder" }. Leer, wenn
    das Spiel keine definiert (z. B. Ragnarok) → die Felder erscheinen dann nirgends.
    """
    return list(_resolve_game(guild_id, channel_id).get("requirements", []))


# ─────────────────────────────────────────────────────────────────────────────
# GOALS & CLASSES  (pro Guild, aus dem angewandten Spiel)
# ─────────────────────────────────────────────────────────────────────────────

def load_goals(guild_id: Optional[int] = None, channel_id: Optional[int] = None) -> List[Dict]:
    """
    Lädt die Gruppenziele (Profil per Channel; sonst Default-Fallback).
    """
    return list(_resolve_game(guild_id, channel_id).get("goals", []))


def load_classes(guild_id: Optional[int] = None, channel_id: Optional[int] = None) -> List[Dict]:
    """
    Lädt die Klassen (Profil per Channel; sonst Default-Fallback).
    """
    return list(_resolve_game(guild_id, channel_id).get("classes", []))


def get_class_by_key(guild_id: Optional[int], key: str,
                     channel_id: Optional[int] = None) -> Optional[Dict]:
    """Gibt eine Klasse anhand ihres Keys zurück (Profil per Channel), oder None."""
    for cls in load_classes(guild_id, channel_id):
        if cls["key"] == key:
            return cls
    return None


def class_roles(cls: Dict) -> List[str]:
    """
    Rollen, die eine Klasse füllen kann.

    Nutzt das optionale Feld ``roles`` (Liste, z. B. ["tank","heiler","dd"] für
    flexible Klassen wie den WoW-Druiden). Fehlt es, gilt ``default_role`` als
    einzige Rolle (abwärtskompatibel für Ragnarok/Aion).
    """
    roles = cls.get("roles")
    if isinstance(roles, list) and roles:
        return [str(r) for r in roles]
    dr = cls.get("default_role")
    return [dr] if dr else []


def resolve_goal_name(group: Dict) -> str:
    """
    Gibt den anzeigbaren Zielnamen einer Gruppe zurück.

    Reihenfolge:
      1. eigener Titel (goal_custom), falls gesetzt
      2. der in goals.json hinterlegte Name zum gespeicherten Key
         (z.B. "memorial_poring" → "Memorial Dungeon: Poring Village")
      3. andernfalls der Key selbst

    Das Feld `goal` bleibt bewusst der Key (wird u.a. für "Gruppe kopieren"
    zum Abgleich mit goals.json genutzt); nur die Anzeige wird hier aufgelöst.
    """
    custom = group.get("goal_custom")
    if custom:
        return custom
    key = group.get("goal") or ""
    if key and key != "__custom__":
        for g in load_goals(group.get("guild_id"), group.get("channel_id")):
            if g.get("key") == key:
                return g.get("name") or key
    return key or "–"


# ─────────────────────────────────────────────────────────────────────────────
# SETTINGS  (Pro Guild)
# ─────────────────────────────────────────────────────────────────────────────

def load_settings() -> Dict:
    """Lädt alle Guild-Einstellungen."""
    return _load_json(_SETTINGS_FILE, {})


def save_settings(settings: Dict) -> None:
    """Speichert alle Guild-Einstellungen."""
    _save_json(_SETTINGS_FILE, settings)


def get_guild_settings(guild_id: int) -> Dict:
    """
    Gibt die Einstellungen einer Guild zurück.
    Fehlende Felder werden mit Standardwerten gefüllt.
    """
    all_settings = load_settings()
    guild_key = str(guild_id)
    defaults = {
        "group_channel_id":           None,
        "forum_channel_id":           None,
        "ping_role_id":               None,
        "group_finish_after_start_hours": DEFAULT_GROUP_FINISH_AFTER_START_HOURS,
        "thread_close_hours":         DEFAULT_THREAD_CLOSE_HOURS,
        "thread_delete_hours":        DEFAULT_THREAD_DELETE_HOURS,
        "readonly_enforced":          DEFAULT_READONLY_ENFORCED,
        "archive_channel_id":         None,
        "closed_post_action":         DEFAULT_CLOSED_POST_ACTION,
        "overview_message_id":        None,
        "cleanup_days":               DEFAULT_CLEANUP_DAYS,
        "warning_days":               DEFAULT_EXPIRY_WARNING_DAYS,
        "reminder_minutes":           DEFAULT_REMINDER_MINUTES,
        "waitlist_timeout_minutes":   DEFAULT_WAITLIST_TIMEOUT_MINUTES,
        "timezone":                   DEFAULT_TIMEZONE,
    }
    existing = all_settings.get(guild_key, {})
    # Merge: defaults werden durch gespeicherte Werte überschrieben
    return {**defaults, **existing}


def set_guild_setting(guild_id: int, key: str, value: Any) -> None:
    """Setzt einen einzelnen Einstellungswert für eine Guild."""
    all_settings = load_settings()
    guild_key = str(guild_id)
    if guild_key not in all_settings:
        all_settings[guild_key] = {}
    all_settings[guild_key][key] = value
    save_settings(all_settings)


def set_group_channel(guild_id: int, channel_id: int) -> None:
    """Legt den Channel fest, in dem Gruppen erstellt werden dürfen."""
    set_guild_setting(guild_id, "group_channel_id", channel_id)


def get_group_channel(guild_id: int) -> Optional[int]:
    """Gibt die Channel-ID zurück in der Gruppen erlaubt sind, oder None."""
    return get_guild_settings(guild_id).get("group_channel_id")


def set_forum_channel(guild_id: int, channel_id: int) -> None:
    """Legt den Forum-Channel fest, in dem Diskussionsposts erstellt werden."""
    set_guild_setting(guild_id, "forum_channel_id", channel_id)


def get_forum_channel(guild_id: int) -> Optional[int]:
    """Gibt die Forum-Channel-ID für Diskussionsposts zurück, oder None."""
    return get_guild_settings(guild_id).get("forum_channel_id")


def set_ping_role(guild_id: int, role_id: Optional[int]) -> None:
    """Legt die Rolle fest, die bei neuen (von Spielern erstellten) Gruppen gepingt wird."""
    set_guild_setting(guild_id, "ping_role_id", role_id)


def get_ping_role(guild_id: int) -> Optional[int]:
    """Gibt die Ping-Rollen-ID zurück, oder None wenn keine gesetzt ist."""
    return get_guild_settings(guild_id).get("ping_role_id")


# ─────────────────────────────────────────────────────────────────────────────
# BENACHRICHTIGUNGS-EINSTELLUNGEN (pro Spieler, guild-übergreifend)
# ─────────────────────────────────────────────────────────────────────────────
#
# DMs erreichen einen Spieler unabhängig von der Guild, daher werden die
# Präferenzen global pro User-ID gespeichert. Fehlende Kategorien gelten als
# aktiv (Standard aus DEFAULT_NOTIFICATION_PREFS).

def load_user_prefs() -> Dict:
    """Lädt alle Benachrichtigungs-Einstellungen (Key = User-ID als String)."""
    return _load_json(_USER_PREFS_FILE, {})


def save_user_prefs(prefs: Dict) -> None:
    """Speichert alle Benachrichtigungs-Einstellungen."""
    _save_json(_USER_PREFS_FILE, prefs)


def get_user_notif_prefs(user_id: int) -> Dict[str, bool]:
    """
    Gibt die Benachrichtigungs-Präferenzen eines Spielers zurück.
    Fehlende Kategorien werden mit dem Standard (aktiv) aufgefüllt.
    """
    stored = load_user_prefs().get(str(user_id), {})
    merged = dict(DEFAULT_NOTIFICATION_PREFS)
    for key, value in stored.items():
        if key in merged:
            merged[key] = bool(value)
    return merged


def set_user_notif_prefs(user_id: int, prefs: Dict[str, bool]) -> None:
    """Speichert die vollständigen Präferenzen eines Spielers."""
    all_prefs = load_user_prefs()
    all_prefs[str(user_id)] = {
        key: bool(prefs.get(key, DEFAULT_NOTIFICATION_PREFS[key]))
        for key in DEFAULT_NOTIFICATION_PREFS
    }
    save_user_prefs(all_prefs)


def is_notif_enabled(user_id: int, category: str) -> bool:
    """True wenn der Spieler die Benachrichtigungs-Kategorie aktiviert hat."""
    return get_user_notif_prefs(user_id).get(category, True)


# ─────────────────────────────────────────────────────────────────────────────
# ABOS / LFG-ALARM (pro Guild + Spieler)
# ─────────────────────────────────────────────────────────────────────────────
#
# Spieler abonnieren Ziele, Rollen, Klassen oder "alle neuen Gruppen" und werden
# per DM benachrichtigt, wenn eine passende Gruppe entsteht oder ein passender
# Slot frei wird. Gespeichert pro Guild (Abos gelten für Gruppen dieses Servers).

_EMPTY_SUB = {"goals": [], "roles": [], "classes": [], "all": False}


def load_subscriptions() -> Dict:
    """Lädt alle Abos: { guild_id: { user_id: {goals,roles,classes,all} } }."""
    return _load_json(_SUBSCRIPTIONS_FILE, {})


def save_subscriptions(data: Dict) -> None:
    _save_json(_SUBSCRIPTIONS_FILE, data)


def get_user_subscription(guild_id: int, user_id: int) -> Dict:
    """Gibt das Abo eines Spielers zurück (leeres Abo, falls keins gesetzt)."""
    guild = load_subscriptions().get(str(guild_id), {})
    stored = guild.get(str(user_id), {})
    return {
        "goals":   list(stored.get("goals", [])),
        "roles":   list(stored.get("roles", [])),
        "classes": list(stored.get("classes", [])),
        "all":     bool(stored.get("all", False)),
    }


def set_user_subscription(guild_id: int, user_id: int, sub: Dict) -> None:
    """Speichert das Abo eines Spielers. Ist es leer, wird der Eintrag entfernt."""
    data  = load_subscriptions()
    gkey  = str(guild_id)
    ukey  = str(user_id)
    clean = {
        "goals":   list(sub.get("goals", [])),
        "roles":   list(sub.get("roles", [])),
        "classes": list(sub.get("classes", [])),
        "all":     bool(sub.get("all", False)),
    }
    is_empty = not (clean["goals"] or clean["roles"] or clean["classes"] or clean["all"])
    if is_empty:
        if gkey in data and ukey in data[gkey]:
            del data[gkey][ukey]
            if not data[gkey]:
                del data[gkey]
    else:
        data.setdefault(gkey, {})[ukey] = clean
    save_subscriptions(data)


def get_guild_subscriptions(guild_id: int) -> Dict:
    """Gibt alle Abos einer Guild zurück ({ user_id(str): sub })."""
    return load_subscriptions().get(str(guild_id), {})


# ─────────────────────────────────────────────────────────────────────────────
# ZEITZONE & DATUM-KONVERTIERUNG
# ─────────────────────────────────────────────────────────────────────────────
#
# Grundregel: Termine werden IMMER als UTC (ISO-String) gespeichert.
# Nutzereingaben ("DD.MM.YYYY HH:MM") gelten als LOKALE Zeit der Guild-Zeitzone
# und werden vor dem Speichern nach UTC umgerechnet. Die Anzeige nutzt
# dynamische Discord-Timestamps, die sich pro Betrachter lokalisieren.

def is_valid_timezone(name: str) -> bool:
    """True wenn `name` eine auflösbare IANA-Zeitzone ist (z.B. 'Europe/Berlin')."""
    if not name or ZoneInfo is None:
        return False
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def get_guild_timezone(guild_id: int) -> tzinfo:
    """
    Gibt die konfigurierte Zeitzone der Guild zurück (Standard: DEFAULT_TIMEZONE).
    Fällt bei fehlendem zoneinfo-Modul oder ungültigem Namen auf UTC zurück.
    """
    name = get_guild_settings(guild_id).get("timezone") or DEFAULT_TIMEZONE
    if ZoneInfo is None:
        return timezone.utc
    for candidate in (name, DEFAULT_TIMEZONE):
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return timezone.utc


def parse_local_input(dt_str: str, guild_id: int) -> Optional[datetime]:
    """
    Parst eine Nutzereingabe 'DD.MM.YYYY HH:MM' als LOKALE Zeit der Guild-Zeitzone
    und gibt ein timezone-aware datetime in UTC zurück.
    Gibt None zurück wenn das Format ungültig ist.
    """
    try:
        naive = datetime.strptime((dt_str or "").strip(), "%d.%m.%Y %H:%M")
    except (ValueError, AttributeError):
        return None
    return naive.replace(tzinfo=get_guild_timezone(guild_id)).astimezone(timezone.utc)


def parse_stored_datetime(value: Optional[str], guild_id: int) -> Optional[datetime]:
    """
    Wandelt einen gespeicherten datetime-Wert in ein aware UTC-datetime um.

    Unterstützt:
      - ISO-Format (aware → direkt; naiv → als UTC interpretiert)
      - Alt-Format 'DD.MM.YYYY HH:MM' (als lokale Guild-Zeit interpretiert)
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass
    return parse_local_input(value, guild_id)


def stored_datetime_to_local_str(value: Optional[str], guild_id: int) -> Optional[str]:
    """Gespeichertes datetime → 'DD.MM.YYYY HH:MM' in der Guild-Zeitzone (oder None)."""
    dt = parse_stored_datetime(value, guild_id)
    if dt is None:
        return None
    return dt.astimezone(get_guild_timezone(guild_id)).strftime("%d.%m.%Y %H:%M")


def format_datetime_display(
    value:    Optional[str],
    guild_id: int,
    fallback: str = "Offen / Zeitlos",
) -> str:
    """
    Gespeichertes datetime → dynamischer Discord-Timestamp (pro Betrachter
    lokalisiert, mit relativer Angabe). Fällt auf `fallback` zurück wenn kein Datum.
    """
    dt = parse_stored_datetime(value, guild_id)
    if dt is None:
        return fallback
    ts = int(dt.timestamp())
    return f"<t:{ts}:F> (<t:{ts}:R>)"


# ─────────────────────────────────────────────────────────────────────────────
# GROUPS  (Aktive Gruppen pro Guild)
# ─────────────────────────────────────────────────────────────────────────────

def load_groups() -> Dict:
    """Lädt alle Gruppen aller Guilds."""
    return _load_json(_GROUPS_FILE, {})


def save_groups(groups: Dict) -> None:
    """Speichert alle Gruppen."""
    _save_json(_GROUPS_FILE, groups)


def get_guild_groups(guild_id: int) -> Dict:
    """Gibt alle Gruppen einer Guild zurück. Key = message_id (als String)."""
    all_groups = load_groups()
    return all_groups.get(str(guild_id), {})


def get_group_by_message(guild_id: int, message_id: int) -> Optional[Dict]:
    """Gibt eine Gruppe anhand der Discord-Message-ID zurück."""
    guild_groups = get_guild_groups(guild_id)
    return guild_groups.get(str(message_id))


def save_group(guild_id: int, group: Dict) -> None:
    """
    Speichert oder aktualisiert eine einzelne Gruppe.
    Key im Dict ist die message_id (als String).
    """
    all_groups = load_groups()
    guild_key = str(guild_id)
    msg_key = str(group["message_id"])
    if guild_key not in all_groups:
        all_groups[guild_key] = {}
    all_groups[guild_key][msg_key] = group
    save_groups(all_groups)


def delete_group(guild_id: int, message_id: int) -> bool:
    """Löscht eine Gruppe. Gibt True zurück wenn gefunden und gelöscht."""
    all_groups = load_groups()
    guild_key = str(guild_id)
    msg_key = str(message_id)
    if guild_key in all_groups and msg_key in all_groups[guild_key]:
        del all_groups[guild_key][msg_key]
        save_groups(all_groups)
        return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# GRUPPEN-ERSTELLUNG
# ─────────────────────────────────────────────────────────────────────────────

def create_group(
    guild_id:       int,
    channel_id:     int,
    creator_id:     int,
    creator_name:   str,
    creator_ingame: Optional[str],
    goal:           str,
    goal_custom:    Optional[str],
    player_count:   int,
    slots:          List[Dict],
    dt:             Optional[datetime],
    recurrence:     str,
    comment:        Optional[str],
    level_min:      Optional[int],
    level_max:      Optional[int],
    requirements:   Optional[Dict] = None,
    is_generic:     bool = False,
) -> Dict:
    """
    Erstellt ein neues Gruppen-Dict (noch ohne message_id).
    message_id wird erst nach dem Discord-Post gesetzt (→ set_group_message_id).

    Bei ``is_generic=True`` entsteht eine "offene" Gruppe ohne Ersteller/Führung –
    die Ersteller-Felder werden ignoriert und auf None gesetzt.
    """
    now = datetime.now(timezone.utc)
    settings = get_guild_settings(guild_id)
    expires_at = (now + timedelta(days=settings["cleanup_days"])).isoformat()

    if is_generic:
        creator_id = None
        creator_name = None
        creator_ingame = None

    return {
        "group_id":            str(uuid.uuid4()),
        "message_id":          None,     # wird nach Post gesetzt
        "channel_id":          channel_id,
        "guild_id":            guild_id,
        # Spiel-Kontext (Robustheit); Laufzeit-Auflösung primär über channel_id/Profil.
        "game_key":            (_resolve_game(guild_id, channel_id) or {}).get("game_key"),
        "is_generic":          is_generic,
        "creator_id":          creator_id,
        "creator_name":        creator_name,
        "creator_ingame":      creator_ingame,
        "goal":                goal,
        "goal_custom":         goal_custom,
        "player_count":        player_count,
        "slots":               slots,    # Liste von Slot-Dicts (siehe unten)
        "waitlist":            [],
        "datetime":            dt.isoformat() if dt else None,
        "recurrence":          recurrence,
        "comment":             comment,
        "level_min":           level_min,
        "level_max":           level_max,
        # Spielspezifische Zusatz-Anforderungen als Mindestwerte, z. B.
        # {"gearscore": 4500, "kampfkraft": 77000}. Nur gesetzte Keys.
        "requirements":        dict(requirements) if requirements else {},
        "status":              "open",
        "created_at":          now.isoformat(),
        # Ablauf basiert auf Inaktivität: expires_at = last_activity_at + cleanup_days.
        # Jede Aktivität (Beitritt, Verlassen, ...) setzt den Timer via touch_group_activity() zurück.
        "last_activity_at":    now.isoformat(),
        "expires_at":          expires_at,
        "expiry_warning_sent": False,
        "reminder_sent":       False,
        # Forum-Diskussionspost (wird nach dem Gruppen-Post erstellt).
        "forum_thread_id":     None,
        # Lebenszyklus-Ende (steuert die Aufräum-Pipeline für Thread & Post).
        "ended_at":            None,     # ISO-Zeit des Gruppen-Endes
        "end_kind":            None,     # "finished" | "expired" | "deleted"
        "post_finalized":      False,    # Post wurde archiviert/gelöscht/final behandelt
        "post_removed":        False,    # Post wurde aus dem Gruppen-Channel entfernt
        "thread_closed":       False,    # Thread gesperrt + archiviert
        "thread_deleted":      False,    # Thread gelöscht
        "reopened_at":         None,     # ISO-Zeit des letzten Wieder-Öffnens (Timer-Reset)
        # Abo-System: bereits über diese Gruppe benachrichtigte Abonnenten (Dedup).
        "notified_subscribers": [],
    }


def touch_group_activity(group: Dict) -> Dict:
    """
    Registriert Aktivität in einer Gruppe und verschiebt den Inaktivitäts-Ablauf.

    Wird bei jeder relevanten Interaktion aufgerufen (Beitritt, Verlassen,
    Warteliste, Bearbeitung, Entfernen ...). Setzt:
      - last_activity_at    → jetzt
      - expires_at          → jetzt + cleanup_days
      - expiry_warning_sent → False (damit erneut vorgewarnt wird)

    Der Aufrufer muss die Gruppe anschließend selbst speichern (save_group).
    """
    now      = datetime.now(timezone.utc)
    settings = get_guild_settings(group["guild_id"])
    group["last_activity_at"]    = now.isoformat()
    group["expires_at"]          = (now + timedelta(days=settings["cleanup_days"])).isoformat()
    group["expiry_warning_sent"] = False
    return group


def set_group_ended(group: Dict, end_kind: str) -> Dict:
    """
    Markiert eine Gruppe als beendet und startet damit die Aufräum-Pipeline
    (Thread schließen/löschen) über ended_at.

    end_kind: "finished" | "expired" | "deleted"
    Der Aufrufer speichert die Gruppe anschließend selbst (save_group).
    """
    group["status"]      = end_kind if end_kind == "expired" else \
                           ("finished" if end_kind == "finished" else "closed")
    group["end_kind"]    = end_kind
    group["ended_at"]    = datetime.now(timezone.utc).isoformat()
    group["reopened_at"] = None
    return group


def reopen_group(group: Dict) -> Dict:
    """
    Öffnet eine beendete Gruppe wieder: setzt Ende-/Thread-Marker zurück,
    merkt sich reopened_at (Referenz für das Auto-Ende nach Start) und lässt
    den Status wieder von der Slot-Belegung bestimmen (open/full).

    Der Aufrufer speichert die Gruppe anschließend selbst (save_group).
    """
    group["ended_at"]       = None
    group["end_kind"]       = None
    group["post_finalized"] = False
    group["thread_closed"]  = False
    group["thread_deleted"] = False
    group["reopened_at"]    = datetime.now(timezone.utc).isoformat()
    group["status"]         = "open"
    _update_status(group)          # setzt je nach freien Slots open/full
    touch_group_activity(group)    # Inaktivitäts-Timer ebenfalls zurücksetzen
    return group


def group_finish_deadline(group: Dict) -> Optional[datetime]:
    """
    Zeitpunkt, ab dem eine aktive Gruppe automatisch beendet wird:
    max(Startzeit, reopened_at) + group_finish_after_start_hours.

    Gilt NUR für Gruppen mit Termin (datetime). Ein Wiederöffnen (reopened_at)
    verschiebt die Referenz nach vorn (Timer-Reset). None, wenn kein Termin
    gesetzt ist oder das Auto-Ende deaktiviert (0) ist.
    """
    settings = get_guild_settings(group["guild_id"])
    hours = settings.get("group_finish_after_start_hours", 0)
    if not hours:
        return None

    base = parse_stored_datetime(group.get("datetime"), group["guild_id"])
    if base is None:
        return None   # nur Gruppen mit Termin

    reopened = group.get("reopened_at")
    if reopened:
        try:
            r = datetime.fromisoformat(reopened)
            if r.tzinfo is None:
                r = r.replace(tzinfo=timezone.utc)
            base = max(base, r)
        except ValueError:
            pass

    return base + timedelta(hours=hours)


def reset_slots(slots: List[Dict]) -> List[Dict]:
    """
    Erstellt eine Kopie der Slot-Liste mit zurückgesetzten Belegungen.
    Wird für Wiederholungs- und neu erstellte Gruppen verwendet.
    """
    reset = []
    for slot in slots:
        reset.append({
            **slot,
            "filled_by_id":     None,
            "filled_by_name":   None,
            "filled_by_ingame": None,
            "filled_class":     None,
            "filled_emoji":     None,
            "filled_external":  False,
        })
    return reset


def set_group_message_id(group: Dict, message_id: int) -> Dict:
    """Setzt die Discord-Message-ID nach dem Posten."""
    group["message_id"] = message_id
    return group


def build_slot(
    slot_index:    int,
    slot_type:     str,      # "role" | "class" | "free"
    display_name:  str,
    emoji:         str,
    class_key:     Optional[str] = None,
    role_key:      Optional[str] = None,
    free_text:     Optional[str] = None,
) -> Dict:
    """
    Erzeugt ein einzelnes Slot-Dict.
    slot_type gibt an wie der Slot definiert wurde.
    """
    return {
        "slot_index":      slot_index,
        "slot_type":       slot_type,
        "display_name":    display_name,    # Anzeigename (z.B. "Dieb" oder "2× DD")
        "emoji":           emoji,
        "class_key":       class_key,
        "role_key":        role_key,
        "free_text":       free_text,
        "filled_by_id":    None,
        "filled_by_name":  None,
        "filled_by_ingame": None,
        "filled_class":    None,            # Klasse die der Beitretende angegeben hat
        "filled_emoji":    None,
        "filled_external": False,           # manuell eingetragener Spieler ohne Discord-Account
    }


# ─────────────────────────────────────────────────────────────────────────────
# SLOT-OPERATIONEN
# ─────────────────────────────────────────────────────────────────────────────

def fill_slot(
    group:         Dict,
    slot_index:    int,
    user_id:       int,
    username:      str,
    ingame_name:   Optional[str],
    filled_class:  str,
    filled_emoji:  str,
) -> bool:
    """
    Belegt einen offenen Slot mit einem Spieler.
    Gibt True zurück wenn erfolgreich, False wenn Slot bereits belegt.
    """
    slot = _get_slot(group, slot_index)
    if slot is None or slot["filled_by_id"] is not None:
        return False

    slot["filled_by_id"]    = user_id
    slot["filled_by_name"]  = username
    slot["filled_by_ingame"] = ingame_name
    slot["filled_class"]    = filled_class
    slot["filled_emoji"]    = filled_emoji
    _update_status(group)
    return True


def clear_slot(group: Dict, slot_index: int) -> bool:
    """
    Leert einen belegten Slot.
    Gibt True zurück wenn erfolgreich.
    """
    slot = _get_slot(group, slot_index)
    if slot is None or slot["filled_by_id"] is None:
        return False

    slot["filled_by_id"]    = None
    slot["filled_by_name"]  = None
    slot["filled_by_ingame"] = None
    slot["filled_class"]    = None
    slot["filled_emoji"]    = None
    slot["filled_external"] = False
    _update_status(group)
    return True


def find_user_slot(group: Dict, user_id: int) -> Optional[int]:
    """Gibt den slot_index zurück, in dem ein Spieler sitzt, oder None."""
    for slot in group["slots"]:
        if slot["filled_by_id"] == user_id:
            return slot["slot_index"]
    return None


def get_open_slots(group: Dict) -> List[Dict]:
    """Gibt alle offenen (nicht belegten) Slots zurück."""
    return [s for s in group["slots"] if s["filled_by_id"] is None]


def get_filled_slots(group: Dict) -> List[Dict]:
    """Gibt alle belegten Slots zurück."""
    return [s for s in group["slots"] if s["filled_by_id"] is not None]


def _reindex_slots(group: Dict) -> None:
    """Nummeriert alle Slots lückenlos neu (slot_index == Position in der Liste)."""
    for pos, slot in enumerate(group["slots"]):
        slot["slot_index"] = pos


def add_slot(
    group:        Dict,
    slot_type:    str,
    display_name: str,
    emoji:        str,
    class_key:    Optional[str] = None,
    role_key:     Optional[str] = None,
    free_text:    Optional[str] = None,
) -> Optional[Dict]:
    """
    Hängt einen neuen, leeren Slot an eine bestehende Gruppe an.

    Gibt den neuen Slot zurück, oder None, wenn die Gruppe bereits die maximale
    Spielerzahl des Spiels erreicht hat.
    """
    cap = get_max_players(group.get("guild_id"), group.get("channel_id"))
    if len(group["slots"]) >= cap:
        return None
    slot = build_slot(
        slot_index=len(group["slots"]),
        slot_type=slot_type,
        display_name=display_name,
        emoji=emoji,
        class_key=class_key,
        role_key=role_key,
        free_text=free_text,
    )
    group["slots"].append(slot)
    _update_status(group)
    return slot


def remove_slot(group: Dict, slot_index: int) -> Optional[Dict]:
    """
    Entfernt einen Slot – auch wenn er bereits von einem Spieler belegt ist.
    Die verbleibenden Slots werden anschließend lückenlos neu nummeriert.

    Gibt den entfernten Slot zurück (inkl. evtl. Belegung, damit der Aufrufer den
    verdrängten Spieler benachrichtigen kann), oder None, wenn kein Slot mit diesem
    Index existiert.
    """
    slot = _get_slot(group, slot_index)
    if slot is None:
        return None
    group["slots"] = [s for s in group["slots"] if s["slot_index"] != slot_index]
    _reindex_slots(group)
    _update_status(group)
    return slot


# ─────────────────────────────────────────────────────────────────────────────
# WARTELISTE
# ─────────────────────────────────────────────────────────────────────────────

def add_to_waitlist(
    group:        Dict,
    user_id:      int,
    username:     str,
    ingame_name:  Optional[str],
    class_display: str,
    class_emoji:   str,
) -> int:
    """
    Fügt einen Spieler zur Warteliste hinzu.
    Gibt die Position in der Warteliste zurück (1-basiert).
    """
    # Doppelte Einträge verhindern
    if any(w["user_id"] == user_id for w in group["waitlist"]):
        return _waitlist_position(group, user_id)

    group["waitlist"].append({
        "user_id":      user_id,
        "username":     username,
        "ingame_name":  ingame_name,
        "class_display": class_display,
        "class_emoji":  class_emoji,
        "joined_at":    datetime.now(timezone.utc).isoformat(),
        "notified_at":  None,   # Zeitpunkt der letzten Benachrichtigung
    })
    return len(group["waitlist"])


def remove_from_waitlist(group: Dict, user_id: int) -> bool:
    """Entfernt einen Spieler von der Warteliste. Gibt True zurück wenn gefunden."""
    before = len(group["waitlist"])
    group["waitlist"] = [w for w in group["waitlist"] if w["user_id"] != user_id]
    return len(group["waitlist"]) < before


def get_next_waitlist(group: Dict) -> Optional[Dict]:
    """Gibt den nächsten Spieler auf der Warteliste zurück, oder None."""
    return group["waitlist"][0] if group["waitlist"] else None


def is_user_in_waitlist(group: Dict, user_id: int) -> bool:
    return any(w["user_id"] == user_id for w in group["waitlist"])


def is_user_in_group(group: Dict, user_id: int) -> bool:
    """True wenn der Spieler in einem Slot sitzt."""
    return find_user_slot(group, user_id) is not None


# ─────────────────────────────────────────────────────────────────────────────
# GRUPPEN-BEARBEITUNG
# ─────────────────────────────────────────────────────────────────────────────

def set_group_leader(
    group:          Dict,
    new_leader_id:  int,
    new_leader_name: str,
    new_leader_ingame: Optional[str] = None,
) -> Dict:
    """
    Übergibt die Gruppenführung an ein bestehendes Mitglied.

    Aktualisiert nur die Ersteller-Felder – der bisherige Führer behält seinen
    Slot und bleibt normales Mitglied. Slots werden nicht verändert.
    """
    group["creator_id"]   = new_leader_id
    group["creator_name"] = new_leader_name
    if new_leader_ingame is not None:
        group["creator_ingame"] = new_leader_ingame
    return group


def make_group_generic(group: Dict) -> Dict:
    """
    Wandelt eine Gruppe in eine "offene" Gruppe ohne Ersteller/Führung um.

    Der bisherige Ersteller behält seinen Slot als ganz normales Mitglied – es
    werden lediglich die Besitz-/Führungsfelder entfernt. Danach kann die Gruppe
    nur noch von Admins verwaltet werden, und niemand erhält Ersteller-DMs.
    """
    group["is_generic"]     = True
    group["creator_id"]     = None
    group["creator_name"]   = None
    group["creator_ingame"] = None
    return group


def update_group_fields(group: Dict, **kwargs) -> Dict:
    """
    Aktualisiert beliebige Felder einer Gruppe.
    Erlaubte Felder: goal, goal_custom, comment, datetime,
                     recurrence, level_mode, level_min, level_max, requirements
    """
    allowed = {
        "goal", "goal_custom", "comment",
        "datetime", "recurrence", "level_mode", "level_min", "level_max", "requirements",
    }
    for key, value in kwargs.items():
        if key in allowed:
            group[key] = value
    return group


# ─────────────────────────────────────────────────────────────────────────────
# CLEANUP
# ─────────────────────────────────────────────────────────────────────────────

def get_expired_groups(guild_id: int) -> List[Dict]:
    """
    Gibt alle Gruppen zurück, deren expires_at in der Vergangenheit liegt
    und die noch nicht als 'expired' oder 'closed' markiert sind.
    """
    now = datetime.now(timezone.utc)
    expired = []
    for group in get_guild_groups(guild_id).values():
        if group.get("status") in ("expired", "closed", "finished"):
            continue
        expires_str = group.get("expires_at")
        if expires_str:
            try:
                expires_dt = datetime.fromisoformat(expires_str)
                if expires_dt < now:
                    expired.append(group)
            except ValueError:
                pass
    return expired


def get_all_groups_flat() -> List[Dict]:
    """Gibt alle Gruppen aller Guilds als flache Liste zurück."""
    all_groups = load_groups()
    result = []
    for guild_groups in all_groups.values():
        result.extend(guild_groups.values())
    return result


def get_upcoming_reminder_groups() -> List[Dict]:
    """
    Gibt alle Gruppen zurück, bei denen der Start in <= reminder_minutes
    Minuten liegt und noch keine Erinnerung gesendet wurde.
    """
    now = datetime.now(timezone.utc)
    due = []
    for group in get_all_groups_flat():
        if group.get("reminder_sent") or not group.get("datetime"):
            continue
        if group.get("status") in ("closed", "expired", "finished"):
            continue
        try:
            start = datetime.fromisoformat(group["datetime"])
            settings = get_guild_settings(group["guild_id"])
            reminder_delta = timedelta(minutes=settings["reminder_minutes"])
            if now >= (start - reminder_delta) and now < start:
                due.append(group)
        except ValueError:
            pass
    return due


# ─────────────────────────────────────────────────────────────────────────────
# EXPIRED-SNAPSHOTS  (für "Erneut suchen" nach Ablauf)
# ─────────────────────────────────────────────────────────────────────────────

def _load_expired_snapshots() -> Dict:
    """Lädt alle gespeicherten Snapshots abgelaufener Gruppen (Key = group_id)."""
    return _load_json(_EXPIRED_FILE, {})


def _save_expired_snapshots(snapshots: Dict) -> None:
    _save_json(_EXPIRED_FILE, snapshots)


def save_expired_snapshot(group: Dict) -> None:
    """
    Legt eine Kopie einer abgelaufenen Gruppe ab, damit der Ersteller sie
    per Button schnell erneut posten kann.

    Alte Snapshots (> EXPIRED_SNAPSHOT_RETENTION_DAYS) werden dabei aufgeräumt.
    """
    snapshots = _load_expired_snapshots()

    # Retention: abgelaufene Snapshots entfernen
    now    = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=EXPIRED_SNAPSHOT_RETENTION_DAYS)
    for gid in list(snapshots.keys()):
        ts = snapshots[gid].get("expired_at")
        try:
            if ts and datetime.fromisoformat(ts) < cutoff:
                del snapshots[gid]
        except ValueError:
            del snapshots[gid]

    snapshot = dict(group)
    snapshot["expired_at"] = now.isoformat()
    snapshots[str(group["group_id"])] = snapshot
    _save_expired_snapshots(snapshots)


def get_expired_snapshot(group_id: str) -> Optional[Dict]:
    """Gibt den Snapshot einer abgelaufenen Gruppe zurück, oder None."""
    return _load_expired_snapshots().get(str(group_id))


def delete_expired_snapshot(group_id: str) -> bool:
    """Entfernt einen Snapshot. Gibt True zurück wenn gefunden."""
    snapshots = _load_expired_snapshots()
    if str(group_id) in snapshots:
        del snapshots[str(group_id)]
        _save_expired_snapshots(snapshots)
        return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# GRUPPEN-VERLAUF (Vorlagen bereits erstellter Gruppen, pro Guild)
# ─────────────────────────────────────────────────────────────────────────────
#
# Anders als die expired_snapshots (kurzlebig, 1:1 an eine abgelaufene Gruppe
# gebunden, werden nach dem Wiederherstellen gelöscht) ist der Verlauf ein
# dauerhafter Vorlagen-Speicher: Jede vom Nutzer erstellte Gruppe wird – ohne
# Spieler – als wiederverwendbare Vorlage abgelegt und bleibt erhalten, auch wenn
# die Gruppe später beendet und gelöscht wird.

def _load_history() -> Dict:
    """Lädt den Gruppen-Verlauf: { guild_id(str): [entry, ...] } (neueste zuerst)."""
    return _load_json(_HISTORY_FILE, {})


def _save_history(data: Dict) -> None:
    _save_json(_HISTORY_FILE, data)


def _history_signature(entry: Dict) -> tuple:
    """
    Struktur-Signatur einer Vorlage für die Entdoppelung: gleiches Ziel + gleiche
    Plätze + gleiche Spielerzahl im selben Channel gelten als dieselbe Vorlage
    (Termin/Kommentar dürfen abweichen).
    """
    slot_sig = tuple(
        (s.get("slot_type"), s.get("class_key"), s.get("role_key"), s.get("free_text"))
        for s in entry.get("slots", [])
    )
    goal = (entry.get("goal_custom") or entry.get("goal") or "").strip().lower()
    return (entry.get("channel_id"), goal, entry.get("player_count"), slot_sig)


def record_group_history(group: Dict) -> None:
    """
    Legt eine vom Nutzer erstellte Gruppe als wiederverwendbare Vorlage im Verlauf
    ab (ohne Spieler). Strukturgleiche Vorlagen werden zusammengeführt (die neueste
    rückt nach vorn), der Verlauf ist pro Guild auf ``GROUP_HISTORY_MAX`` begrenzt.
    """
    guild_id = group.get("guild_id")
    if guild_id is None:
        return

    now = datetime.now(timezone.utc)
    entry = {
        "template_id":  str(uuid.uuid4()),
        "recorded_at":  now.isoformat(),
        "guild_id":     guild_id,
        "channel_id":   group.get("channel_id"),
        "game_key":     group.get("game_key"),
        "goal":         group.get("goal"),
        "goal_custom":  group.get("goal_custom"),
        "player_count": group.get("player_count"),
        "slots":        reset_slots(group.get("slots", [])),   # Vorlage: keine Spieler
        "datetime":     group.get("datetime"),
        "recurrence":   group.get("recurrence", "none"),
        "comment":      group.get("comment"),
        "level_min":    group.get("level_min"),
        "level_max":    group.get("level_max"),
        "level_mode":   group.get("level_mode", "none"),
        "requirements": dict(group.get("requirements") or {}),
        "label":        resolve_goal_name(group),
    }

    data = _load_history()
    gkey = str(guild_id)
    entries = [
        e for e in data.get(gkey, [])
        if _history_signature(e) != _history_signature(entry)
    ]
    entries.insert(0, entry)
    data[gkey] = entries[:GROUP_HISTORY_MAX]
    _save_history(data)


def get_group_history(guild_id: Optional[int]) -> List[Dict]:
    """Gibt die Vorlagen einer Guild zurück (neueste zuerst), oder []."""
    if guild_id is None:
        return []
    return list(_load_history().get(str(guild_id), []))


def get_history_entry(guild_id: Optional[int], template_id: str) -> Optional[Dict]:
    """Findet eine Verlaufs-Vorlage anhand ihrer template_id, oder None."""
    for e in get_group_history(guild_id):
        if e.get("template_id") == template_id:
            return e
    return None


def delete_history_entry(guild_id: int, template_id: str) -> bool:
    """Entfernt eine Vorlage aus dem Verlauf. Gibt True zurück wenn gefunden."""
    data = _load_history()
    gkey = str(guild_id)
    before = data.get(gkey, [])
    after = [e for e in before if e.get("template_id") != template_id]
    if len(after) != len(before):
        data[gkey] = after
        _save_history(data)
        return True
    return False


def find_group_by_public_id(guild_id: int, public_id: str) -> Optional[Dict]:
    """
    Sucht eine Gruppe anhand der Gruppen-ID, wie sie im Post-Footer angezeigt wird.

    Durchsucht zuerst die aktiven Gruppen der Guild, danach die Snapshots
    abgelaufener Gruppen. Gibt die gefundene Gruppe (Dict) zurück, oder None.
    """
    pid = (public_id or "").strip().lower()
    if not pid:
        return None

    def _matches(gid: str) -> bool:
        gid = gid.lower()
        return gid == pid or gid.startswith(pid)

    # 1. Aktive Gruppen der Guild
    for group in get_guild_groups(guild_id).values():
        if _matches(str(group.get("group_id", ""))):
            return group

    # 2. Snapshots abgelaufener Gruppen (nur dieselbe Guild)
    for snap in _load_expired_snapshots().values():
        if snap.get("guild_id") != guild_id:
            continue
        if _matches(str(snap.get("group_id", ""))):
            return snap

    return None


# ─────────────────────────────────────────────────────────────────────────────
# INTERNE HELFER
# ─────────────────────────────────────────────────────────────────────────────

def _get_slot(group: Dict, slot_index: int) -> Optional[Dict]:
    """Gibt den Slot mit dem gegebenen Index zurück."""
    for slot in group["slots"]:
        if slot["slot_index"] == slot_index:
            return slot
    return None


def _waitlist_position(group: Dict, user_id: int) -> int:
    """Gibt die 1-basierte Position eines Nutzers in der Warteliste zurück."""
    for i, w in enumerate(group["waitlist"]):
        if w["user_id"] == user_id:
            return i + 1
    return -1


def _update_status(group: Dict) -> None:
    """Aktualisiert den Gruppen-Status basierend auf offenen Slots."""
    if group["status"] in ("closed", "expired", "finished"):
        return
    open_count = len(get_open_slots(group))
    group["status"] = "full" if open_count == 0 else "open"
