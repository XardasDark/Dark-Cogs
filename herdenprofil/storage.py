"""
storage.py – Persistenz-Schicht über Reds Config

Datenebenen:

  Guild-Einstellungen (register_guild):
      refresh_hours      – Hintergrund-Aktualisierung je Charakter
      enabled_providers  – Liste aktiver Spiel-Keys (z. B. ["aion2"])
      aion_region        – Aion-Shard (Default "eu")
      aion_locale        – Aion-Sprache (Default "en-US")

  Server-Profil, pro Mitglied (register_member) – das "Herdenprofil":
      birthday           – "TT.MM" oder "TT.MM.JJJJ" (frei editierbar)
      games              – Liste gespielter Spiele (frei)
      characters         – Liste verknüpfter Charakter-Referenzen (ref-dicts)
      created_at / updated_at

  Charakter-Snapshots (Custom-Group CHAR_GROUP, global/spielweit):
      key = CharacterRef.key()  →  GameCharacter.to_dict()
      Mehrere Mitglieder können denselben Snapshot teilen; der Scheduler
      aktualisiert jeden Snapshot nur einmal.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import discord

from . import constants as C
from .providers.base import CharacterRef, GameCharacter


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_birthday(value: Optional[str]) -> Optional[Tuple[int, int]]:
    """Zerlegt einen gespeicherten Geburtstag ("TT.MM" oder "TT.MM.JJJJ") in
    (Tag, Monat). Gibt None zurück, wenn das Format nicht passt."""
    if not value:
        return None
    parts = str(value).split(".")
    if len(parts) < 2:
        return None
    try:
        day, month = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if 1 <= day <= 31 and 1 <= month <= 12:
        return day, month
    return None


class Store:
    """Dünne async-Zugriffsschicht auf Reds Config."""

    def __init__(self, config) -> None:
        self.config = config
        self.config.register_guild(
            refresh_hours=C.DEFAULT_REFRESH_HOURS,
            enabled_providers=["aion2"],
            aion_region="eu",
            aion_locale="de-DE",
            # Besitz-Verifikation beim Verknüpfen verlangen?
            verification=True,
            # Auto-Leaderboards: {provider_key: {channel_id, interval_minutes,
            #                     sort, message_id, last_posted}}
            leaderboards={},
            # Geburtstags-Ankündigungen
            birthday_channel=None,       # Channel-ID oder None (= aus)
            birthday_role=None,          # Rollen-ID oder None (= nur Ankündigung)
            birthday_messages=[],        # Liste von Vorlagen ({mentions}); leer = Standard
            birthday_last_run=None,      # "JJJJ-MM-TT" des letzten Tagesdurchlaufs
            birthday_role_holders=[],    # user_ids, die aktuell die Rolle von uns tragen
        )
        self.config.register_member(
            birthday=None,
            games=[],
            characters=[],
            # Freitext-Felder (alle optional)
            nickname=None,       # Rufname
            pronouns=None,       # Pronomen
            bio=None,            # kurze Vorstellung
            availability=None,   # Verfügbarkeit / Spielzeiten
            socials=None,        # Social-/Streaming-Links (Freitext)
            main_chars={},       # {provider: char_id} – je Spiel genau ein Main
            joined_at=None,      # ISO-Zeit des Gildenbeitritts (auto/rückwirkend)
            created_at=None,
            updated_at=None,
        )
        self.config.init_custom(C.CHAR_GROUP, 1)
        self.config.register_custom(C.CHAR_GROUP, data={})
        self.config.init_custom(C.TRANSLATE_GROUP, 1)
        self.config.register_custom(C.TRANSLATE_GROUP, name=None)

    # ── Guild-Einstellungen ───────────────────────────────────────────────────
    async def settings(self, guild: discord.Guild) -> Dict[str, Any]:
        return await self.config.guild(guild).all()

    async def set_refresh_hours(self, guild: discord.Guild, hours: int) -> None:
        await self.config.guild(guild).refresh_hours.set(max(C.MIN_REFRESH_HOURS, int(hours)))

    async def set_provider_enabled(self, guild: discord.Guild, key: str, enabled: bool) -> List[str]:
        async with self.config.guild(guild).enabled_providers() as providers:
            if enabled and key not in providers:
                providers.append(key)
            elif not enabled and key in providers:
                providers.remove(key)
            return list(providers)

    async def aion_region_locale(self, guild: discord.Guild) -> Tuple[str, str]:
        data = await self.config.guild(guild).all()
        return data.get("aion_region", "eu"), data.get("aion_locale", "de-DE")

    async def set_aion_locale(self, guild: discord.Guild, locale: str) -> None:
        await self.config.guild(guild).aion_locale.set(locale)

    # ── Server-Profil (pro Mitglied) ──────────────────────────────────────────
    async def profile(self, member: discord.Member) -> Dict[str, Any]:
        return await self.config.member(member).all()

    async def _touch(self, member: discord.Member) -> None:
        async with self.config.member(member).all() as data:
            if not data.get("created_at"):
                data["created_at"] = _now_iso()
            data["updated_at"] = _now_iso()

    async def set_birthday(self, member: discord.Member, value: Optional[str]) -> None:
        await self.config.member(member).birthday.set(value)
        await self._touch(member)

    async def set_games(self, member: discord.Member, games: List[str]) -> None:
        await self.config.member(member).games.set(games)
        await self._touch(member)

    # ── Freitext-Profilfelder ─────────────────────────────────────────────────
    async def set_text_field(self, member: discord.Member, field: str,
                             value: Optional[str]) -> None:
        """Setzt eins der optionalen Freitext-Felder (nickname/pronouns/bio/
        availability/socials). Leerer Wert → None (= gelöscht)."""
        valid = {"nickname", "pronouns", "bio", "availability", "socials"}
        if field not in valid:
            raise ValueError(f"Unbekanntes Feld: {field}")
        await self.config.member(member).set_raw(field, value=(value or None))
        await self._touch(member)

    async def main_chars(self, member: discord.Member) -> Dict[str, str]:
        """{provider: char_id} – je Spiel der markierte Main-Charakter."""
        return await self.config.member(member).main_chars()

    async def set_main_char(self, member: discord.Member, provider: str, char_id: str) -> None:
        """Markiert einen Charakter als Main seines Spiels (ersetzt den bisherigen)."""
        async with self.config.member(member).main_chars() as mc:
            mc[provider] = char_id
        await self._touch(member)

    async def clear_main_char(self, member: discord.Member,
                              provider: Optional[str] = None) -> None:
        """Entfernt die Main-Markierung eines Spiels (provider) oder aller (None)."""
        async with self.config.member(member).main_chars() as mc:
            if provider is None:
                mc.clear()
            else:
                mc.pop(provider, None)
        await self._touch(member)

    async def ensure_joined_at(self, member: discord.Member) -> Optional[str]:
        """Beitrittsdatum nachtragen (rückwirkend): ist noch keins gespeichert,
        wird Discords `joined_at` übernommen. Gibt den ISO-Wert zurück."""
        conf = self.config.member(member)
        cur = await conf.joined_at()
        if cur:
            return cur
        if member.joined_at is not None:
            iso = member.joined_at.isoformat()
            await conf.joined_at.set(iso)
            return iso
        return None

    async def set_joined_at(self, member: discord.Member, iso: Optional[str]) -> None:
        await self.config.member(member).joined_at.set(iso)
        await self._touch(member)

    async def list_characters(self, member: discord.Member) -> List[CharacterRef]:
        raw = await self.config.member(member).characters()
        return [CharacterRef.from_dict(r) for r in raw]

    async def add_character(self, member: discord.Member, ref: CharacterRef) -> bool:
        """Verknüpft einen Charakter. Gibt False zurück, wenn bereits verknüpft."""
        async with self.config.member(member).characters() as chars:
            if any(r.get("provider") == ref.provider and r.get("char_id") == ref.char_id
                   for r in chars):
                return False
            chars.append(ref.to_dict())
        await self._touch(member)
        return True

    async def remove_character(self, member: discord.Member, provider: str, char_id: str) -> bool:
        async with self.config.member(member).characters() as chars:
            before = len(chars)
            chars[:] = [r for r in chars
                        if not (r.get("provider") == provider and r.get("char_id") == char_id)]
            removed = len(chars) < before
        if removed:
            # War das der Main seines Spiels? Dann Markierung lösen.
            async with self.config.member(member).main_chars() as mc:
                if mc.get(provider) == char_id:
                    mc.pop(provider, None)
            await self._touch(member)
        return removed

    async def mark_verified(self, member: discord.Member, provider: str, char_id: str) -> None:
        """Setzt das verified-Flag einer bereits verknüpften Referenz."""
        async with self.config.member(member).characters() as chars:
            for r in chars:
                if r.get("provider") == provider and r.get("char_id") == char_id:
                    r["verified"] = True
        await self._touch(member)

    async def verification_required(self, guild: discord.Guild) -> bool:
        return await self.config.guild(guild).verification()

    async def set_verification(self, guild: discord.Guild, enabled: bool) -> None:
        await self.config.guild(guild).verification.set(enabled)

    # ── Charakter-Snapshots (Cache) ────────────────────────────────────────────
    async def get_snapshot(self, ref: CharacterRef) -> Optional[GameCharacter]:
        data = await self.config.custom(C.CHAR_GROUP, ref.key()).data()
        if not data:
            return None
        return GameCharacter.from_dict(data)

    async def save_snapshot(self, char: GameCharacter) -> None:
        await self.config.custom(C.CHAR_GROUP, char.ref.key()).data.set(char.to_dict())

    async def delete_snapshot(self, ref: CharacterRef) -> None:
        await self.config.custom(C.CHAR_GROUP, ref.key()).clear()

    async def all_snapshots(self) -> Dict[str, Dict[str, Any]]:
        """Gibt {ref_key: snapshot-dict} zurück. Bereits aus der Custom-Group-
        Struktur ausgepackt ({key: {"data": {...}}} → {key: {...}})."""
        raw = await self.config.custom(C.CHAR_GROUP).all()
        out: Dict[str, Dict[str, Any]] = {}
        for key, doc in (raw or {}).items():
            data = doc.get("data") if isinstance(doc, dict) else None
            if data:
                out[key] = data
        return out

    # ── Übersetzungs-Cache (ID → deutscher Name) ──────────────────────────────
    async def get_translation(self, key: str) -> Optional[str]:
        return await self.config.custom(C.TRANSLATE_GROUP, key).name()

    async def set_translation(self, key: str, name: str) -> None:
        await self.config.custom(C.TRANSLATE_GROUP, key).name.set(name)

    # ── Scheduler-Hilfen ──────────────────────────────────────────────────────
    async def all_linked_refs(self) -> List[CharacterRef]:
        """Alle über alle Gilden/Mitglieder verknüpften Charaktere (dedupliziert)."""
        seen: Dict[str, CharacterRef] = {}
        all_members = await self.config.all_members()
        for _guild_id, members in all_members.items():
            for _user_id, mdata in members.items():
                for r in mdata.get("characters", []) or []:
                    ref = CharacterRef.from_dict(r)
                    seen[ref.key()] = ref
        return list(seen.values())

    async def enabled_providers(self, guild: discord.Guild) -> List[str]:
        return await self.config.guild(guild).enabled_providers()

    # ── Auto-Leaderboards ─────────────────────────────────────────────────────
    async def leaderboards(self, guild: discord.Guild) -> Dict[str, Any]:
        return await self.config.guild(guild).leaderboards()

    async def set_leaderboard(self, guild: discord.Guild, provider: str, *,
                              channel_id: int, interval_minutes: int, sort: str) -> None:
        async with self.config.guild(guild).leaderboards() as lbs:
            prev = lbs.get(provider, {})
            keep_msg = prev.get("message_id") if prev.get("channel_id") == channel_id else None
            lbs[provider] = {
                "channel_id": channel_id,
                "interval_minutes": max(C.MIN_LEADERBOARD_MINUTES, int(interval_minutes)),
                "sort": sort,
                "message_id": keep_msg,
                "last_posted": 0.0,   # 0 ⇒ beim nächsten Tick sofort posten
            }

    async def remove_leaderboard(self, guild: discord.Guild, provider: str) -> bool:
        async with self.config.guild(guild).leaderboards() as lbs:
            return lbs.pop(provider, None) is not None

    async def touch_leaderboard(self, guild: discord.Guild, provider: str, *,
                                message_id: Optional[int] = None) -> None:
        import time
        async with self.config.guild(guild).leaderboards() as lbs:
            if provider in lbs:
                lbs[provider]["last_posted"] = time.time()
                if message_id is not None:
                    lbs[provider]["message_id"] = message_id

    # ── Geburtstage ───────────────────────────────────────────────────────────
    async def birthday_config(self, guild: discord.Guild) -> Dict[str, Any]:
        data = await self.config.guild(guild).all()
        return {k: data.get(k) for k in (
            "birthday_channel", "birthday_role", "birthday_messages",
            "birthday_last_run", "birthday_role_holders")}

    async def set_birthday_channel(self, guild: discord.Guild, channel_id: Optional[int]) -> None:
        await self.config.guild(guild).birthday_channel.set(channel_id)

    async def set_birthday_role(self, guild: discord.Guild, role_id: Optional[int]) -> None:
        await self.config.guild(guild).birthday_role.set(role_id)

    async def birthday_messages(self, guild: discord.Guild) -> List[str]:
        return await self.config.guild(guild).birthday_messages()

    async def add_birthday_message(self, guild: discord.Guild, text: str) -> int:
        """Fügt eine Vorlage hinzu und gibt die neue Gesamtanzahl zurück."""
        async with self.config.guild(guild).birthday_messages() as msgs:
            msgs.append(text)
            return len(msgs)

    async def remove_birthday_message(self, guild: discord.Guild, index: int) -> Optional[str]:
        """Entfernt die Vorlage an 1-basiertem Index. Gibt den Text zurück (oder None)."""
        async with self.config.guild(guild).birthday_messages() as msgs:
            if 1 <= index <= len(msgs):
                return msgs.pop(index - 1)
        return None

    async def clear_birthday_messages(self, guild: discord.Guild) -> None:
        await self.config.guild(guild).birthday_messages.set([])

    async def set_birthday_last_run(self, guild: discord.Guild, day_key: str) -> None:
        await self.config.guild(guild).birthday_last_run.set(day_key)

    async def set_birthday_role_holders(self, guild: discord.Guild, user_ids: List[int]) -> None:
        await self.config.guild(guild).birthday_role_holders.set(list(user_ids))

    async def members_with_birthday(self, guild: discord.Guild,
                                    targets: set) -> List[int]:
        """User-IDs aller Mitglieder, deren (Tag, Monat) in `targets` liegt."""
        out: List[int] = []
        all_members = await self.config.all_members(guild)
        for user_id, mdata in all_members.items():
            dm = _parse_birthday(mdata.get("birthday"))
            if dm is not None and dm in targets:
                out.append(user_id)
        return out
