"""
cog.py – Haupt-Cog von Herdenprofil

Befehle (alle als Slash + Prefix nutzbar):

  Mitglieder (/profil …)
    anzeigen [member] [öffentlich]        – Server-Profil ansehen (privat/öffentlich)
    bearbeiten                            – Wizard (Infos, Geburtstag, Main, Chars …)
    geburtstag <datum>                    – Geburtstag setzen (TT.MM[.JJJJ])
    rufname / pronomen / bio              – optionale Freitext-Felder setzen
    verfuegbarkeit / social               – Verfügbarkeit bzw. Links setzen
    main [charakter]                      – Main-Charakter festlegen (→ Main-Klasse)
    spiele <liste>                        – gespielte Spiele setzen (Komma-getrennt)
    verknüpfen <spiel> <name> <server>    – Charakter suchen & verknüpfen (+ Karte)
    entfernen <spiel> <name>              – Charakterverknüpfung lösen
    chars [member] [öffentlich]           – verknüpfte Charaktere auflisten

  Jederzeit
    /char [member] [öffentlich]           – Charakterkarte(n) zeigen (eigene/fremde)
    /charsuche <spiel> <name> <server>    – beliebigen Charakter rendern (on demand)

  Admin (/herdenprofil …, benötigt „Server verwalten")
    info                                  – Einstellungen & Status
    intervall <stunden>                   – Refresh-Intervall
    sprache <locale>                      – Aion-Sprache (z. B. de-DE, en-US)
    spiel <key> <an|aus>                  – Provider aktivieren/deaktivieren
    aktualisieren <spiel> <name> <server> – Snapshot sofort neu ziehen
    debug <spiel> <name> <server>         – Rohdaten anzeigen (Kalibrierung)
    beitrittsdatum [member] [datum]       – Beitritt nachtragen/überschreiben
    panel [channel]                       – Button-Panel (Selbstbedienung) posten
    geburtstagskanal [channel]            – Channel für Geburtstags-Posts (leer = aus)
    geburtstagsrolle [rolle]              – optionale Rolle am Geburtstag (leer = keine)
    geburtstagsnachricht hinzufügen <t>   – Vorlage ({mentions}) hinzufügen
    geburtstagsnachricht liste            – alle Vorlagen anzeigen
    geburtstagsnachricht entfernen <nr>   – Vorlage per Nummer entfernen
    geburtstagsnachricht standard         – alle löschen (zurück zum Standard)
    geburtstagstest                       – Durchlauf für heute sofort ausführen
"""

from __future__ import annotations

import asyncio
import calendar
import logging
import random
import time
from datetime import datetime, timezone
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
from .providers import build_providers, provider_choices, provider_name
from .providers.base import BaseProvider, CharacterRef, GameCharacter
from .scheduler import RefreshScheduler
from .storage import Store
from .translate import ShugoTranslator
from .views import (
    ItemDetailView, OwnCharView, ProfilePanelView, ProfileWizardView, VerifyTitleView,
)

log = logging.getLogger("red.dark-cogs.herdenprofil")

# Längliches Geburtstags-Banner (transparent), wird unter der Ankündigung angehängt.
from pathlib import Path as _Path
BIRTHDAY_BANNER = _Path(__file__).parent / "assets" / "birthday_banner.png"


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
        self._itemdetail_cache: Dict[tuple, tuple] = {}  # (ref_key, slot_pos) → (detail, ts)
        # Standard-Sprache für den Hintergrund-Scheduler (Snapshots sind global).
        self.default_locale = "de-DE"
        self.scheduler = RefreshScheduler(self)

    async def cog_load(self) -> None:
        self.scheduler.start()
        # Persistente Panel-View registrieren, damit die Buttons nach einem
        # Neustart weiter funktionieren.
        self.bot.add_view(ProfilePanelView(self))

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

    async def _render_file(self, char: GameCharacter) -> Optional[discord.File]:
        buf = await cards.render_card(char, self.image_cache)
        if buf is not None:
            return discord.File(buf, filename=f"{(char.name or 'char')}.png")
        return None

    async def _profile_url(self, char: GameCharacter, guild: Optional[discord.Guild]) -> Optional[str]:
        provider = self.providers.get(char.ref.provider)
        if provider is None:
            return None
        locale = "de-DE"
        if guild is not None:
            _region, locale = await self.store.aion_region_locale(guild)
        try:
            return provider.profile_url(char, locale=locale)
        except Exception:  # noqa: BLE001
            return None

    async def _card_message(self, char: GameCharacter,
                            guild: Optional[discord.Guild] = None) -> dict:
        """Baut die Sende-Argumente für eine Charakterkarte inkl. Detail-View
        (Item-Menü, Arcana-Button, shugo-Link)."""
        url = await self._profile_url(char, guild)
        view = ItemDetailView(self, char, profile_url=url)
        if not view.children:
            view = None
        file = await self._render_file(char)
        if file is not None:
            return {"file": file, "view": view}
        return {"embed": E.character_fallback(char), "view": view}

    async def _send_card(self, ctx: commands.Context, char: GameCharacter, *,
                         ephemeral: bool = False) -> None:
        await ctx.send(ephemeral=ephemeral, **await self._card_message(char, ctx.guild))

    async def _render_arcana_card(self, guild: discord.Guild, char: GameCharacter):
        """Rendert die Arcana-Detailkarte (Set + Skills) – lädt die Arcana-Details
        (gecacht) und zeichnet sie."""
        details = []
        for it in char.arcana:
            try:
                d = await self._item_detail(guild, char.ref, it)
            except Exception:  # noqa: BLE001
                d = {}
            details.append((it, d))
        return await cards.render_arcana(char, details, self.image_cache)

    # ── Item-Details (on demand, in-memory gecacht) ───────────────────────────
    async def _item_detail(self, guild: discord.Guild, ref: CharacterRef, item) -> dict:
        key = (ref.key(), item.slot_pos)
        cached = self._itemdetail_cache.get(key)
        if cached and (time.time() - cached[1]) < 3600:
            return cached[0]
        provider = await self._get_provider(guild, ref.provider)
        if provider is None:
            raise ValueError("Spiel nicht aktiviert.")
        detail = await provider.item_detail(ref, item.item_id, item.enchant, item.slot_pos)
        self._itemdetail_cache[key] = (detail, time.time())
        return detail

    async def _item_detail_embed(self, guild: discord.Guild, detail: dict, item) -> discord.Embed:
        _region, locale = await self.store.aion_region_locale(guild)
        tr = self._get_translator(locale)

        async def L(stat_id: str, fallback: str) -> str:
            try:
                return (await tr.stat_label(stat_id)) or fallback
            except Exception:  # noqa: BLE001
                return fallback

        grade = detail.get("grade", "")
        grade_rgb = int(C.grade_color(grade).lstrip("#"), 16)
        enh = f"+{detail.get('enchant')} " if detail.get("enchant") else ""
        embed = discord.Embed(title=f"{enh}{detail.get('name') or item.name}", color=grade_rgb)
        sub = " · ".join(x for x in [detail.get("grade_name") or grade, detail.get("category")] if x)
        if sub:
            embed.description = sub

        def _signed(v: str) -> str:
            v = str(v)
            return v if v[:1] in ("+", "-") else f"+{v}"

        if detail.get("main_stats"):
            lines = []
            for s in detail["main_stats"]:
                name = await L(s["id"], s["name"])
                extra = f"  (+{s['extra']})" if s.get("extra") and s["extra"] not in ("", "0") else ""
                lines.append(f"{name}: **{s['value']}**{extra}")
            embed.add_field(name="Basiswerte", value="\n".join(lines), inline=True)
        if detail.get("sub_stats"):
            lines = [f"{await L(s['id'], s['name'])}: **{_signed(s['value'])}**"
                     for s in detail["sub_stats"]]
            embed.add_field(name="Zusätzliche Werte", value="\n".join(lines), inline=True)
        if detail.get("sub_skills"):
            lines = [f"**{s['name']}** +{s['level']}" for s in detail["sub_skills"]]
            embed.add_field(name="Fähigkeiten", value="\n".join(lines), inline=False)
        if detail.get("stones"):
            lines = [f"{await L(s['id'], s['name'])} {_signed(s['value'])}"
                     for s in detail["stones"]]
            embed.add_field(name=f"Steine ({len(detail['stones'])})", value="\n".join(lines), inline=True)
        if detail.get("god_stone"):
            gs = detail["god_stone"]
            val = f"**{gs['name']}**"
            if gs.get("desc"):
                val += f"\n{gs['desc'][:300]}"
            embed.add_field(name="Götterstein", value=val, inline=False)
        if detail.get("set"):
            st = detail["set"]
            embed.add_field(name="Set", value=f"{st['name']} ({st['count']} ausgerüstet)", inline=False)
        sb = detail.get("soul_bind")
        if sb:
            embed.set_footer(text=f"Seelenbindungsrate {sb}%")
        return embed

    async def _make_verify_view(self, guild: discord.Guild, member: discord.Member,
                                game_key: str, char: GameCharacter, *, wizard=None):
        """Erzeugt die Verifizierungs-View, falls Verifikation verlangt wird und
        der Provider sie unterstützt – sonst None (→ direkt verknüpfen)."""
        if not await self.store.verification_required(guild):
            return None
        provider = await self._get_provider(guild, game_key)
        if provider is None or not getattr(provider, "supports_verification", False):
            return None
        # Baseline: aktuell ausgerüstete Titel-IDs (frisch), gegen die wir die
        # spätere Änderung prüfen.
        try:
            baseline = await provider.equipped_title_ids(char.ref)
        except Exception:  # noqa: BLE001
            baseline = {t.title_id for t in char.titles if t.title_id}
        return VerifyTitleView(self, member, char, game_key, baseline,
                               dict(C.AION_VERIFY_TITLES), wizard=wizard)

    async def _char_from_ref(self, guild: discord.Guild, ref: CharacterRef) -> GameCharacter:
        """Lädt einen verknüpften Charakter: Snapshot bevorzugt, sonst frisch."""
        snap = await self.store.get_snapshot(ref)
        if snap is not None:
            return snap
        provider = await self._get_provider(guild, ref.provider)
        if provider is None:
            raise ValueError(f"Spiel „{ref.provider}“ ist nicht aktiviert und kein Cache vorhanden.")
        _region, locale = await self.store.aion_region_locale(guild)
        return await self._fetch_and_store(provider, ref, locale=locale)

    async def _match_own_ref(self, refs: List[CharacterRef], token: str) -> Optional[CharacterRef]:
        """Findet eine der eigenen Referenzen über den Autocomplete-Wert
        (provider|char_id) oder – bei Freitext – über den Charakternamen."""
        if "|" in token:
            provider, char_id = token.split("|", 1)
            return next((r for r in refs if r.provider == provider and r.char_id == char_id), None)
        want = token.strip().lower()
        snaps = await self.store.all_snapshots()
        for r in refs:
            snap = snaps.get(r.key())
            if snap and snap.get("name", "").lower() == want:
                return r
        return None

    # ── Autocomplete-Callbacks ────────────────────────────────────────────────
    async def _provider_autocomplete(self, interaction: discord.Interaction, current: str):
        enabled = await self.store.enabled_providers(interaction.guild)
        cur = (current or "").lower()
        out = []
        for k in enabled:
            disp = provider_name(k)
            if cur in k.lower() or cur in disp.lower():
                out.append(app_commands.Choice(name=disp, value=k))
        return out[:25]

    async def _server_autocomplete(self, interaction: discord.Interaction, current: str):
        spiel = getattr(interaction.namespace, "spiel", None)
        key = self._normalize_provider_key(spiel) if spiel else None
        if key is None:
            return []
        provider = await self._get_provider(interaction.guild, key)
        if provider is None:
            return []
        try:
            servers = await provider.servers()
        except Exception:  # noqa: BLE001
            return []
        cur = (current or "").lower()
        return [app_commands.Choice(name=s, value=s) for s in servers if cur in s.lower()][:25]

    async def _own_char_autocomplete(self, interaction: discord.Interaction, current: str):
        refs = await self.store.list_characters(interaction.user)
        snaps = await self.store.all_snapshots()
        cur = (current or "").lower()
        out = []
        for r in refs:
            raw = snaps.get(r.key())
            char = GameCharacter.from_dict(raw) if raw else None
            if char is not None and char.name:
                label = f"{char.name} · {char.server}"
            else:
                label = f"{r.char_id[:10]}… ({r.provider})"
            if cur in label.lower():
                out.append(app_commands.Choice(name=label[:100], value=f"{r.provider}|{r.char_id}"))
        return out[:25]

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
    @app_commands.describe(member="Wessen Profil? (leer = dein eigenes)",
                           öffentlich="Für alle sichtbar posten? (Standard: nur für dich)")
    async def profil_anzeigen(self, ctx: commands.Context,
                              member: Optional[discord.Member] = None,
                              öffentlich: bool = False) -> None:
        """Server-Profil ansehen (standardmäßig privat; öffentlich=an für alle)."""
        eph = not öffentlich
        member = member or ctx.author
        # Beitrittsdatum rückwirkend nachtragen (falls noch keins gespeichert).
        await self.store.ensure_joined_at(member)
        data = await self.store.profile(member)
        refs = await self.store.list_characters(member)
        mains = await self.store.main_chars(member)   # {provider: char_id}
        entries = []
        for ref in refs:
            snap = await self.store.get_snapshot(ref)
            if snap is not None:
                is_main = mains.get(ref.provider) == ref.char_id
                entries.append((snap, ref.verified, is_main))
        await ctx.send(embed=E.server_profile(member, data, entries), ephemeral=eph)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        # Beitrittsdatum direkt beim Join festhalten.
        if not member.bot:
            await self.store.ensure_joined_at(member)

    # ── Schnell-Befehle für optionale Profilfelder ────────────────────────────
    @profil.command(name="rufname")
    @app_commands.describe(text="Dein Rufname (leer = löschen)")
    async def profil_rufname(self, ctx: commands.Context, *, text: Optional[str] = None) -> None:
        """Rufname setzen."""
        await self.store.set_text_field(ctx.author, "nickname", (text or "").strip()[:32] or None)
        await ctx.send(embed=E.ok("Rufname gespeichert." if text else "Rufname gelöscht."))

    @profil.command(name="pronomen")
    @app_commands.describe(text="z. B. sie/ihr, er/ihm, they/them (leer = löschen)")
    async def profil_pronomen(self, ctx: commands.Context, *, text: Optional[str] = None) -> None:
        """Pronomen setzen."""
        await self.store.set_text_field(ctx.author, "pronouns", (text or "").strip()[:32] or None)
        await ctx.send(embed=E.ok("Pronomen gespeichert." if text else "Pronomen gelöscht."))

    @profil.command(name="bio")
    @app_commands.describe(text="Kurze Vorstellung (leer = löschen)")
    async def profil_bio(self, ctx: commands.Context, *, text: Optional[str] = None) -> None:
        """Kurze Bio setzen."""
        await self.store.set_text_field(ctx.author, "bio", (text or "").strip()[:400] or None)
        await ctx.send(embed=E.ok("Bio gespeichert." if text else "Bio gelöscht."))

    @profil.command(name="verfuegbarkeit", aliases=["verfügbarkeit"])
    @app_commands.describe(text="z. B. 'Abends ab 20 Uhr, Wochenende' (leer = löschen)")
    async def profil_verfuegbarkeit(self, ctx: commands.Context, *, text: Optional[str] = None) -> None:
        """Verfügbarkeit / Spielzeiten setzen."""
        await self.store.set_text_field(ctx.author, "availability", (text or "").strip()[:150] or None)
        await ctx.send(embed=E.ok("Verfügbarkeit gespeichert." if text else "Verfügbarkeit gelöscht."))

    @profil.command(name="social", aliases=["links"])
    @app_commands.describe(text="Social-/Streaming-Links (leer = löschen)")
    async def profil_social(self, ctx: commands.Context, *, text: Optional[str] = None) -> None:
        """Social-/Streaming-Links setzen."""
        await self.store.set_text_field(ctx.author, "socials", (text or "").strip()[:200] or None)
        await ctx.send(embed=E.ok("Links gespeichert." if text else "Links gelöscht."))

    @profil.command(name="main")
    @app_commands.describe(charakter="Charakter als Main seines Spiels markieren "
                                     "(nochmal = entfernen; leer = alle entfernen)")
    @app_commands.autocomplete(charakter=_own_char_autocomplete)
    async def profil_main(self, ctx: commands.Context, *, charakter: Optional[str] = None) -> None:
        """Main-Charakter pro Spiel markieren (⭐). Je Spiel genau einer."""
        if not charakter:
            await self.store.clear_main_char(ctx.author)
            await ctx.send(embed=E.ok("Alle Main-Markierungen (⭐) entfernt."))
            return
        refs = await self.store.list_characters(ctx.author)
        ref = await self._match_own_ref(refs, charakter)
        if ref is None:
            await ctx.send(embed=E.err("Dieser Charakter ist nicht in deinem Profil verknüpft."))
            return
        snap = await self.store.get_snapshot(ref)
        name = snap.name if snap else ref.char_id[:10]
        mains = await self.store.main_chars(ctx.author)
        if mains.get(ref.provider) == ref.char_id:
            # Bereits Main → Markierung wieder entfernen (Toggle).
            await self.store.clear_main_char(ctx.author, ref.provider)
            await ctx.send(embed=E.ok(f"⭐ Main-Markierung von **{name}** entfernt."))
        else:
            await self.store.set_main_char(ctx.author, ref.provider, ref.char_id)
            await ctx.send(embed=E.ok(
                f"⭐ **{name}** ist jetzt dein Main für **{provider_name(ref.provider)}**."))

    @profil.command(name="bearbeiten")
    async def profil_bearbeiten(self, ctx: commands.Context) -> None:
        """Profil per Wizard bearbeiten: Geburtstag, Spiele, Charaktere."""
        if ctx.interaction is None:
            await ctx.send("Bitte nutze `/profil bearbeiten` als Slash-Befehl.")
            return
        view = ProfileWizardView(self, ctx.author)
        await view.load()
        view.message = await ctx.send(embed=view.embed(), view=view, ephemeral=True)

    @profil.command(name="geburtstag")
    @app_commands.describe(datum="Format TT.MM oder TT.MM.JJJJ (leer = löschen)")
    async def profil_geburtstag(self, ctx: commands.Context, datum: Optional[str] = None) -> None:
        """Geburtstag setzen (schnell, ohne Wizard)."""
        value = (datum or "").strip() or None
        if value and not _looks_like_date(value):
            await ctx.send(embed=E.err("Bitte Format `TT.MM` oder `TT.MM.JJJJ` verwenden."))
            return
        await self.store.set_birthday(ctx.author, value)
        await ctx.send(embed=E.ok("Geburtstag gespeichert." if value else "Geburtstag gelöscht."))

    @profil.command(name="verknuepfen", aliases=["verknüpfen"])
    @app_commands.describe(spiel="Spiel (nur freigeschaltete)", name="Charaktername", server="Servername (z. B. Azphel)")
    @app_commands.autocomplete(spiel=_provider_autocomplete, server=_server_autocomplete)
    async def profil_verknuepfen(self, ctx: commands.Context, spiel: str, name: str, *, server: str) -> None:
        """Charakter suchen & mit deinem Profil verknüpfen."""
        # Gesamter Befehl privat (ephemeral), damit die Verifizierungs-Meldung
        # nicht im Chat für alle sichtbar ist. WICHTIG: ephemeral gleich beim
        # Defer setzen – ctx.typing() würde öffentlich defern.
        await ctx.defer(ephemeral=True)
        key = self._normalize_provider_key(spiel)
        if key is None:
            await ctx.send(embed=E.err(
                f"Unbekanntes Spiel. Verfügbar: {', '.join(provider_choices())}"), ephemeral=True)
            return
        try:
            char = await self._resolve_and_fetch(ctx.guild, key, name, server, force=True)
        except RateLimitError:
            await ctx.send(embed=E.err("Die Spiel-API drosselt gerade. Bitte kurz später erneut."),
                           ephemeral=True)
            return
        except ValueError as exc:
            await ctx.send(embed=E.err(str(exc)), ephemeral=True)
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("verknüpfen fehlgeschlagen")
            await ctx.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"), ephemeral=True)
            return

        # Besitz-Verifikation verlangen (falls aktiviert)?
        view = await self._make_verify_view(ctx.guild, ctx.author, key, char)
        if view is not None:
            await ctx.send(content=view.prompt_text(), view=view, ephemeral=True)
            return

        added = await self.store.add_character(ctx.author, char.ref)
        prefix = "Verknüpft" if added else "Bereits verknüpft – aktualisiert"
        await ctx.send(embed=E.ok(f"{prefix}: **{char.name}** ({char.server})."), ephemeral=True)
        await ctx.send(ephemeral=True, **await self._card_message(char, ctx.guild))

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
    @app_commands.describe(member="Wessen Charaktere? (leer = deine)",
                           öffentlich="Für alle sichtbar posten? (Standard: nur für dich)")
    async def profil_chars(self, ctx: commands.Context,
                           member: Optional[discord.Member] = None,
                           öffentlich: bool = False) -> None:
        """Verknüpfte Charaktere auflisten (standardmäßig privat)."""
        eph = not öffentlich
        member = member or ctx.author
        refs = await self.store.list_characters(member)
        if not refs:
            await ctx.send(embed=E.info("Keine Charaktere", "Noch nichts verknüpft."), ephemeral=eph)
            return
        lines = []
        for ref in refs:
            snap = await self.store.get_snapshot(ref)
            if snap:
                lines.append(f"• **{snap.name}** – {snap.char_class or '?'} · {snap.server} ({ref.provider})")
            else:
                lines.append(f"• `{ref.char_id[:12]}…` ({ref.provider}) – noch nicht geladen")
        await ctx.send(embed=E.info(f"Charaktere von {member.display_name}", "\n".join(lines)),
                       ephemeral=eph)

    # ─────────────────────────────────────────────────────────────────────────
    # /char – eigene ODER fremde Charaktere (privat/öffentlich), /charsuche – frei
    # ─────────────────────────────────────────────────────────────────────────
    @commands.hybrid_command(name="char")
    @commands.guild_only()
    @app_commands.describe(member="Wessen Charaktere? (leer = deine eigenen)",
                           öffentlich="Für alle sichtbar posten? (Standard: nur für dich)")
    async def char(self, ctx: commands.Context, member: Optional[discord.Member] = None,
                   öffentlich: bool = False) -> None:
        """Verknüpften Charakter anzeigen – deinen oder den eines anderen Spielers
        (standardmäßig privat; öffentlich=an für alle sichtbar)."""
        eph = not öffentlich
        target = member or ctx.author
        refs = await self.store.list_characters(target)

        if not refs:
            who = "Du hast" if target.id == ctx.author.id else f"{target.display_name} hat"
            await ctx.send(embed=E.info(
                "Keine Charaktere",
                f"{who} noch keine Charaktere verknüpft."), ephemeral=eph)
            return
        if len(refs) == 1:
            await self._render_own(ctx, refs[0], ephemeral=eph)
            return

        # Mehrere → Auswahlmenü (nur der Aufrufende darf wählen).
        snaps = await self.store.all_snapshots()
        whose = "deine" if target.id == ctx.author.id else f"von {target.display_name}"
        await ctx.send(content=f"Welchen Charakter {whose} möchtest du sehen?",
                       view=OwnCharView(self, refs, snaps, ctx.author, ephemeral=eph),
                       ephemeral=eph)

    async def _render_own(self, ctx: commands.Context, ref: CharacterRef, *,
                          ephemeral: bool = False) -> None:
        if ctx.interaction is not None:
            if not ctx.interaction.response.is_done():
                await ctx.defer(ephemeral=ephemeral)
            try:
                char = await self._char_from_ref(ctx.guild, ref)
            except Exception as exc:  # noqa: BLE001
                await ctx.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"), ephemeral=ephemeral)
                return
        else:
            async with ctx.typing():
                try:
                    char = await self._char_from_ref(ctx.guild, ref)
                except Exception as exc:  # noqa: BLE001
                    await ctx.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"))
                    return
        await self._send_card(ctx, char, ephemeral=ephemeral)

    # ── Button-Panel-Handler (immer privat) ───────────────────────────────────
    async def panel_show_profile(self, interaction: discord.Interaction) -> None:
        member = interaction.user
        await self.store.ensure_joined_at(member)
        data = await self.store.profile(member)
        refs = await self.store.list_characters(member)
        mains = await self.store.main_chars(member)
        entries = []
        for ref in refs:
            snap = await self.store.get_snapshot(ref)
            if snap is not None:
                entries.append((snap, ref.verified, mains.get(ref.provider) == ref.char_id))
        await interaction.response.send_message(
            embed=E.server_profile(member, data, entries), ephemeral=True)

    async def panel_edit_profile(self, interaction: discord.Interaction) -> None:
        view = ProfileWizardView(self, interaction.user)
        await view.load()
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)
        view.message = await interaction.original_response()

    async def panel_show_chars(self, interaction: discord.Interaction) -> None:
        member = interaction.user
        refs = await self.store.list_characters(member)
        if not refs:
            await interaction.response.send_message(embed=E.info(
                "Keine Charaktere",
                "Du hast noch keine Charaktere verknüpft – nutze **Profil bearbeiten**."),
                ephemeral=True)
            return
        if len(refs) == 1:
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                char = await self._char_from_ref(interaction.guild, refs[0])
            except Exception as exc:  # noqa: BLE001
                await interaction.followup.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"),
                                                ephemeral=True)
                return
            await interaction.followup.send(
                ephemeral=True, **await self._card_message(char, interaction.guild))
            return
        snaps = await self.store.all_snapshots()
        await interaction.response.send_message(
            content="Welchen Charakter möchtest du sehen?",
            view=OwnCharView(self, refs, snaps, member, ephemeral=True), ephemeral=True)

    @commands.hybrid_command(name="charsuche")
    @commands.guild_only()
    @app_commands.describe(spiel="Spiel (nur freigeschaltete)", name="Charaktername", server="Servername")
    @app_commands.autocomplete(spiel=_provider_autocomplete, server=_server_autocomplete)
    async def charsuche(self, ctx: commands.Context, spiel: str, name: str, *, server: str) -> None:
        """Beliebigen Charakter suchen & als Karte anzeigen (ohne zu verknüpfen)."""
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
                log.exception("charsuche fehlgeschlagen")
                await ctx.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"))
                return
        await self._send_card(ctx, char)

    # ─────────────────────────────────────────────────────────────────────────
    # /leaderboard – pro Spiel
    # ─────────────────────────────────────────────────────────────────────────
    async def _leaderboard_entries(self, guild: discord.Guild, provider_key: str):
        """Sammelt für diese Gilde alle gecachten Charaktere des Spiels
        (dedupliziert), zusammen mit dem jeweiligen Mitglied."""
        all_members = await self.config.all_members(guild)
        snaps = await self.store.all_snapshots()
        seen = {}
        for user_id, mdata in all_members.items():
            member = guild.get_member(user_id)
            member_name = member.display_name if member else f"User {user_id}"
            for r in mdata.get("characters", []) or []:
                ref = CharacterRef.from_dict(r)
                if ref.provider != provider_key or ref.key() in seen:
                    continue
                snap = snaps.get(ref.key())
                if not snap:
                    continue
                seen[ref.key()] = (GameCharacter.from_dict(snap), member_name, user_id)
        return list(seen.values())

    @commands.hybrid_command(name="leaderboard", aliases=["top"])
    @commands.guild_only()
    @app_commands.describe(spiel="Spiel (nur freigeschaltete)", sortierung="Wonach ranken?")
    @app_commands.autocomplete(spiel=_provider_autocomplete)
    @app_commands.choices(sortierung=[
        app_commands.Choice(name="Combat Power", value="cp"),
        app_commands.Choice(name="Gear Score", value="gs"),
    ])
    async def leaderboard(self, ctx: commands.Context, spiel: Optional[str] = None,
                          sortierung: Optional[str] = "cp") -> None:
        """Gilden-Leaderboard pro Spiel – rangiert nach Combat Power oder Gear Score."""
        enabled = await self.store.enabled_providers(ctx.guild)
        key = self._normalize_provider_key(spiel) if spiel else (
            enabled[0] if len(enabled) == 1 else None)
        if key is None or key not in enabled:
            avail = ", ".join(provider_name(k) for k in enabled) or "—"
            await ctx.send(embed=E.err(f"Bitte Spiel angeben. Freigeschaltet: {avail}"))
            return
        sort_label = "Gear Score" if sortierung == "gs" else "Combat Power"
        async with ctx.typing():
            entries = await self._leaderboard_entries(ctx.guild, key)
            if not entries:
                await ctx.send(embed=E.info(
                    "Leaderboard leer",
                    f"Für {provider_name(key)} sind noch keine Charaktere geladen. "
                    f"Füge welche über `/profil bearbeiten` hinzu."))
                return
            entries.sort(
                key=(lambda e: e[0].item_level if sortierung == "gs" else e[0].combat_power),
                reverse=True)
            top = entries[:15]
            buf = await cards.render_leaderboard(
                top, self.image_cache, game_name=provider_name(key),
                guild_name=ctx.guild.name, sort_label=sort_label, self_id=ctx.author.id)
        if buf is not None:
            await ctx.send(file=discord.File(buf, filename="leaderboard.png"))
        else:
            await ctx.send(embed=E.leaderboard(provider_name(key), top, sort_label, ctx.author.id))

    # ── Auto-Leaderboard: periodisches Posten ─────────────────────────────────
    async def _post_due_leaderboards(self) -> None:
        """Vom Scheduler aufgerufen: postet/aktualisiert alle fälligen Boards."""
        now = time.time()
        all_guilds = await self.config.all_guilds()
        for guild_id, gdata in all_guilds.items():
            lbs = gdata.get("leaderboards") or {}
            if not lbs:
                continue
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            for provider_key, cfg in list(lbs.items()):
                interval = max(C.MIN_LEADERBOARD_MINUTES, int(cfg.get("interval_minutes", 60))) * 60
                if (now - float(cfg.get("last_posted", 0.0))) < interval:
                    continue
                try:
                    await self._post_leaderboard(guild, provider_key, cfg)
                except Exception:  # noqa: BLE001
                    log.exception("Auto-Leaderboard-Post fehlgeschlagen (%s/%s)", guild_id, provider_key)

    async def _post_leaderboard(self, guild: discord.Guild, provider_key: str, cfg: dict) -> None:
        """Rendert das Board und sendet/aktualisiert die Nachricht im Channel.
        Aktualisiert last_posted/message_id danach immer, um Tight-Loops zu vermeiden."""
        channel = guild.get_channel(int(cfg.get("channel_id", 0) or 0))
        if channel is None:
            await self.store.touch_leaderboard(guild, provider_key)
            return

        sort = cfg.get("sort", "cp")
        sort_label = "Gear Score" if sort == "gs" else "Combat Power"
        entries = await self._leaderboard_entries(guild, provider_key)
        entries.sort(
            key=(lambda e: e[0].item_level if sort == "gs" else e[0].combat_power), reverse=True)
        top = entries[:15]
        if not top:
            await self.store.touch_leaderboard(guild, provider_key)
            return

        buf = await cards.render_leaderboard(
            top, self.image_cache, game_name=provider_name(provider_key),
            guild_name=guild.name, sort_label=sort_label, self_id=0)
        if buf is None:
            await self.store.touch_leaderboard(guild, provider_key)
            return

        message = None
        msg_id = cfg.get("message_id")
        if msg_id:
            try:
                message = await channel.fetch_message(int(msg_id))
            except Exception:  # noqa: BLE001 – gelöscht/unerreichbar → neu posten
                message = None
        try:
            file = discord.File(buf, filename="leaderboard.png")
            if message is not None:
                await message.edit(attachments=[file])
                new_id = message.id
            else:
                sent = await channel.send(file=file)
                new_id = sent.id
        except discord.Forbidden:
            log.warning("Keine Berechtigung für Auto-Leaderboard in #%s", getattr(channel, "name", "?"))
            await self.store.touch_leaderboard(guild, provider_key)
            return
        except Exception:  # noqa: BLE001
            log.exception("Leaderboard-Senden fehlgeschlagen")
            await self.store.touch_leaderboard(guild, provider_key)
            return
        await self.store.touch_leaderboard(guild, provider_key, message_id=new_id)

    # ── Geburtstage: täglicher Durchlauf ──────────────────────────────────────
    def _now_birthday_tz(self) -> datetime:
        """Jetzt in der konfigurierten Zeitzone (Fallback: UTC)."""
        try:
            import pytz
            return datetime.now(pytz.timezone(C.BIRTHDAY_TZ))
        except Exception:  # noqa: BLE001 – ohne pytz einfach UTC
            return datetime.now(timezone.utc)

    async def _post_due_birthdays(self) -> None:
        """Vom Scheduler aufgerufen: einmal pro Tag (ab BIRTHDAY_HOUR) je Gilde."""
        now = self._now_birthday_tz()
        if now.hour < C.BIRTHDAY_HOUR:
            return
        today_key = now.strftime("%Y-%m-%d")
        targets = _birthday_targets(now)
        all_guilds = await self.config.all_guilds()
        for guild_id, gdata in all_guilds.items():
            # Ohne Channel gibt es nichts anzukündigen – aber eine gesetzte Rolle
            # muss trotzdem täglich aufgeräumt werden.
            if not gdata.get("birthday_channel") and not gdata.get("birthday_role"):
                continue
            if gdata.get("birthday_last_run") == today_key:
                continue
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            try:
                await self._run_birthday_for_guild(guild, targets)
            except Exception:  # noqa: BLE001
                log.exception("Geburtstags-Durchlauf fehlgeschlagen (%s)", guild_id)
            await self.store.set_birthday_last_run(guild, today_key)

    async def _run_birthday_for_guild(self, guild: discord.Guild, targets: set) -> None:
        """Rolle gestriger Träger entfernen, heutige Geburtstagskinder beglücken
        (Rolle + Ankündigung). Setzt NICHT last_run (macht der Aufrufer)."""
        cfg = await self.store.birthday_config(guild)
        channel = guild.get_channel(int(cfg.get("birthday_channel") or 0) or 0)
        role_id = cfg.get("birthday_role")
        role = guild.get_role(int(role_id)) if role_id else None

        ids = await self.store.members_with_birthday(guild, targets)
        members = [m for m in (guild.get_member(uid) for uid in ids) if m is not None]
        today_ids = {m.id for m in members}

        # Rolle verwalten: gestrige Träger ohne Geburtstag entfernen, heutige setzen.
        if role is not None:
            holders = set(cfg.get("birthday_role_holders") or [])
            for uid in holders - today_ids:
                m = guild.get_member(uid)
                if m is not None and role in m.roles:
                    try:
                        await m.remove_roles(role, reason="Geburtstag vorbei")
                    except discord.HTTPException:
                        log.warning("Konnte Geburtstagsrolle nicht von %s entfernen", uid)
            for m in members:
                if role not in m.roles:
                    try:
                        await m.add_roles(role, reason="Geburtstag 🎂")
                    except discord.HTTPException:
                        log.warning("Konnte Geburtstagsrolle nicht an %s vergeben", m.id)
            await self.store.set_birthday_role_holders(guild, list(today_ids))

        # Ankündigung (nur wenn heute jemand Geburtstag hat und ein Channel da ist).
        if members and channel is not None:
            templates = cfg.get("birthday_messages") or [C.DEFAULT_BIRTHDAY_MESSAGE]
            template = random.choice(templates)
            mentions = " ".join(m.mention for m in members)
            content = (template.replace("{mentions}", mentions)
                       if "{mentions}" in template else f"{template}\n{mentions}")
            # Banner anhängen (falls vorhanden und Datei-Recht da) – erscheint als
            # länglicher „Footer" direkt unter dem Text, Pings bleiben erhalten.
            kwargs = {
                "content": content,
                "allowed_mentions": discord.AllowedMentions(
                    users=True, roles=False, everyone=False),
            }
            perms = channel.permissions_for(guild.me)
            if perms.attach_files and BIRTHDAY_BANNER.is_file():
                kwargs["file"] = discord.File(str(BIRTHDAY_BANNER), filename="birthday.png")
            try:
                await channel.send(**kwargs)
            except discord.Forbidden:
                log.warning("Keine Berechtigung für Geburtstags-Post in #%s",
                            getattr(channel, "name", "?"))
            except discord.HTTPException:
                log.exception("Geburtstags-Post fehlgeschlagen")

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
        embed.add_field(name="Besitz-Verifikation",
                        value="✅ erforderlich" if s.get("verification", True) else "aus", inline=True)
        embed.add_field(name="Bildkarte (Pillow)",
                        value="✅ verfügbar" if cards.pillow_available() else "❌ fehlt (Fallback-Embed)",
                        inline=True)
        lbs = s.get("leaderboards") or {}
        if lbs:
            lines = []
            for pkey, cfg in lbs.items():
                ch = ctx.guild.get_channel(int(cfg.get("channel_id", 0) or 0))
                sort_label = "Gear Score" if cfg.get("sort") == "gs" else "Combat Power"
                lines.append(f"**{provider_name(pkey)}** → {ch.mention if ch else '—'} "
                             f"alle {cfg.get('interval_minutes')} min ({sort_label})")
            embed.add_field(name="Auto-Leaderboards", value="\n".join(lines), inline=False)

        bday_ch = ctx.guild.get_channel(int(s.get("birthday_channel") or 0) or 0)
        bday_role = ctx.guild.get_role(int(s.get("birthday_role") or 0) or 0)
        if bday_ch or bday_role:
            n_msgs = len(s.get("birthday_messages") or [])
            msg_info = f"{n_msgs} eigene (zufällig)" if n_msgs else "Standard"
            parts = [f"Channel: {bday_ch.mention if bday_ch else '—'}",
                     f"Rolle: {bday_role.mention if bday_role else '—'}",
                     f"Nachrichten: {msg_info}",
                     f"Postzeit: ~{C.BIRTHDAY_HOUR}:00 {C.BIRTHDAY_TZ}"]
            embed.add_field(name="Geburtstage", value="\n".join(parts), inline=False)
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

    @admin.command(name="verifikation")
    @app_commands.describe(status="an oder aus")
    async def admin_verifikation(self, ctx: commands.Context, status: str) -> None:
        """Besitz-Verifikation beim Verknüpfen verlangen (an/aus)."""
        enabled = status.strip().lower() in ("an", "on", "true", "1", "ja")
        await self.store.set_verification(ctx.guild, enabled)
        await ctx.send(embed=E.ok(
            "Besitz-Verifikation ist jetzt **aktiviert** – Charaktere müssen per Titel-Nachweis "
            "bestätigt werden." if enabled else
            "Besitz-Verifikation ist jetzt **deaktiviert** – Charaktere werden ohne Nachweis verknüpft."))

    @admin.command(name="autoboard")
    @app_commands.describe(channel="Ziel-Channel für das automatische Leaderboard",
                           spiel="Spiel (nur freigeschaltete)",
                           intervall="Minuten zwischen Aktualisierungen (min. 5)",
                           sortierung="Wonach ranken?")
    @app_commands.autocomplete(spiel=_provider_autocomplete)
    @app_commands.choices(sortierung=[
        app_commands.Choice(name="Combat Power", value="cp"),
        app_commands.Choice(name="Gear Score", value="gs"),
    ])
    async def admin_autoboard(self, ctx: commands.Context, channel: discord.TextChannel,
                              spiel: Optional[str] = None, intervall: Optional[int] = None,
                              sortierung: Optional[str] = "cp") -> None:
        """Auto-Leaderboard einrichten: rendert das Board regelmäßig in einen Channel."""
        enabled = await self.store.enabled_providers(ctx.guild)
        key = self._normalize_provider_key(spiel) if spiel else (
            enabled[0] if len(enabled) == 1 else None)
        if key is None or key not in enabled:
            avail = ", ".join(provider_name(k) for k in enabled) or "—"
            await ctx.send(embed=E.err(f"Bitte Spiel angeben. Freigeschaltet: {avail}"))
            return
        perms = channel.permissions_for(ctx.guild.me)
        if not (perms.send_messages and perms.attach_files):
            await ctx.send(embed=E.err(
                f"Mir fehlt in {channel.mention} das Recht, Nachrichten/Dateien zu senden."))
            return
        minutes = intervall if intervall else C.DEFAULT_LEADERBOARD_MINUTES
        minutes = max(C.MIN_LEADERBOARD_MINUTES, int(minutes))
        await self.store.set_leaderboard(
            ctx.guild, key, channel_id=channel.id, interval_minutes=minutes, sort=sortierung)
        sort_label = "Gear Score" if sortierung == "gs" else "Combat Power"
        await ctx.send(embed=E.ok(
            f"Auto-Leaderboard für **{provider_name(key)}** in {channel.mention} "
            f"alle **{minutes} min** (nach {sort_label}). Es erscheint gleich."))
        # Sofort einmal posten (nicht auf den Tick warten).
        cfg = (await self.store.leaderboards(ctx.guild)).get(key)
        if cfg:
            try:
                await self._post_leaderboard(ctx.guild, key, cfg)
            except Exception:  # noqa: BLE001
                log.exception("Erst-Post des Auto-Leaderboards fehlgeschlagen")

    @admin.command(name="autoboardstop")
    @app_commands.describe(spiel="Spiel (leer = das einzige freigeschaltete)")
    @app_commands.autocomplete(spiel=_provider_autocomplete)
    async def admin_autoboardstop(self, ctx: commands.Context, spiel: Optional[str] = None) -> None:
        """Auto-Leaderboard für ein Spiel stoppen."""
        enabled = await self.store.enabled_providers(ctx.guild)
        key = self._normalize_provider_key(spiel) if spiel else (
            enabled[0] if len(enabled) == 1 else None)
        if key is None:
            await ctx.send(embed=E.err("Bitte Spiel angeben."))
            return
        removed = await self.store.remove_leaderboard(ctx.guild, key)
        if removed:
            await ctx.send(embed=E.ok(f"Auto-Leaderboard für **{provider_name(key)}** gestoppt."))
        else:
            await ctx.send(embed=E.err(f"Für **{provider_name(key)}** war kein Auto-Leaderboard aktiv."))

    @admin.command(name="geburtstagskanal")
    @app_commands.describe(channel="Channel für Geburtstags-Ankündigungen (leer = deaktivieren)")
    async def admin_bday_channel(self, ctx: commands.Context,
                                 channel: Optional[discord.TextChannel] = None) -> None:
        """Channel für Geburtstags-Ankündigungen setzen (oder deaktivieren)."""
        if channel is None:
            await self.store.set_birthday_channel(ctx.guild, None)
            await ctx.send(embed=E.ok("Geburtstags-Ankündigungen deaktiviert."))
            return
        perms = channel.permissions_for(ctx.guild.me)
        if not perms.send_messages:
            await ctx.send(embed=E.err(
                f"Mir fehlt in {channel.mention} das Recht, Nachrichten zu senden."))
            return
        await self.store.set_birthday_channel(ctx.guild, channel.id)
        await ctx.send(embed=E.ok(
            f"Geburtstags-Ankündigungen erscheinen jetzt in {channel.mention} "
            f"(täglich ab ~{C.BIRTHDAY_HOUR}:00 Uhr {C.BIRTHDAY_TZ})."))

    @admin.command(name="geburtstagsrolle")
    @app_commands.describe(rolle="Rolle, die Geburtstagskinder am Tag erhalten (leer = keine)")
    async def admin_bday_role(self, ctx: commands.Context,
                              rolle: Optional[discord.Role] = None) -> None:
        """Optionale Geburtstagsrolle setzen (am Folgetag automatisch entfernt)."""
        if rolle is None:
            await self.store.set_birthday_role(ctx.guild, None)
            await ctx.send(embed=E.ok("Keine Geburtstagsrolle mehr – es wird nur angekündigt."))
            return
        me = ctx.guild.me
        if not me.guild_permissions.manage_roles:
            await ctx.send(embed=E.err("Mir fehlt das Recht ‚Rollen verwalten‘."))
            return
        if rolle.is_default() or rolle.managed:
            await ctx.send(embed=E.err("Diese Rolle kann nicht manuell vergeben werden."))
            return
        if rolle >= me.top_role:
            await ctx.send(embed=E.err(
                f"{rolle.mention} liegt über meiner höchsten Rolle – ich kann sie nicht vergeben."))
            return
        await self.store.set_birthday_role(ctx.guild, rolle.id)
        await ctx.send(embed=E.ok(
            f"Geburtstagsrolle gesetzt: {rolle.mention}. Sie wird am Geburtstag vergeben "
            f"und am Folgetag wieder entfernt."))

    @admin.group(name="geburtstagsnachricht", invoke_without_command=True)
    async def admin_bday_message(self, ctx: commands.Context) -> None:
        """Geburtstags-Nachrichten verwalten (zufällige Auswahl pro Geburtstag)."""
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @admin_bday_message.command(name="hinzufügen", aliases=["add"])
    @app_commands.describe(text="Vorlage; {mentions} wird durch die Erwähnungen ersetzt")
    async def admin_bday_message_add(self, ctx: commands.Context, *, text: str) -> None:
        """Eine Geburtstags-Vorlage hinzufügen."""
        value = text.strip()
        if not value:
            await ctx.send(embed=E.err("Bitte einen Text angeben."))
            return
        count = await self.store.add_birthday_message(ctx.guild, value)
        hint = "" if "{mentions}" in value else ("\n\nℹ️ Ohne `{mentions}` werden die "
                                                 "Erwähnungen automatisch angehängt.")
        await ctx.send(embed=E.ok(
            f"Vorlage #{count} hinzugefügt:\n{value}{hint}"))

    @admin_bday_message.command(name="liste", aliases=["list"])
    async def admin_bday_message_list(self, ctx: commands.Context) -> None:
        """Alle Geburtstags-Vorlagen anzeigen."""
        msgs = await self.store.birthday_messages(ctx.guild)
        if not msgs:
            await ctx.send(embed=E.info(
                "Geburtstags-Nachrichten",
                f"Keine eigenen Vorlagen – es wird die Standard-Nachricht genutzt:\n"
                f"{C.DEFAULT_BIRTHDAY_MESSAGE}"))
            return
        lines = "\n".join(f"**{i}.** {m}" for i, m in enumerate(msgs, start=1))
        await ctx.send(embed=E.info(
            f"Geburtstags-Nachrichten ({len(msgs)})",
            f"{lines}\n\nBeim Geburtstag wird zufällig eine davon gewählt."))

    @admin_bday_message.command(name="entfernen", aliases=["del", "remove"])
    @app_commands.describe(nummer="Nummer aus der Liste (`/herdenprofil geburtstagsnachricht liste`)")
    async def admin_bday_message_del(self, ctx: commands.Context, nummer: int) -> None:
        """Eine Geburtstags-Vorlage per Nummer entfernen."""
        removed = await self.store.remove_birthday_message(ctx.guild, nummer)
        if removed is None:
            await ctx.send(embed=E.err(f"Keine Vorlage mit Nummer {nummer}."))
            return
        await ctx.send(embed=E.ok(f"Vorlage entfernt:\n{removed}"))

    @admin_bday_message.command(name="standard", aliases=["reset"])
    async def admin_bday_message_reset(self, ctx: commands.Context) -> None:
        """Alle eigenen Vorlagen löschen – zurück zur Standard-Nachricht."""
        await self.store.clear_birthday_messages(ctx.guild)
        await ctx.send(embed=E.ok(
            f"Alle Vorlagen gelöscht. Es gilt wieder die Standard-Nachricht:\n"
            f"{C.DEFAULT_BIRTHDAY_MESSAGE}"))

    @admin.command(name="geburtstagstest")
    async def admin_bday_test(self, ctx: commands.Context) -> None:
        """Geburtstags-Durchlauf für heute sofort ausführen (ignoriert Uhrzeit)."""
        cfg = await self.store.birthday_config(ctx.guild)
        if not cfg.get("birthday_channel") and not cfg.get("birthday_role"):
            await ctx.send(embed=E.err(
                "Weder Channel noch Rolle gesetzt. Zuerst `/herdenprofil geburtstagskanal`."))
            return
        now = self._now_birthday_tz()
        await self._run_birthday_for_guild(ctx.guild, _birthday_targets(now))
        await ctx.send(embed=E.ok("Geburtstags-Durchlauf für heute ausgeführt."))

    @admin.command(name="beitrittsdatum")
    @app_commands.describe(member="Mitglied (leer = alle fehlenden nachtragen)",
                           datum="TT.MM.JJJJ (leer = aus Discord übernehmen)")
    async def admin_beitrittsdatum(self, ctx: commands.Context,
                                   member: Optional[discord.Member] = None,
                                   datum: Optional[str] = None) -> None:
        """Beitrittsdatum nachtragen/überschreiben. Ohne Mitglied: alle fehlenden
        rückwirkend aus Discord befüllen."""
        if member is None:
            filled = 0
            for m in ctx.guild.members:
                if m.bot:
                    continue
                before = await self.store.config.member(m).joined_at()
                if not before:
                    if await self.store.ensure_joined_at(m):
                        filled += 1
            await ctx.send(embed=E.ok(
                f"Rückwirkend nachgetragen: {filled} Mitglied(er) ohne Beitrittsdatum."))
            return
        if datum:
            try:
                dt = datetime.strptime(datum.strip(), "%d.%m.%Y").replace(tzinfo=timezone.utc)
            except ValueError:
                await ctx.send(embed=E.err("Bitte Format `TT.MM.JJJJ` verwenden."))
                return
            await self.store.set_joined_at(member, dt.isoformat())
            await ctx.send(embed=E.ok(f"Beitrittsdatum von {member.mention} auf "
                                      f"{dt.strftime('%d.%m.%Y')} gesetzt."))
        else:
            await self.store.set_joined_at(member, None)
            iso = await self.store.ensure_joined_at(member)
            when = f"<t:{int(datetime.fromisoformat(iso).timestamp())}:D>" if iso else "—"
            await ctx.send(embed=E.ok(f"Beitrittsdatum von {member.mention} aus Discord "
                                      f"übernommen: {when}."))

    @admin.command(name="panel")
    @app_commands.describe(channel="Ziel-Channel für das Button-Panel (leer = hier)")
    async def admin_panel(self, ctx: commands.Context,
                          channel: Optional[discord.TextChannel] = None) -> None:
        """Button-Panel posten: Mein Profil / Profil bearbeiten / Meine Charaktere."""
        channel = channel or ctx.channel
        perms = channel.permissions_for(ctx.guild.me)
        if not (perms.send_messages and perms.embed_links):
            await ctx.send(embed=E.err(
                f"Mir fehlt in {channel.mention} das Recht, Embeds zu senden."))
            return
        embed = E.info(
            "🐄 Herdenprofil",
            "Verwalte dein Profil bequem per Knopfdruck – die Antworten sieht **nur du**:\n\n"
            "👤 **Mein Profil** – dein Server-Profil ansehen\n"
            "📝 **Profil bearbeiten** – Infos, Geburtstag, Main-Charakter, Spiele & Chars\n"
            "⚔️ **Meine Charaktere** – deine Charakterkarte(n) anzeigen\n\n"
            "Fremde Profile/Chars: `/profil anzeigen @name` bzw. `/char @name`.")
        try:
            await channel.send(embed=embed, view=ProfilePanelView(self))
        except discord.Forbidden:
            await ctx.send(embed=E.err(f"Senden in {channel.mention} nicht erlaubt."))
            return
        await ctx.send(embed=E.ok(f"Panel in {channel.mention} gepostet. "
                                  f"Tipp: Nachricht anpinnen."), ephemeral=True)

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


def _birthday_targets(now: datetime) -> set:
    """(Tag, Monat)-Tupel, die „heute" als Geburtstag zählen. In Nicht-Schalt-
    jahren wird der 29.02. am 28.02. mitgefeiert."""
    targets = {(now.day, now.month)}
    if now.month == 2 and now.day == 28 and not calendar.isleap(now.year):
        targets.add((29, 2))
    return targets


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
