"""
views.py – Interaktive Komponenten (Wizard, Modals, Select-Menüs)

  ProfileWizardView   – /profil bearbeiten: Infos, Geburtstag, Main, Spiele, Chars
  ProfileInfoModal    – Rufname/Pronomen/Verfügbarkeit/Bio/Links in einem Modal
  BirthdayModal       – Geburtstag eingeben
  AddCharModal        – Charaktername + Server eingeben (Spiel vorab gewählt)
  GamesView/Select    – Mehrfachauswahl der gespielten Spiele (nur freigeschaltete)
  AddCharGameView     – Spielauswahl vor dem Hinzufügen (nur freigeschaltete)
  RemoveCharView      – verknüpften Charakter entfernen
  OwnCharView/Select  – /char: Charakter (eigen/fremd) zum Rendern auswählen

Alle Selects zeigen ausschließlich die auf dem Server freigeschalteten Spiele.
"""

from __future__ import annotations

import logging
from typing import List, Optional

import discord

from . import constants as C
from . import embeds as E
from .providers import provider_name
from .providers.base import CharacterRef, GameCharacter

log = logging.getLogger("red.dark-cogs.herdenprofil.views")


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
    if len(parts) == 3 and not parts[2].isdigit():
        return False
    return True


def _ref_label(ref: CharacterRef, char: Optional[GameCharacter]) -> str:
    if char is not None and char.name:
        return f"{char.name} · {char.server or ref.server}"[:100]
    return f"{ref.char_id[:10]}… ({ref.provider})"[:100]


# ─────────────────────────────────────────────────────────────────────────────
# Modals
# ─────────────────────────────────────────────────────────────────────────────
class BirthdayModal(discord.ui.Modal, title="Geburtstag"):
    value = discord.ui.TextInput(
        label="Geburtstag (TT.MM oder TT.MM.JJJJ)",
        placeholder="z. B. 24.12 oder 24.12.1990",
        required=False, max_length=10,
    )

    def __init__(self, wizard: "ProfileWizardView") -> None:
        super().__init__()
        self.wizard = wizard

    async def on_submit(self, interaction: discord.Interaction) -> None:
        v = str(self.value).strip() or None
        if v and not _looks_like_date(v):
            await interaction.response.send_message(
                embed=E.err("Bitte Format `TT.MM` oder `TT.MM.JJJJ` verwenden."), ephemeral=True)
            return
        await self.wizard.cog.store.set_birthday(self.wizard.member, v)
        await self.wizard.load()
        await interaction.response.edit_message(embed=self.wizard.embed(), view=self.wizard)


class ProfileInfoModal(discord.ui.Modal, title="Profil-Infos"):
    """Sammel-Modal für alle optionalen Freitext-Felder (vorausgefüllt)."""

    def __init__(self, wizard: "ProfileWizardView") -> None:
        super().__init__()
        self.wizard = wizard
        d = wizard.data
        self.nickname = discord.ui.TextInput(
            label="Rufname", required=False, max_length=32,
            default=d.get("nickname") or "")
        self.pronouns = discord.ui.TextInput(
            label="Pronomen", required=False, max_length=32,
            placeholder="z. B. sie/ihr, er/ihm, they/them",
            default=d.get("pronouns") or "")
        self.availability = discord.ui.TextInput(
            label="Verfügbarkeit", required=False, max_length=150,
            placeholder="z. B. Abends ab 20 Uhr, Wochenende",
            default=d.get("availability") or "")
        self.bio = discord.ui.TextInput(
            label="Über mich", style=discord.TextStyle.paragraph, required=False,
            max_length=400, default=d.get("bio") or "")
        self.socials = discord.ui.TextInput(
            label="Links (Twitch/YouTube/…)", style=discord.TextStyle.paragraph,
            required=False, max_length=200, default=d.get("socials") or "")
        for item in (self.nickname, self.pronouns, self.availability, self.bio, self.socials):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        store = self.wizard.cog.store
        m = self.wizard.member
        await store.set_text_field(m, "nickname", str(self.nickname).strip() or None)
        await store.set_text_field(m, "pronouns", str(self.pronouns).strip() or None)
        await store.set_text_field(m, "availability", str(self.availability).strip() or None)
        await store.set_text_field(m, "bio", str(self.bio).strip() or None)
        await store.set_text_field(m, "socials", str(self.socials).strip() or None)
        await self.wizard.load()
        await interaction.response.edit_message(embed=self.wizard.embed(), view=self.wizard)


class AddCharModal(discord.ui.Modal, title="Charakter hinzufügen"):
    name = discord.ui.TextInput(label="Charaktername", required=True, max_length=40)
    server = discord.ui.TextInput(label="Server", placeholder="z. B. Azphel", required=True, max_length=40)

    def __init__(self, wizard: "ProfileWizardView", game_key: str) -> None:
        super().__init__(title=f"Charakter hinzufügen – {provider_name(game_key)}")
        self.wizard = wizard
        self.game_key = game_key

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        cog = self.wizard.cog
        try:
            char = await cog._resolve_and_fetch(
                self.wizard.guild, self.game_key, str(self.name), str(self.server), force=True)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"), ephemeral=True)
            return

        # Besitz-Verifikation verlangen (falls aktiviert)?
        view = await cog._make_verify_view(
            self.wizard.guild, self.wizard.member, self.game_key, char, wizard=self.wizard)
        if view is not None:
            await interaction.followup.send(content=view.prompt_text(), view=view, ephemeral=True)
            return

        added = await cog.store.add_character(self.wizard.member, char.ref)
        prefix = "Verknüpft" if added else "Bereits verknüpft – aktualisiert"
        await interaction.followup.send(
            content=f"✅ {prefix}: **{char.name}**", ephemeral=True,
            **await cog._card_message(char, self.wizard.guild))
        await self.wizard.refresh()


# ─────────────────────────────────────────────────────────────────────────────
# Select-Menüs
# ─────────────────────────────────────────────────────────────────────────────
class GamesSelect(discord.ui.Select):
    def __init__(self, wizard: "ProfileWizardView") -> None:
        self.wizard = wizard
        current = set(wizard.data.get("games") or [])
        options = [
            discord.SelectOption(label=provider_name(k), value=k,
                                 default=(provider_name(k) in current))
            for k in wizard.enabled
        ]
        super().__init__(placeholder="Spiele wählen, die du spielst …",
                         min_values=0, max_values=len(options) or 1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        games = [provider_name(v) for v in self.values]
        await self.wizard.cog.store.set_games(self.wizard.member, games)
        await interaction.response.edit_message(
            content=f"✅ Gespeichert: {', '.join(games) if games else '—'}", view=None)
        await self.wizard.refresh()


class GamesView(discord.ui.View):
    def __init__(self, wizard: "ProfileWizardView") -> None:
        super().__init__(timeout=120)
        self.add_item(GamesSelect(wizard))


class AddCharGameSelect(discord.ui.Select):
    def __init__(self, wizard: "ProfileWizardView") -> None:
        self.wizard = wizard
        options = [discord.SelectOption(label=provider_name(k), value=k) for k in wizard.enabled]
        super().__init__(placeholder="Für welches Spiel? …", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(AddCharModal(self.wizard, self.values[0]))


class AddCharGameView(discord.ui.View):
    def __init__(self, wizard: "ProfileWizardView") -> None:
        super().__init__(timeout=120)
        self.add_item(AddCharGameSelect(wizard))


class RemoveCharSelect(discord.ui.Select):
    def __init__(self, wizard: "ProfileWizardView") -> None:
        self.wizard = wizard
        options = [
            discord.SelectOption(label=_ref_label(r, snap), value=f"{r.provider}|{r.char_id}")
            for r, snap in wizard.chars[:25]
        ]
        super().__init__(placeholder="Charakter entfernen …", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        provider, char_id = self.values[0].split("|", 1)
        await self.wizard.cog.store.remove_character(self.wizard.member, provider, char_id)
        await interaction.response.edit_message(content="✅ Charakter entfernt.", view=None)
        await self.wizard.refresh()


class RemoveCharView(discord.ui.View):
    def __init__(self, wizard: "ProfileWizardView") -> None:
        super().__init__(timeout=120)
        self.add_item(RemoveCharSelect(wizard))


class MainCharSelect(discord.ui.Select):
    """Markiert einen Charakter als Main seines Spiels (⭐). Je Spiel genau einer;
    aktuelle Mains sind mit ⭐ im Label gekennzeichnet."""

    def __init__(self, wizard: "ProfileWizardView") -> None:
        self.wizard = wizard
        mains = wizard.data.get("main_chars") or {}
        options = [discord.SelectOption(label="— alle Markierungen entfernen —",
                                        value="__none__")]
        for r, char in wizard.chars[:24]:
            is_main = mains.get(r.provider) == r.char_id
            label = ("⭐ " if is_main else "") + _ref_label(r, char)
            options.append(discord.SelectOption(label=label[:100], value=f"{r.provider}|{r.char_id}"))
        super().__init__(placeholder="Main-Charakter wählen …",
                         min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        store = self.wizard.cog.store
        val = self.values[0]
        if val == "__none__":
            await store.clear_main_char(self.wizard.member)
            msg = "✅ Alle Main-Markierungen entfernt."
        else:
            provider, char_id = val.split("|", 1)
            mains = await store.main_chars(self.wizard.member)
            if mains.get(provider) == char_id:          # Toggle: war schon Main
                await store.clear_main_char(self.wizard.member, provider)
                msg = "✅ Main-Markierung entfernt."
            else:
                await store.set_main_char(self.wizard.member, provider, char_id)
                msg = "✅ Main-Charakter gespeichert."
        await interaction.response.edit_message(content=msg, view=None)
        await self.wizard.refresh()


class MainCharView(discord.ui.View):
    def __init__(self, wizard: "ProfileWizardView") -> None:
        super().__init__(timeout=120)
        self.add_item(MainCharSelect(wizard))


# ─────────────────────────────────────────────────────────────────────────────
# Wizard
# ─────────────────────────────────────────────────────────────────────────────
class ProfileWizardView(discord.ui.View):
    def __init__(self, cog, member: discord.Member) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.member = member
        self.guild = member.guild
        self.message: Optional[discord.Message] = None
        self.data: dict = {}
        self.chars: List = []          # Liste[(CharacterRef, snap-dict|None)]
        self.enabled: List[str] = []

    async def load(self) -> None:
        self.data = await self.cog.store.profile(self.member)
        refs = await self.cog.store.list_characters(self.member)
        snaps = await self.cog.store.all_snapshots()
        self.chars = []
        for r in refs:
            raw = snaps.get(r.key())
            self.chars.append((r, GameCharacter.from_dict(raw) if raw else None))
        self.enabled = await self.cog.store.enabled_providers(self.guild)

    def embed(self) -> discord.Embed:
        e = discord.Embed(title=f"Profil bearbeiten – {self.member.display_name}",
                          color=C.COLOR_BRAND)
        e.set_thumbnail(url=self.member.display_avatar.url)
        if self.data.get("nickname"):
            e.add_field(name="Rufname", value=self.data["nickname"], inline=True)
        if self.data.get("pronouns"):
            e.add_field(name="Pronomen", value=self.data["pronouns"], inline=True)
        e.add_field(name="Geburtstag", value=self.data.get("birthday") or "—", inline=True)
        games = self.data.get("games") or []
        e.add_field(name="Spiele", value=", ".join(games) if games else "—", inline=True)
        if self.data.get("availability"):
            e.add_field(name="Verfügbarkeit", value=self.data["availability"], inline=True)
        if self.data.get("bio"):
            e.add_field(name="Über mich", value=self.data["bio"], inline=False)
        if self.data.get("socials"):
            e.add_field(name="Links", value=self.data["socials"], inline=False)
        if self.chars:
            mains = self.data.get("main_chars") or {}
            lines = []
            for r, char in self.chars:
                star = "⭐ " if mains.get(r.provider) == r.char_id else ""
                mark = " ✅" if getattr(r, "verified", False) else ""
                if char is not None and char.name:
                    lines.append(f"• {star}**{char.name}** · {char.server or ''} ({r.provider}){mark}")
                else:
                    lines.append(f"• {star}`{r.char_id[:10]}…` ({r.provider}){mark}")
            e.add_field(name="Charaktere", value="\n".join(lines), inline=False)
        else:
            e.add_field(name="Charaktere", value="— noch keine verknüpft —", inline=False)
        e.set_footer(text="Bearbeite dein Profil über die Buttons unten.")
        return e

    async def refresh(self) -> None:
        await self.load()
        if self.message is not None:
            try:
                await self.message.edit(embed=self.embed(), view=self)
            except Exception:  # noqa: BLE001
                pass

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.member.id:
            await interaction.response.send_message("Das ist nicht dein Profil.", ephemeral=True)
            return False
        return True

    # ── Buttons ───────────────────────────────────────────────────────────────
    @discord.ui.button(label="Infos", emoji="📝", style=discord.ButtonStyle.secondary)
    async def btn_info(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ProfileInfoModal(self))

    @discord.ui.button(label="Geburtstag", emoji="🎂", style=discord.ButtonStyle.secondary)
    async def btn_birthday(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(BirthdayModal(self))

    @discord.ui.button(label="Main-Charakter", emoji="⭐", style=discord.ButtonStyle.secondary)
    async def btn_main(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self.chars:
            await interaction.response.send_message(
                embed=E.err("Du hast noch keine Charaktere verknüpft."), ephemeral=True)
            return
        await interaction.response.send_message(
            content="Welcher ist dein Main-Charakter?", view=MainCharView(self), ephemeral=True)

    @discord.ui.button(label="Spiele", emoji="🎮", style=discord.ButtonStyle.secondary)
    async def btn_games(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self.enabled:
            await interaction.response.send_message(
                embed=E.err("Auf diesem Server ist kein Spiel freigeschaltet."), ephemeral=True)
            return
        await interaction.response.send_message(
            content="Welche Spiele spielst du?", view=GamesView(self), ephemeral=True)

    @discord.ui.button(label="Charakter hinzufügen", emoji="➕", style=discord.ButtonStyle.primary)
    async def btn_add(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self.enabled:
            await interaction.response.send_message(
                embed=E.err("Auf diesem Server ist kein Spiel freigeschaltet."), ephemeral=True)
            return
        if len(self.enabled) == 1:
            await interaction.response.send_modal(AddCharModal(self, self.enabled[0]))
        else:
            await interaction.response.send_message(
                content="Für welches Spiel?", view=AddCharGameView(self), ephemeral=True)

    @discord.ui.button(label="Charakter entfernen", emoji="➖", style=discord.ButtonStyle.secondary)
    async def btn_remove(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self.chars:
            await interaction.response.send_message(
                embed=E.err("Du hast keine Charaktere verknüpft."), ephemeral=True)
            return
        await interaction.response.send_message(
            content="Welchen Charakter entfernen?", view=RemoveCharView(self), ephemeral=True)

    async def on_timeout(self) -> None:
        if self.message is not None:
            try:
                await self.message.edit(view=None)
            except Exception:  # noqa: BLE001
                pass


# ─────────────────────────────────────────────────────────────────────────────
# /char – eigene Charaktere auswählen
# ─────────────────────────────────────────────────────────────────────────────
class OwnCharSelect(discord.ui.Select):
    def __init__(self, cog, refs: List[CharacterRef], snaps: dict, *,
                 ephemeral: bool = False) -> None:
        self.cog = cog
        self.refs = refs
        self.ephemeral = ephemeral
        options = []
        for r in refs[:25]:
            raw = snaps.get(r.key())
            char = GameCharacter.from_dict(raw) if raw else None
            options.append(discord.SelectOption(label=_ref_label(r, char),
                                                value=f"{r.provider}|{r.char_id}"))
        super().__init__(placeholder="Charakter wählen …",
                         min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=self.ephemeral)
        provider, char_id = self.values[0].split("|", 1)
        ref = next((r for r in self.refs if r.provider == provider and r.char_id == char_id), None)
        if ref is None:
            await interaction.followup.send(embed=E.err("Charakter nicht gefunden."),
                                            ephemeral=self.ephemeral)
            return
        try:
            char = await self.cog._char_from_ref(interaction.guild, ref)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(embed=E.err(f"Abruf fehlgeschlagen: {exc}"),
                                            ephemeral=self.ephemeral)
            return
        await interaction.followup.send(
            ephemeral=self.ephemeral, **await self.cog._card_message(char, interaction.guild))


class OwnCharView(discord.ui.View):
    def __init__(self, cog, refs: List[CharacterRef], snaps: dict,
                 requester: discord.Member, *, ephemeral: bool = False) -> None:
        super().__init__(timeout=120)
        self.requester = requester
        self.add_item(OwnCharSelect(cog, refs, snaps, ephemeral=ephemeral))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.requester.id


# ─────────────────────────────────────────────────────────────────────────────
# Button-Panel (persistent) – Selbstbedienungs-Hub in einem Channel
# ─────────────────────────────────────────────────────────────────────────────
class ProfilePanelView(discord.ui.View):
    """Dauerhaftes Panel: feste custom_ids + timeout=None, damit die Buttons auch
    nach einem Bot-Neustart funktionieren (muss in cog_load via add_view
    registriert werden). Alle Antworten sind privat (ephemeral)."""

    def __init__(self, cog) -> None:
        super().__init__(timeout=None)
        self.cog = cog

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Das geht nur auf einem Server.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Mein Profil", emoji="👤", style=discord.ButtonStyle.primary,
                       custom_id="herdenprofil:panel:profile")
    async def b_profile(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.panel_show_profile(interaction)

    @discord.ui.button(label="Profil bearbeiten", emoji="📝", style=discord.ButtonStyle.secondary,
                       custom_id="herdenprofil:panel:edit")
    async def b_edit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.panel_edit_profile(interaction)

    @discord.ui.button(label="Meine Charaktere", emoji="⚔️", style=discord.ButtonStyle.secondary,
                       custom_id="herdenprofil:panel:chars")
    async def b_chars(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.panel_show_chars(interaction)


# ─────────────────────────────────────────────────────────────────────────────
# Item-Details (Tooltip pro Item + Arcana-Detailkarte)
# ─────────────────────────────────────────────────────────────────────────────
class ItemDetailSelect(discord.ui.Select):
    def __init__(self, cog, char: GameCharacter) -> None:
        self.cog = cog
        self.char = char
        items = (list(char.equipment) + list(char.arcana))[:25]
        self._by_slot = {it.slot_pos: it for it in items}
        options = []
        for it in items:
            desc = f"+{it.enchant} · {it.grade}" if it.enchant else it.grade
            options.append(discord.SelectOption(
                label=(it.name or "?")[:100], description=(desc or None) and desc[:100],
                value=str(it.slot_pos)))
        super().__init__(placeholder="🔍 Item-Details ansehen …",
                         min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        it = self._by_slot.get(int(self.values[0]))
        if it is None:
            await interaction.followup.send(embed=E.err("Item nicht gefunden."), ephemeral=True)
            return
        try:
            detail = await self.cog._item_detail(interaction.guild, self.char.ref, it)
            embed = await self.cog._item_detail_embed(interaction.guild, detail, it)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(embed=E.err(f"Details nicht abrufbar: {exc}"), ephemeral=True)
            return
        if it.icon:
            embed.set_thumbnail(url=it.icon)
        await interaction.followup.send(embed=embed, ephemeral=True)


class ArcanaDetailButton(discord.ui.Button):
    def __init__(self, cog, char: GameCharacter) -> None:
        super().__init__(label="Arcana-Details", emoji="🔮", style=discord.ButtonStyle.secondary)
        self.cog = cog
        self.char = char

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            buf = await self.cog._render_arcana_card(interaction.guild, self.char)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(embed=E.err(f"Fehler: {exc}"), ephemeral=True)
            return
        if buf is not None:
            await interaction.followup.send(
                file=discord.File(buf, filename="arcana.png"), ephemeral=True)
        else:
            await interaction.followup.send(embed=E.err("Rendering fehlgeschlagen."), ephemeral=True)


class ItemDetailView(discord.ui.View):
    def __init__(self, cog, char: GameCharacter, *, profile_url: Optional[str] = None) -> None:
        super().__init__(timeout=600)
        if char.equipment or char.arcana:
            self.add_item(ItemDetailSelect(cog, char))
        if char.arcana:
            self.add_item(ArcanaDetailButton(cog, char))
        if profile_url:
            self.add_item(discord.ui.Button(
                label="Auf shugo.gg ansehen", emoji="🔗",
                style=discord.ButtonStyle.link, url=profile_url))


# ─────────────────────────────────────────────────────────────────────────────
# Besitz-Verifikation (Titel-Nachweis)
# ─────────────────────────────────────────────────────────────────────────────
class VerifyTitleView(discord.ui.View):
    def __init__(self, cog, member: discord.Member, char: GameCharacter, game_key: str,
                 baseline_ids: set, verify_titles: dict, *,
                 wizard: Optional["ProfileWizardView"] = None) -> None:
        super().__init__(timeout=1800)
        self.cog = cog
        self.member = member
        self.char = char
        self.game_key = game_key
        self.baseline_ids = set(baseline_ids or set())   # ausgerüstete Titel zum Start
        self.verify_titles = verify_titles               # {echte API-id: Name}
        self.wizard = wizard

    def prompt_text(self) -> str:
        opts = "\n".join(f"- {n}" for n in self.verify_titles.values())
        return (f"🔐 **Besitz-Verifikation** für den Charakter **{self.char.name}**\n"
                f"So bestätigst du, dass dir der Charakter gehört:\n"
                f"1️⃣ Rüste im Spiel **einen dieser Titel NEU aus** (einen, den du gerade nicht trägst):\n"
                f"{opts}\n"
                f"2️⃣ Falls die Änderung nicht erkannt wird, **warte ein paar Minuten** – die API "
                f"übernimmt Titelwechsel teils erst nach mehreren Minuten.\n"
                f"3️⃣ Klick **Verifizieren** (mehrfach versuchbar). Danach kannst du den Titel "
                f"wieder zurückstellen.")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.member.id:
            await interaction.response.send_message("Das ist nicht dein Dialog.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Verifizieren", emoji="✅", style=discord.ButtonStyle.success)
    async def btn_verify(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        provider = await self.cog._get_provider(self.member.guild, self.game_key)
        if provider is None:
            await interaction.followup.send(embed=E.err("Spiel nicht aktiviert."), ephemeral=True)
            return
        try:
            new_ids = await provider.equipped_title_ids(self.char.ref)
        except Exception as exc:  # noqa: BLE001
            await interaction.followup.send(embed=E.err(f"Prüfung fehlgeschlagen: {exc}"), ephemeral=True)
            return
        # Verifiziert, sobald ein NEU dazugekommener Titel EINER DER ZUGELASSENEN
        # Verifikations-Titel ist – beweist Kontrolle über den Account und
        # verhindert zufälliges Claimen (Titel muss aus der festen Auswahl stammen).
        added = new_ids - self.baseline_ids
        if not (added & set(self.verify_titles)):
            await interaction.followup.send(embed=E.err(
                "Noch nicht erkannt. Rüste **einen der genannten Titel NEU aus** (einen, den du "
                "vorher nicht getragen hast).\nFalls du es schon getan hast: **warte ein paar "
                "Minuten**, bis die API die Änderung erkannt hat, dann erneut **Verifizieren**."),
                ephemeral=True)
            return
        # Erfolg: verknüpfen (verifiziert).
        self.char.ref.verified = True
        await self.cog.store.add_character(self.member, self.char.ref)
        await self.cog.store.mark_verified(self.member, self.char.ref.provider, self.char.ref.char_id)
        for item in self.children:
            item.disabled = True
        try:
            await interaction.edit_original_response(
                content=f"✅ **{self.char.name}** verifiziert & mit deinem Profil verknüpft.", view=self)
        except Exception:  # noqa: BLE001
            pass
        await interaction.followup.send(
            ephemeral=True, **await self.cog._card_message(self.char, self.member.guild))
        if self.wizard is not None:
            await self.wizard.refresh()
        self.stop()

    @discord.ui.button(label="Abbrechen", style=discord.ButtonStyle.secondary)
    async def btn_cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(content="Verknüpfung abgebrochen.", view=self)
        self.stop()
