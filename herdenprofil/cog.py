"""
cog.py – Haupt-Cog von Herdenprofil

Befehle (alle als Slash + Prefix nutzbar):

  Mitglieder (/profil …)
    anzeigen [member]                     – Server-Profil ansehen
    geburtstag <datum>                    – Geburtstag setzen (TT.MM[.JJJJ])
    spiele <liste>                        – gespielte Spiele setzen (Komma-getrennt)
    verknüpfen <spiel> <name> <server>    – Charakter suchen & verknüpfen (+ Karte)
    entfernen <spiel> <name>              – Charakterverknüpfung lösen
    chars [member]                        – verknüpfte Charaktere auflisten

  Jederzeit
    /char <spiel> <name> <server>         – Charakterkarte rendern (on demand)

  Admin (/herdenprofil …, benötigt „Server verwalten")
    info                                  – Einstellungen & Status
    intervall <stunden>                   – Refresh-Intervall
    sprache <locale>                      – Aion-Sprache (z. B. de-DE, en-US)
    spiel <key> <an|aus>                  – Provider aktivieren/deaktivieren
    aktualisieren <spiel> <name> <server> – Snapshot sofort neu ziehen
    debug <spiel> <name> <server>         – Rohdaten anzeigen (Kalibrierung)
"""

from __future__ import annotations

import asyncio
import logging
from typing import Dict, List, Optional

import discord
from discord import app_commands
from redbot.core import Config, commands
from redbot.core.bot import Red
from redbot.core.data_manager import cog_data_path

from . import constants as C
from . import embeds as E
from . import cards
from .http import HttpClient, RateLimitError
from .images import ImageCache
from .providers import build_providers, provider_choices
from .providers.base import BaseProvider, CharacterRef, GameCharacter
from .scheduler import RefreshScheduler
from .storage import Store
from .translate import ShugoTranslator

log = logging.getLogger("red.dark-cogs.herdenprofil")


class Herdenprofil(commands.Cog):
    """🐄 Herdenprofil – Server- & Charakterprofile für Gildenmitglieder."""

    __author__ = "XardasDark"
    __version__ = "0.1.0"

    def __init__(self, bot: Red) -> None:
        self.bot = bot
        self.config = Config.get_conf(self, identifier=C.CONFIG_ID, force_registration=True)
        self.store = Store(self.config)
        self.http = HttpClient()
        self.image_cache = ImageCache(self.http, cog_data_path(self) / "imgcache")
        # Default-Provider (für den Scheduler); Befehle nutzen guild-spezifische
        # Instanzen über _get_provider (gecacht, damit Server-Listen erhalten bleiben).
        self.providers: Dict[str, BaseProvider] = build_providers(self.http)
        self._provider_cache: Dict[tuple, BaseProvider] = {}
        self._translators: Dict[str, ShugoTranslator] = {}
        # Standard-Sprache für den Hintergrund-Scheduler (Snapshots sind global).
        self.default_locale = "de-DE"
        self.scheduler = RefreshScheduler(self)

    async def cog_load(self) -> None:
        self.scheduler.start()

    def cog_unload(self) -> None:
        self.scheduler.stop()
        asyncio.create_task(self.http.close())

    async def red_delete_data_for_user(self, *, requester, user_id: int) -> None:
        # Entfernt alle Mitgliedsprofile dieses Nutzers (über alle Gilden).
        all_members = await self.config.all_members()
        for guild_id, members in all_members.items():
            if user_id in members:
                guild = self.bot.get_guild(guild_id)
                if guild is not None:
                    member = guild.get_member(user_id)
                    if member is not None:
                        await self.config.member(member).clear()
                else:
                    await self.config.member_from_ids(guild_id, user_id).clear()

    # ── Provider-Zugriff ──────────────────────────────────────────────────────
    async def _get_provider(self, guild: discord.Guild, key: str) -> Optional[BaseProvider]:
        enabled = await self.store.enabled_providers(guild)
        if key not in enabled:
            return None
        region, locale = await self.store.aion_region_locale(guild)
        cache_key = (key, region, locale)
        prov = self._provider_cache.get(cache_key)
        if prov is None:
            prov = build_providers(self.http, aion_region=region, aion_locale=locale).get(key)
            if prov is not None:
                self._provider_cache[cache_key] = prov
        return prov

    def _normalize_provider_key(self, spiel: str) -> Optional[str]:
        s = spiel.strip().lower().replace(" ", "")
        aliases = {"aion": "aion2", "aion2": "aion2"}
        return aliases.get(s, s if s in self.providers else None)

    def _get_translator(self, locale: str) -> ShugoTranslator:
        t = self._translators.get(locale)
        if t is None:
            t = ShugoTranslator(self.http, self.store, locale=locale)
            self._translators[locale] = t
        return t

    async def _fetch_and_store(
        self, provider: BaseProvider, ref: CharacterRef, *, locale: str
    ) -> GameCharacter:
        """Lädt einen Snapshot, lokalisiert Item-/Titelnamen (außer bei Englisch)
        und speichert ihn. Zentraler Pfad für Befehle und Scheduler."""
        char = await provider.fetch(ref)
        if not locale.lower().startswith("en"):
            try:
                await self._get_translator(locale).localize(char)
            except Exception:  # noqa: BLE001 – Fallback auf englische Namen
                log.exception("Lokalisierung fehlgeschlagen")
        await self.store.save_snapshot(char)
        return char

    # ── Charakter laden (Cache-aware) ─────────────────────────────────────────
    async def _resolve_and_fetch(
        self, guild: discord.Guild, key: str, name: str, server: str, *, force: bool = False
    ) -> GameCharacter:
        provider = await self._get_provider(guild, key)
        if provider is None:
            raise ValueError(f"Spiel „{key}“ ist auf diesem Server nicht aktiviert.")
        refs = await provider.search(name, server)
        if not refs:
            raise ValueError(f"Kein Charakter „{name}“ auf „{server}“ gefunden.")
        # Exakten Namenstreffer bevorzugen (sonst erster Treffer).
        ref = refs[0]
        _region, locale = await self.store.aion_region_locale(guild)
        if not force:
            snap = await self.store.get_snapshot(ref)
            if snap is not None and snap.age_seconds() < C.LIVE_CACHE_SECONDS:
                return snap
        return await self._fetch_and_store(provider, ref, locale=locale)

    async def _send_card(self, ctx: commands.Context, char: GameCharacter) -> None:
        buf = await cards.render_card(char, self.image_cache)
        if buf is not None:
            file = discord.File(buf, filename=f"{(char.name or 'char')}.png")
            await ctx.send(file=file)
        else:
            await ctx.send(embed=E.character_fallback(char))

    # ─────────────────────────────────────────────────────────────────────────
    # /profil
    # ─────────────────────────────────────────────────────────────────────────
    @commands.hybrid_group(name="profil", with_app_command=True)
    @commands.guild_only()
    async def profil(self, ctx: commands.Context) -> None:
        """Server- & Charakterprofil."""
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @profil.command(name="anzeigen")
    @app_commands.describe(member="Wessen Profil? (leer = dein eigenes)")
    async def profil_anzeigen(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Server-Profil ansehen."""
        member = member or ctx.author
        data = await self.store.profile(member)
        refs = await self.store.list_characters(member)
        chars: List[GameCharacter] = []
        for ref in refs:
            snap = await self.store.get_snapshot(ref)
            if snap is not None:
                chars.append(snap)
        await ctx.send(embed=E.server_profile(member, data, chars))

    @profil.command(name="geburtstag")
    @app_commands.describe(datum="Format TT.MM oder TT.MM.JJJJ (leer = löschen)")
    async def profil_geburtstag(self, ctx: commands.Context, datum: Optional[str] = None) -> None:
        """Geburtstag setzen."""
        value = (datum or "").strip() or None
        if value and not _looks_like_date(value):
            await ctx.send(embed=E.err("Bitte Format `TT.MM` oder `TT.MM.JJJJ` verwenden."))
            return
        await self.store.set_birthday(ctx.author, value)
        await ctx.send(embed=E.ok("Geburtstag gespeichert." if value else "Geburtstag gelöscht."))

    @profil.command(name="spiele")
    @app_commands.describe(liste="Spiele, Komma-getrennt (z. B. Aion 2, WoW, FFXIV)")
    async def profil_spiele(self, ctx: commands.Context, *, liste: str = "") -> None:
        """Gespielte Spiele setzen."""
        games = [g.strip() for g in liste.split(",") if g.strip()]
        await self.store.set_games(ctx.author, games)
        await ctx.send(embed=E.ok(f"{len(games)} Spiel(e) gespeichert." if games else "Spiele-Liste geleert."))

    @profil.command(name="verknuepfen", aliases=["verknüpfen"])
    @app_commands.describe(spiel="z. B. aion2", name="Charaktername", server="Servername (z. B. Azphel)")
    async def profil_verknuepfen(self, ctx: commands.Context, spiel: str, name: str, *, server: str) -> None:
        """Charakter suchen & mit deinem Profil verknüpfen."""
        key = self._normalize_provider_key(spiel)
        if key is None:
            await ctx.send(embed=E.err(f"Unbekanntes Spiel. Verfügbar: {', '.join(provider_choices())}"))
            return
        async with ctx.typing():
            try:
                char = await self._resolve_and_fetch(ctx.guild, key, name, server, force=True)
            except RateLimitError:
                await ctx.send(embed=E.err("Die Spiel-API drosselt gerade. Bitte kurz später erneut."))
                return
            except ValueError as exc:
                await ctx.send(embed=E.err(str(exc)))
                return
            except Exception as exc:  # noqa: BLE001
                log.exception("verknüpfen fehlgeschlagen")
                await ctx.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"))
                return
            added = await self.store.add_character(ctx.author, char.ref)
        prefix = "Verknüpft" if added else "Bereits verknüpft – aktualisiert"
        await ctx.send(embed=E.ok(f"{prefix}: **{char.name}** ({char.server})."))
        await self._send_card(ctx, char)

    @profil.command(name="entfernen")
    @app_commands.describe(spiel="z. B. aion2", name="Charaktername")
    async def profil_entfernen(self, ctx: commands.Context, spiel: str, *, name: str) -> None:
        """Charakterverknüpfung lösen."""
        key = self._normalize_provider_key(spiel)
        if key is None:
            await ctx.send(embed=E.err("Unbekanntes Spiel."))
            return
        refs = await self.store.list_characters(ctx.author)
        target = None
        for ref in refs:
            if ref.provider != key:
                continue
            snap = await self.store.get_snapshot(ref)
            if snap and snap.name.lower() == name.strip().lower():
                target = ref
                break
        if target is None:
            await ctx.send(embed=E.err(f"Kein verknüpfter Charakter „{name}“ gefunden."))
            return
        await self.store.remove_character(ctx.author, target.provider, target.char_id)
        await ctx.send(embed=E.ok(f"Verknüpfung zu **{name}** gelöst."))

    @profil.command(name="chars")
    @app_commands.describe(member="Wessen Charaktere? (leer = deine)")
    async def profil_chars(self, ctx: commands.Context, member: Optional[discord.Member] = None) -> None:
        """Verknüpfte Charaktere auflisten."""
        member = member or ctx.author
        refs = await self.store.list_characters(member)
        if not refs:
            await ctx.send(embed=E.info("Keine Charaktere", "Noch nichts verknüpft."))
            return
        lines = []
        for ref in refs:
            snap = await self.store.get_snapshot(ref)
            if snap:
                lines.append(f"• **{snap.name}** – {snap.char_class or '?'} · {snap.server} ({ref.provider})")
            else:
                lines.append(f"• `{ref.char_id[:12]}…` ({ref.provider}) – noch nicht geladen")
        await ctx.send(embed=E.info(f"Charaktere von {member.display_name}", "\n".join(lines)))

    # ─────────────────────────────────────────────────────────────────────────
    # /char (on demand)
    # ─────────────────────────────────────────────────────────────────────────
    @commands.hybrid_command(name="char")
    @commands.guild_only()
    @app_commands.describe(spiel="z. B. aion2", name="Charaktername", server="Servername")
    async def char(self, ctx: commands.Context, spiel: str, name: str, *, server: str) -> None:
        """Charakterkarte rendern (ohne zu verknüpfen)."""
        key = self._normalize_provider_key(spiel)
        if key is None:
            await ctx.send(embed=E.err(f"Unbekanntes Spiel. Verfügbar: {', '.join(provider_choices())}"))
            return
        async with ctx.typing():
            try:
                char = await self._resolve_and_fetch(ctx.guild, key, name, server)
            except RateLimitError:
                await ctx.send(embed=E.err("Die Spiel-API drosselt gerade. Bitte kurz später erneut."))
                return
            except ValueError as exc:
                await ctx.send(embed=E.err(str(exc)))
                return
            except Exception as exc:  # noqa: BLE001
                log.exception("char fehlgeschlagen")
                await ctx.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"))
                return
        await self._send_card(ctx, char)

    # ─────────────────────────────────────────────────────────────────────────
    # /herdenprofil (Admin)
    # ─────────────────────────────────────────────────────────────────────────
    @commands.hybrid_group(name="herdenprofil")
    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    @app_commands.default_permissions(manage_guild=True)
    async def admin(self, ctx: commands.Context) -> None:
        """Verwaltung von Herdenprofil."""
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @admin.command(name="info")
    async def admin_info(self, ctx: commands.Context) -> None:
        """Einstellungen & Status anzeigen."""
        s = await self.store.settings(ctx.guild)
        refs = await self.store.all_linked_refs()
        embed = E.info("Herdenprofil – Einstellungen")
        embed.add_field(name="Refresh-Intervall", value=f"{s.get('refresh_hours')} h", inline=True)
        embed.add_field(name="Aktive Spiele", value=", ".join(s.get("enabled_providers", [])) or "—", inline=True)
        embed.add_field(name="Aion Region/Sprache",
                        value=f"{s.get('aion_region')} / {s.get('aion_locale')}", inline=True)
        embed.add_field(name="Verknüpfte Charaktere (gesamt)", value=str(len(refs)), inline=True)
        embed.add_field(name="Bildkarte (Pillow)",
                        value="✅ verfügbar" if cards.pillow_available() else "❌ fehlt (Fallback-Embed)",
                        inline=True)
        await ctx.send(embed=embed)

    @admin.command(name="intervall")
    @app_commands.describe(stunden="Stunden zwischen automatischen Aktualisierungen")
    async def admin_intervall(self, ctx: commands.Context, stunden: int) -> None:
        """Refresh-Intervall setzen."""
        await self.store.set_refresh_hours(ctx.guild, stunden)
        await ctx.send(embed=E.ok(f"Refresh-Intervall auf {max(C.MIN_REFRESH_HOURS, stunden)} h gesetzt."))

    @admin.command(name="sprache")
    @app_commands.describe(locale="Aion-Sprache, z. B. de-DE, en-US, fr-FR")
    async def admin_sprache(self, ctx: commands.Context, locale: str) -> None:
        """Aion-Sprache setzen (betrifft Item-/Titelnamen)."""
        await self.store.set_aion_locale(ctx.guild, locale.strip())
        self._provider_cache.clear()
        await ctx.send(embed=E.ok(f"Aion-Sprache auf `{locale.strip()}` gesetzt."))

    @admin.command(name="spiel")
    @app_commands.describe(key="Provider-Key (z. B. aion2)", status="an oder aus")
    async def admin_spiel(self, ctx: commands.Context, key: str, status: str) -> None:
        """Provider aktivieren/deaktivieren."""
        key = key.strip().lower()
        if key not in self.providers:
            await ctx.send(embed=E.err(f"Unbekannter Provider. Verfügbar: {', '.join(provider_choices())}"))
            return
        enabled = status.strip().lower() in ("an", "on", "true", "1", "ja")
        result = await self.store.set_provider_enabled(ctx.guild, key, enabled)
        await ctx.send(embed=E.ok(f"Aktive Spiele: {', '.join(result) or '—'}"))

    @admin.command(name="aktualisieren")
    @app_commands.describe(spiel="z. B. aion2", name="Charaktername", server="Servername")
    async def admin_aktualisieren(self, ctx: commands.Context, spiel: str, name: str, *, server: str) -> None:
        """Snapshot eines Charakters sofort neu ziehen."""
        key = self._normalize_provider_key(spiel)
        if key is None:
            await ctx.send(embed=E.err("Unbekanntes Spiel."))
            return
        async with ctx.typing():
            try:
                char = await self._resolve_and_fetch(ctx.guild, key, name, server, force=True)
            except Exception as exc:  # noqa: BLE001
                await ctx.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"))
                return
        await ctx.send(embed=E.ok(f"**{char.name}** aktualisiert (CP {char.combat_power})."))

    @admin.command(name="debug")
    @app_commands.describe(spiel="z. B. aion2", name="Charaktername", server="Servername")
    async def admin_debug(self, ctx: commands.Context, spiel: str, name: str, *, server: str) -> None:
        """Rohdaten anzeigen – zur Kalibrierung nach API-Änderungen."""
        key = self._normalize_provider_key(spiel)
        if key is None:
            await ctx.send(embed=E.err("Unbekanntes Spiel."))
            return
        provider = await self._get_provider(ctx.guild, key)
        if provider is None:
            await ctx.send(embed=E.err("Spiel nicht aktiviert."))
            return
        async with ctx.typing():
            try:
                refs = await provider.search(name, server)
                if not refs:
                    await ctx.send(embed=E.err("Kein Treffer."))
                    return
                char = await provider.fetch(refs[0])
            except Exception as exc:  # noqa: BLE001
                await ctx.send(embed=E.err(f"Fehler: {exc}"))
                return
        summary = (
            f"name={char.name!r}\nclass={char.char_class!r}\nfaction={char.faction!r}\n"
            f"cp={char.combat_power}\nlevel={char.level}\nguild={char.guild!r}\n"
            f"title={char.title!r}\nequip={len(char.equipment)} arcana={len(char.arcana)}\n"
            f"pet={bool(char.pet)} wings={bool(char.wings)}\nportrait={char.portrait_url!r}"
        )
        await ctx.send(f"```\n{summary[:1800]}\n```")


def _looks_like_date(value: str) -> bool:
    parts = value.split(".")
    if len(parts) not in (2, 3):
        return False
    try:
        day, month = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return False
    if len(parts) == 3:
        try:
            int(parts[2])
        except ValueError:
            return False
    return True
