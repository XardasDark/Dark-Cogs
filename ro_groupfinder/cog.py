"""
cog.py – Haupt-Cog des RO Group Finders

Commands:
  /gruppe erstellen           → Startet den Wizard (nur im konfigurierten Channel)
  /gruppe suchen [klasse]     → Zeigt offene Gruppen die eine Klasse suchen
  /gruppe liste               → Zeigt alle aktiven Gruppen (Ephemeral)
  /gruppe channel #channel   → Setzt den erlaubten Gruppen-Channel (Admin)
  /gruppe info               → Zeigt aktuelle Servereinstellungen (Admin)
  /gruppe erinnerung [min]   → Stellt ein wann Erinnerungen gesendet werden (Admin)
  /gruppe cleanup [tage]     → Stellt die Ablaufzeit für Gruppen ein (Admin)
  /gruppe timeout [min]      → Stellt den Wartelisten-Timeout ein (Admin)

Persistent Interaction Handlers (Button/Select custom_id):
  group_join:<msg_id>               → Beitretens-Flow starten
  group_reopen:<msg_id>             → Abgeschlossene Gruppe wieder öffnen (Leiter/Admin)
  group_leave:<msg_id>              → Verlassens-Flow
  group_manage:<msg_id>             → Verwaltungsmenü öffnen
  join_slot_select:<msg_id>:<uid>   → Slot-Auswahl beim Beitreten
  join_class_select:<msg_id>:<uid>  → Klassen-Auswahl beim Beitreten
  join_confirm:<msg_id>:<uid>       → Beitritt bestätigen (öffnet Modal für Namen)
  join_cancel:<msg_id>:<uid>        → Beitritts-Flow abbrechen
  manage_members:<msg_id>           → Mitglieder-Verwaltung
  manage_edit:<msg_id>              → Bearbeitungs-Menü
  manage_transfer:<msg_id>          → Führung übergeben (Mitglied auswählen)
  manage_transfer_select:<msg_id>   → Neuen Gruppenführer bestätigen
  manage_delete:<msg_id>            → Gruppe löschen (mit Bestätigung)
  manage_remove_member:<msg_id>     → Spieler entfernen (Select-Callback)
  manage_back:<msg_id>              → Zurück zum Hauptmenü
  manage_delete_confirm:<msg_id>    → Löschung bestätigen
  manage_delete_cancel:<msg_id>     → Löschung abbrechen
  edit_select:<msg_id>              → Bearbeitungs-Option ausgewählt
"""

import logging

import discord
from discord import app_commands, ui
from redbot.core import commands
from typing import Optional, Dict, List, Any
from datetime import datetime, timezone

log = logging.getLogger("red.ro_groupfinder")

from .wizard import WizardSession, WizardState, build_state_from_group
from .data_manager import (
    get_group_channel,
    set_group_channel,
    set_forum_channel,
    set_ping_role,
    get_ping_role,
    get_ping_role_for_channel,
    list_profiles,
    get_profile_by_channel,
    get_profile_by_game,
    add_or_update_profile,
    set_profile_field,
    remove_profile,
    get_group_channel_ids,
    migrate_to_profiles,
    set_guild_setting,
    get_guild_settings,
    get_guild_groups,
    get_group_by_message,
    save_group,
    delete_group,
    fill_slot,
    clear_slot,
    add_slot,
    remove_slot,
    find_user_slot,
    get_open_slots,
    get_max_players,
    is_user_in_group,
    is_user_in_waitlist,
    add_to_waitlist,
    remove_from_waitlist,
    create_group,
    set_group_message_id,
    set_group_leader,
    make_group_generic,
    migrate_legacy_data,
    migrate_games,
    migrate_class_roles,
    migrate_preset_goals,
    set_group_ended,
    reopen_group,
    update_group_fields,
    touch_group_activity,
    reset_slots,
    get_expired_snapshot,
    delete_expired_snapshot,
    record_group_history,
    get_group_history,
    get_history_entry,
    find_group_by_public_id,
    parse_local_input,
    is_valid_timezone,
    load_goals,
    load_classes,
    get_class_by_key,
    class_roles,
    resolve_goal_name,
    list_presets,
    apply_preset,
    get_game,
    get_game_name,
    get_char_placeholder,
    get_requirement_defs,
    get_user_notif_prefs,
    set_user_notif_prefs,
    get_user_subscription,
    set_user_subscription,
)
from .group_embed import (
    build_group_embed,
    build_group_action_view,
    build_manage_view,
    build_history_view,
    build_manage_members_view,
    build_member_add_slot_view,
    build_member_add_class_view,
    build_member_add_target_view,
    _build_join_class_options_for_slot,
    build_manage_slots_view,
    build_edit_view,
    build_join_slot_view,
    build_transfer_view,
)
from .notifications import (
    notify_creator_join,
    notify_creator_leave,
    notify_creator_removed,
    notify_player_removed,
    notify_group_full,
    notify_group_deleted,
    notify_waitlist_joined,
    notify_edit,
)
from .scheduler import GroupScheduler
from .forum import (
    create_forum_post,
    close_forum_post,
    delete_forum_post,
    reopen_forum_post,
    notify_join_in_forum,
    notify_leave_in_forum,
    notify_leader_change_in_forum,
)
from .overview import refresh_overview, finalize_group_post
from .subscriptions import notify_subscribers
from .constants import (
    COLOR_OPEN, COLOR_CLOSED, RECURRENCE_OPTIONS, ROLE_TYPES,
    DEFAULT_CLEANUP_DAYS, DEFAULT_REMINDER_MINUTES, DEFAULT_WAITLIST_TIMEOUT_MINUTES,
    NOTIFICATION_CATEGORIES, SLOT_TYPE_CLASS, SLOT_TYPE_ROLE,
)


# ─────────────────────────────────────────────────────────────────────────────
# ACTIVE JOIN SESSIONS
# In-Memory: speichert den Status eines laufenden Beitritts-Flows
# Key: f"{guild_id}:{user_id}"
# ─────────────────────────────────────────────────────────────────────────────
_join_sessions: Dict[str, Dict] = {}

# In-Memory: laufender "Spieler manuell eintragen"-Flow (Slot + Klasse zwischen den
# Auswahl-Schritten halten, da die Klassen-Info nicht custom_id-sicher ist).
# Key: f"{guild_id}:{user_id}"
_member_add_sessions: Dict[str, Dict] = {}


# ─────────────────────────────────────────────────────────────────────────────
# ACTIVE WIZARD SESSIONS
# Key: user_id (int)
# ─────────────────────────────────────────────────────────────────────────────
_wizard_sessions: Dict[int, WizardSession] = {}


# ─────────────────────────────────────────────────────────────────────────────
# HAUPT-COG
# ─────────────────────────────────────────────────────────────────────────────

class ROGroupFinder(commands.Cog):
    """Group Finder – spielübergreifendes Gruppen-System (Spiel pro Server wählbar)"""

    def __init__(self, bot: commands.Bot):
        self.bot       = bot
        self.scheduler = GroupScheduler(bot)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def cog_load(self) -> None:
        # Einmalige Migration alter Laufzeitdaten (Cog-Ordner → Reds Datenordner).
        migrate_legacy_data()
        # Bestandsguilds einmalig das Default-Spiel-Preset zuweisen.
        migrate_games()
        # Einzelspiel-Konfig (games.json + settings) → Spiel-Profile (idempotent).
        migrate_to_profiles()
        # Mehrfachrollen (``roles``) aus aktualisierten Presets nachziehen (idempotent).
        migrate_class_roles()
        # Neue Preset-Ziele (z. B. „Raid") in bestehende Profile nachziehen (idempotent).
        migrate_preset_goals()
        self.scheduler.start()

    async def cog_unload(self) -> None:
        self.scheduler.stop()

    async def cog_command_error(
        self, ctx: commands.Context, error: Exception
    ) -> None:
        """Fängt ALLE Fehler dieses Cogs ab.

        Red schluckt manche Fehler still, wodurch eine
        Slash-Interaction unbeantwortet bleibt ("Die Anwendung reagiert nicht").
        Dieser Handler loggt jeden Fehler mit vollem Traceback und versucht dem
        Nutzer eine Meldung zu schicken, damit nichts mehr lautlos verschwindet.
        """
        orig = getattr(error, "original", error)
        log.exception(
            "Fehler in Command '%s' (slash=%s): %r",
            getattr(ctx.command, "qualified_name", "?"),
            ctx.interaction is not None,
            orig,
            exc_info=orig,
        )
        try:
            await self._reply(
                ctx,
                f"⚠️ Fehler in `{getattr(ctx.command, 'qualified_name', '?')}`: "
                f"`{type(orig).__name__}: {orig}`",
            )
        except Exception:
            log.exception("Konnte die Fehlermeldung nicht an den Nutzer senden.")

    # ─────────────────────────────────────────────────────────────────────────
    # COMMANDS  (hybrid = Prefix UND Slash)
    # ─────────────────────────────────────────────────────────────────────────

    # ── /gruppe ───────────────────────────────────────────────────────────────

    @commands.hybrid_group(name="gruppe", description="RO Gruppen-System")
    @commands.guild_only()
    async def gruppe(self, ctx: commands.Context) -> None:
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @gruppe.command(name="erstellen", description="Erstelle eine neue Gruppenanfrage")
    @commands.guild_only()
    async def gruppe_erstellen(self, ctx: commands.Context) -> None:
        if not ctx.interaction:
            await ctx.send("\u274c Dieser Befehl funktioniert nur als Slash-Command: `/gruppe erstellen`")
            return

        await self._begin_create_wizard(ctx.interaction)

    async def _begin_create_wizard(self, interaction: discord.Interaction) -> None:
        """Startet den Erstell-Wizard – gemeinsam genutzt von `/gruppe erstellen`
        und dem „Gruppe erstellen\"-Button unter der Übersicht."""
        guild_id    = interaction.guild_id
        channel_id  = interaction.channel_id

        # Spiel-Profil des aktuellen Channels bestimmt, welches Spiel hier gilt.
        profile  = get_profile_by_channel(guild_id, channel_id)
        profiles = list_profiles(guild_id)

        if profile is None and profiles:
            channel_list = "\n".join(
                f"• <#{p['group_channel_id']}> – **{p.get('game_name', p.get('game_key', '?'))}**"
                for p in profiles if p.get("group_channel_id")
            )
            await interaction.response.send_message(
                "❌ In diesem Channel können keine Gruppen erstellt werden.\n"
                "Nutze einen der eingerichteten Spiel-Channel:\n" + channel_list,
                ephemeral=True,
            )
            return

        if profile is None and get_game(guild_id) is None:
            # Weder Profile noch Alt-Spiel → nichts eingerichtet.
            await interaction.response.send_message(
                "⚠️ Für diesen Server wurde noch kein Spiel eingerichtet.\n"
                "Ein Admin muss zuerst `/gruppe-setup spiele` ausführen und ein Spiel "
                "einem Channel zuordnen.",
                ephemeral=True,
            )
            return

        # Alt-Bestand ohne Profile: bisherige Einzel-Channel-Beschränkung.
        allowed_ch  = get_group_channel(guild_id) if profile is None else None

        if allowed_ch and channel_id != allowed_ch:
            ch      = interaction.guild.get_channel(allowed_ch)
            mention = ch.mention if ch else f"<#{allowed_ch}>"
            await interaction.response.send_message(
                f"\u274c Gruppen k\u00f6nnen nur in {mention} erstellt werden.",
                ephemeral=True,
            )
            return

        if interaction.user.id in _wizard_sessions:
            del _wizard_sessions[interaction.user.id]

        state = WizardState(
            guild_id     = guild_id,
            channel_id   = channel_id,
            creator_id   = interaction.user.id,
            creator_name = interaction.user.display_name,
        )
        session = WizardSession(
            state       = state,
            on_complete = self._wizard_complete,
            on_cancel   = self._wizard_cancel,
        )
        _wizard_sessions[interaction.user.id] = session
        await session.start(interaction)

    async def _wizard_complete(
        self, interaction: discord.Interaction, state: WizardState
    ) -> None:
        # Interaction SOFORT bestätigen: das Posten (Forum-Call, Overview-Refresh,
        # Subscriber-Pings) dauert länger als die 3s-Frist für die erste Antwort.
        # Ohne defer() läuft der Token ab → 404 Unknown interaction (10062).
        # Deferred Update (thinking=False) bearbeitet still die Ausgangsnachricht.
        await interaction.response.defer()

        # Nutzereingabe gilt als lokale Guild-Zeit → wird als UTC gespeichert.
        dt = parse_local_input(state.dt_str, state.guild_id) if state.dt_str else None

        group = create_group(
            guild_id       = state.guild_id,
            channel_id     = state.channel_id,
            creator_id     = state.creator_id,
            creator_name   = state.creator_name,
            creator_ingame = next(
                (m["ingame_name"] for m in state.prefilled_members if m["is_creator"]), None
            ),
            goal           = state.goal_key or "",
            goal_custom    = state.goal_custom,
            player_count   = state.player_count,
            slots          = state.expand_slots(),
            dt             = dt,
            recurrence     = state.recurrence,
            comment        = state.comment,
            level_min      = state.level_min,
            level_max      = state.level_max,
            requirements   = state.requirements,
        )
        group["level_mode"] = state.level_mode

        for member in state.prefilled_members:
            slot_idx = member["slot_index"]
            slots    = group["slots"]
            if slot_idx < len(slots):
                slot = slots[slot_idx]
                slot["filled_by_id"]     = member.get("user_id") or state.creator_id
                slot["filled_by_name"]   = state.creator_name if member["is_creator"] else member["ingame_name"]
                slot["filled_by_ingame"] = member["ingame_name"]
                slot["filled_class"]     = slot["display_name"]
                slot["filled_emoji"]     = slot["emoji"]
                # Nicht-Ersteller-Mitglieder werden per Name eingetragen (kein eigener
                # Discord-Account) → als extern markieren, damit das Embed keine
                # (falsche) Ersteller-Mention zeigt.
                slot["filled_external"]  = not member["is_creator"]

        channel = interaction.guild.get_channel(state.channel_id)
        if not channel:
            await interaction.edit_original_response(
                content="\u274c Der Gruppen-Channel konnte nicht gefunden werden.",
                embed=None,
                view=None,
            )
            return

        # Ohne Buttons senden: die echte message_id ist noch unbekannt. Buttons mit
        # message_id=0 würden bis zum Edit ins Leere zeigen ("Gruppe nicht gefunden").
        # Ping-Rolle nur hier (ein Spieler erstellt die Gruppe) – nicht beim
        # Bot-Repost wiederkehrender Gruppen (siehe scheduler._task_recurrence).
        ping_content, ping_mentions = self._group_ping(interaction.guild, state.guild_id, state.channel_id)
        group["message_id"] = 0
        message = await channel.send(
            content=ping_content,
            embed=build_group_embed(group),
            allowed_mentions=ping_mentions,
        )
        set_group_message_id(group, message.id)
        save_group(state.guild_id, group)

        # Buttons mit korrekter message_id SOFORT setzen (noch vor dem langsamen Forum-Call).
        await message.edit(view=build_group_action_view(group))

        # Forum-Diskussionspost erstellen (best effort) und Embed mit Link aktualisieren.
        await create_forum_post(self.bot, group)
        save_group(state.guild_id, group)
        await message.edit(embed=build_group_embed(group))

        # Als wiederverwendbare Vorlage im Verlauf ablegen (ohne Spieler) – damit die
        # Gruppe später per `/gruppe verlauf` unkompliziert neu erstellt werden kann.
        record_group_history(group)

        # Übersicht offener Gruppen wieder nach unten schieben
        await refresh_overview(self.bot, state.guild_id, state.channel_id, move_to_bottom=True)

        # Passende Abonnenten benachrichtigen (LFG-Alarm)
        await notify_subscribers(self.bot, group)

        if interaction.user.id in _wizard_sessions:
            del _wizard_sessions[interaction.user.id]

        await interaction.edit_original_response(
            content="\u2705 **Deine Gruppenanfrage wurde gepostet!**",
            embed=None,
            view=None,
        )

    async def _wizard_cancel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id in _wizard_sessions:
            del _wizard_sessions[interaction.user.id]
        await interaction.response.edit_message(
            content="\u274c Gruppen-Erstellung abgebrochen.",
            embed=None,
            view=None,
        )

    @gruppe.command(name="suchen", description="Suche offene Gruppen nach Klasse/Rolle")
    @commands.guild_only()
    async def gruppe_suchen(self, ctx: commands.Context, klasse: Optional[str] = None) -> None:
        groups  = get_guild_groups(ctx.guild.id)
        results = []

        for group in groups.values():
            if group.get("status") not in ("open", "full"):
                continue
            if klasse:
                kl_lower   = klasse.lower()
                open_slots = get_open_slots(group)
                match = any(
                    kl_lower in s.get("display_name", "").lower() or
                    kl_lower in (s.get("class_key") or "").lower() or
                    kl_lower in (s.get("role_key") or "").lower()
                    for s in open_slots
                )
                if not match:
                    continue
            results.append(group)

        term = f" f\u00fcr **{klasse}**" if klasse else ""
        if not results:
            await self._reply(ctx, f"Keine offenen Gruppen{term} gefunden.")
            return

        embeds = [build_group_embed(g) for g in results[:5]]
        await self._reply(ctx, f"**{len(results)} Gruppe(n) gefunden:**", embeds=embeds)

    @gruppe.command(name="liste", description="Zeige alle aktiven Gruppen")
    @commands.guild_only()
    async def gruppe_liste(self, ctx: commands.Context) -> None:
        groups = get_guild_groups(ctx.guild.id)
        active = [g for g in groups.values() if g.get("status") in ("open", "full")]

        if not active:
            await self._reply(ctx, "Es gibt derzeit keine aktiven Gruppen.")
            return

        lines = []
        for g in active[:20]:
            filled  = sum(1 for s in g.get("slots", []) if s.get("filled_by_id"))
            total   = g.get("player_count", "?")
            goal    = resolve_goal_name(g)
            creator = g.get("creator_name") or "🤖 Offene Gruppe"
            icon    = "\U0001f7e2" if g.get("status") == "open" else "\U0001f7e1"
            lines.append(f"{icon} **{goal}** \u2013 {creator} ({filled}/{total})")

        embed = discord.Embed(
            title=f"\u2694\ufe0f Aktive Gruppen ({len(active)})",
            description="\n".join(lines),
            color=COLOR_OPEN,
        )
        await self._reply(ctx, embed=embed)

    @gruppe.command(name="meine", description="Zeigt dir (privat) in welchen Gruppen du gerade bist")
    @commands.guild_only()
    async def gruppe_meine(self, ctx: commands.Context) -> None:
        guild_id = ctx.guild.id
        user_id  = ctx.author.id
        groups   = get_guild_groups(guild_id)

        lines = []
        for g in groups.values():
            if g.get("status") not in ("open", "full"):
                continue

            # Rolle des Nutzers in dieser Gruppe bestimmen
            if g.get("creator_id") == user_id:
                role = "\U0001f451 Leiter"
            else:
                slot_idx = find_user_slot(g, user_id)
                if slot_idx is not None:
                    slot = next((s for s in g.get("slots", []) if s["slot_index"] == slot_idx), None)
                    cls  = (slot.get("filled_class") or slot.get("display_name")) if slot else "?"
                    role = f"\U0001f3af {cls} \u00b7 Slot {slot_idx + 1}"
                elif is_user_in_waitlist(g, user_id):
                    role = "\u23f3 Warteliste"
                else:
                    continue

            goal   = resolve_goal_name(g)
            msg_id = g.get("message_id")
            icon   = "\U0001f7e2" if g.get("status") == "open" else "\U0001f7e1"
            if msg_id:
                jump  = f"https://discord.com/channels/{guild_id}/{g.get('channel_id')}/{msg_id}"
                title = f"[**{goal}**]({jump})"
            else:
                title = f"**{goal}**"
            lines.append(f"{icon} {title} \u2014 {role}")

        if not lines:
            await self._reply(ctx, "\u2139\ufe0f Du bist aktuell in **keiner** offenen Gruppe.")
            return

        embed = discord.Embed(
            title="\U0001f4cd Deine Gruppen",
            description="\n\n".join(lines),
            color=COLOR_OPEN,
        )
        await self._reply(ctx, embed=embed)

    @gruppe.command(name="kopieren", description="Erstelle eine Gruppe per ID erneut (mit Bearbeitung vor dem Posten)")
    @commands.guild_only()
    async def gruppe_kopieren(self, ctx: commands.Context, gruppen_id: str) -> None:
        if not ctx.interaction:
            await ctx.send("❌ Dieser Befehl funktioniert nur als Slash-Command: `/gruppe kopieren`")
            return

        interaction = ctx.interaction
        guild_id    = interaction.guild_id

        source = find_group_by_public_id(guild_id, gruppen_id)
        if not source:
            await interaction.response.send_message(
                f"❌ Keine Gruppe mit der ID **{gruppen_id}** gefunden.\n"
                f"Die ID findest du im Fußzeilentext des Gruppen-Posts (z.B. `ID: a1b2c3d4`).",
                ephemeral=True,
            )
            return

        # Ziel-Channel: der Channel der Quell-Gruppe (behält das richtige Spiel-Profil),
        # sonst der Alt-Gruppen-Channel.
        channel_id = source.get("channel_id") or get_group_channel(guild_id)
        if not channel_id or not interaction.guild.get_channel(channel_id):
            await interaction.response.send_message(
                "❌ Der Gruppen-Channel konnte nicht gefunden werden. "
                "Bitte lege ihn mit `/gruppe-setup spiele` fest.",
                ephemeral=True,
            )
            return

        if interaction.user.id in _wizard_sessions:
            del _wizard_sessions[interaction.user.id]

        state = build_state_from_group(
            source,
            guild_id     = guild_id,
            channel_id   = channel_id,
            creator_id   = interaction.user.id,
            creator_name = interaction.user.display_name,
        )
        session = WizardSession(
            state       = state,
            on_complete = self._wizard_complete,
            on_cancel   = self._wizard_cancel,
        )
        _wizard_sessions[interaction.user.id] = session
        await session.start(interaction)

    @gruppe.command(name="verlauf", description="Früher erstellte Gruppen als Vorlage erneut erstellen")
    @commands.guild_only()
    async def gruppe_verlauf(self, ctx: commands.Context) -> None:
        if not ctx.interaction:
            await ctx.send("❌ Dieser Befehl funktioniert nur als Slash-Command: `/gruppe verlauf`")
            return

        interaction = ctx.interaction
        entries = get_group_history(interaction.guild_id)
        if not entries:
            await interaction.response.send_message(
                "📭 Es gibt noch keinen Verlauf. Sobald du eine Gruppe erstellst, "
                "wird sie hier als Vorlage gespeichert.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="🕘 Gruppen-Verlauf",
            description=(
                "Wähle eine früher erstellte Gruppe, um sie als **Vorlage** erneut zu "
                "erstellen. Alle Einstellungen werden übernommen (ohne Spieler) – du "
                "bestätigst nur noch in der Vorschau und setzt ggf. einen neuen Termin."
            ),
            color=COLOR_OPEN,
        )
        await interaction.response.send_message(
            embed=embed, view=build_history_view(entries), ephemeral=True
        )

    @gruppe.command(name="benachrichtigungen", description="Stelle ein welche Benachrichtigungen du erhalten möchtest")
    @commands.guild_only()
    async def gruppe_benachrichtigungen(self, ctx: commands.Context) -> None:
        if not ctx.interaction:
            await ctx.send(
                "❌ Dieser Befehl funktioniert nur als Slash-Command: `/gruppe benachrichtigungen`"
            )
            return

        interaction = ctx.interaction
        prefs = get_user_notif_prefs(interaction.user.id)
        await interaction.response.send_message(
            embed=_notif_prefs_embed(prefs),
            view=_NotifPrefsView(interaction.user.id, prefs),
            ephemeral=True,
        )

    @gruppe.command(name="abo", description="Abonniere Ziele/Rollen/Klassen – DM bei passenden Gruppen")
    @commands.guild_only()
    async def gruppe_abo(self, ctx: commands.Context) -> None:
        if not ctx.interaction:
            await ctx.send("❌ Dieser Befehl funktioniert nur als Slash-Command: `/gruppe abo`")
            return
        interaction = ctx.interaction
        sub = get_user_subscription(ctx.guild.id, interaction.user.id)
        await interaction.response.send_message(
            embed=_abo_embed(sub, ctx.guild.id),
            view=_AboView(interaction.user.id, ctx.guild.id, sub),
            ephemeral=True,
        )

    # ── Admin-Befehle /gruppe-setup ────────────────────
    @commands.hybrid_group(name="gruppe-setup", description="RO Gruppen-Einstellungen (nur Admins)")
    @commands.guild_only()
    @commands.admin()
    @app_commands.default_permissions(manage_guild=True)
    async def gruppe_setup(self, ctx: commands.Context) -> None:
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @gruppe_setup.command(name="spiele", description="Spiele einrichten: Spiel \u2192 Gruppen-Channel + Forum zuordnen")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_spiele(self, ctx: commands.Context) -> None:
        if not ctx.interaction:
            await ctx.send("\u274c Dieser Befehl funktioniert nur als Slash-Command: `/gruppe-setup spiele`")
            return
        interaction = ctx.interaction

        presets = list_presets()
        if not presets:
            await interaction.response.send_message(
                "\u274c Es sind keine Spiel-Presets installiert (`data/presets/` ist leer).",
                ephemeral=True,
            )
            return

        view = _ProfileSetupView(self, ctx.guild.id, presets)
        await interaction.response.send_message(
            embed=view.build_embed(ctx.guild), view=view, ephemeral=True,
        )

    def _resolve_profile_channel_id(self, guild_id: int,
                                    channel: Optional[discord.TextChannel],
                                    current_channel_id: Optional[int] = None) -> Optional[int]:
        """
        Liefert die Gruppen-Channel-ID des gemeinten Spiel-Profils:
          - explizit angegebener Channel (muss ein konfigurierter Spiel-Channel sein),
          - sonst der Channel, in dem der Befehl ausgeführt wird (falls Spiel-Channel),
          - sonst das einzige Profil der Guild,
          - sonst None (mehrdeutig/keins).
        """
        profiles = list_profiles(guild_id)
        if channel is not None:
            if any(p.get("group_channel_id") == channel.id for p in profiles):
                return channel.id
            return None
        if current_channel_id is not None and \
                any(p.get("group_channel_id") == current_channel_id for p in profiles):
            return current_channel_id
        if len(profiles) == 1:
            return profiles[0].get("group_channel_id")
        return None

    def _profile_channel_hint(self, guild_id: int) -> str:
        """Hinweistext, wenn kein eindeutiges Spiel-Profil bestimmt werden konnte."""
        profiles = list_profiles(guild_id)
        if not profiles:
            return "\u274c Es ist noch kein Spiel eingerichtet. Nutze zuerst `/gruppe-setup spiele`."
        lst = ", ".join(f"<#{p['group_channel_id']}>" for p in profiles if p.get("group_channel_id"))
        return ("\u2139\ufe0f Es gibt mehrere Spiele \u2013 gib den **channel** an, f\u00fcr den die Einstellung gelten "
                f"soll. Konfiguriert: {lst}")

    @gruppe_setup.command(name="pingrolle", description="Ping-Rolle eines Spiels setzen (leer = aus)")
    @commands.guild_only()
    @commands.admin()
    @app_commands.describe(
        channel="Gruppen-Channel des Spiels (bei nur einem Spiel optional)",
        rolle="Rolle, die bei neuen Spieler-Gruppen gepingt wird (leer = aus)",
    )
    async def gruppe_config_pingrolle(self, ctx: commands.Context,
                                      channel: Optional[discord.TextChannel] = None,
                                      rolle: Optional[discord.Role] = None) -> None:
        target = self._resolve_profile_channel_id(
            ctx.guild.id, channel, current_channel_id=ctx.channel.id if ctx.channel else None,
        )
        if target is None:
            await self._reply(ctx, self._profile_channel_hint(ctx.guild.id))
            return
        set_profile_field(ctx.guild.id, target, "ping_role_id", rolle.id if rolle else None)
        if rolle is None:
            await self._reply(ctx, f"\u2705 Ping-Rolle f\u00fcr <#{target}> **deaktiviert** \u2013 neue Gruppen ohne Ping.")
        else:
            await self._reply(
                ctx,
                f"\u2705 Ping-Rolle f\u00fcr <#{target}> auf {rolle.mention} gesetzt. Wenn ein **Spieler** dort "
                f"eine Gruppe erstellt, wird diese Rolle gepingt (nicht bei Bot-Reposts).",
            )

    @gruppe_setup.command(name="startende", description="Stunden nach Gruppenstart bis die Gruppe automatisch beendet wird (0 = aus)")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_startende(self, ctx: commands.Context, stunden: int) -> None:
        if stunden < 0 or stunden > 2160:
            await self._reply(ctx, "\u274c Wert muss zwischen 0 und 2160 Stunden liegen (0 = aus).")
            return
        set_guild_setting(ctx.guild.id, "group_finish_after_start_hours", stunden)
        if stunden == 0:
            await self._reply(ctx, "\u2705 Auto-Ende nach Start **deaktiviert**.")
        else:
            await self._reply(
                ctx,
                f"\u2705 Gruppen mit Termin werden **{stunden} Stunden** nach dem Start automatisch "
                f"beendet. Der Leiter kann sie am Post wieder \u00f6ffnen (setzt den Timer zur\u00fcck).",
            )

    @gruppe_setup.command(name="threadschliessen", description="Stunden nach Gruppen-Ende bis der Forum-Thread geschlossen wird")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_threadschliessen(self, ctx: commands.Context, stunden: int) -> None:
        if stunden < 0 or stunden > 2160:
            await self._reply(ctx, "\u274c Wert muss zwischen 0 und 2160 Stunden liegen.")
            return
        set_guild_setting(ctx.guild.id, "thread_close_hours", stunden)
        await self._reply(
            ctx,
            f"\u2705 Forum-Threads werden **{stunden} Stunden** nach dem Gruppen-Ende geschlossen "
            f"(gesperrt + archiviert).",
        )

    @gruppe_setup.command(name="threadloeschen", description="Stunden nach Gruppen-Ende bis der Forum-Thread gel\u00f6scht/archiviert wird")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_threadloeschen(self, ctx: commands.Context, stunden: int) -> None:
        if stunden < 1 or stunden > 4320:
            await self._reply(ctx, "\u274c Wert muss zwischen 1 und 4320 Stunden liegen.")
            return
        close_h = get_guild_settings(ctx.guild.id)["thread_close_hours"]
        if stunden < close_h:
            await self._reply(
                ctx,
                f"\u274c Der L\u00f6schzeitpunkt ({stunden} Std.) muss **>= dem Schlie\u00dfzeitpunkt** "
                f"({close_h} Std.) liegen. Passe zuerst `threadschliessen` an.",
            )
            return
        set_guild_setting(ctx.guild.id, "thread_delete_hours", stunden)
        await self._reply(
            ctx,
            f"\u2705 Forum-Threads werden **{stunden} Stunden** nach dem Gruppen-Ende gel\u00f6scht "
            f"(mit Zusammenfassung in den Archiv-Channel, falls gesetzt).",
        )

    @gruppe_setup.command(name="readonly", description="Nur-Befehle-Modus f\u00fcr den Gruppen-Channel an/aus")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_readonly(self, ctx: commands.Context, status: str) -> None:
        val = status.strip().lower()
        if val in ("an", "on", "true", "ja", "1"):
            enabled = True
        elif val in ("aus", "off", "false", "nein", "0"):
            enabled = False
        else:
            await self._reply(ctx, "\u274c Bitte **an** oder **aus** angeben.")
            return

        set_guild_setting(ctx.guild.id, "readonly_enforced", enabled)

        # Auf ALLE konfigurierten Spiel-Channel anwenden.
        applied_mentions = []
        for cid in get_group_channel_ids(ctx.guild.id):
            channel = ctx.guild.get_channel(cid)
            if isinstance(channel, discord.TextChannel):
                ok = await (self._apply_readonly(channel) if enabled else self._clear_readonly(channel))
                if ok:
                    applied_mentions.append(channel.mention)

        chans = ", ".join(applied_mentions)
        if enabled:
            extra = (
                f" In {chans} werden getippte Nachrichten jetzt automatisch gel\u00f6scht "
                f"(Bot braucht **Nachrichten verwalten**); `/gruppe`-Befehle bleiben nutzbar."
                if applied_mentions else ""
            )
            await self._reply(ctx, f"\u2705 Nur-Befehle-Modus **aktiviert**.{extra}")
        else:
            extra = f" In {chans} werden Nachrichten nicht mehr gel\u00f6scht." if applied_mentions else ""
            await self._reply(ctx, f"\u2705 Nur-Befehle-Modus **deaktiviert**.{extra}")

    @gruppe_setup.command(name="archiv", description="Legt einen Archiv-Channel f\u00fcr geschlossene Gruppen-Posts fest")
    @commands.guild_only()
    @commands.admin()
    @app_commands.describe(
        archiv_channel="Zielkanal f\u00fcr geschlossene/abgelaufene Posts dieses Spiels",
        channel="Gruppen-Channel des Spiels (bei nur einem Spiel optional)",
    )
    async def gruppe_config_archiv(self, ctx: commands.Context,
                                   archiv_channel: discord.TextChannel,
                                   channel: Optional[discord.TextChannel] = None) -> None:
        target = self._resolve_profile_channel_id(
            ctx.guild.id, channel, current_channel_id=ctx.channel.id if ctx.channel else None,
        )
        if target is None:
            await self._reply(ctx, self._profile_channel_hint(ctx.guild.id))
            return
        set_profile_field(ctx.guild.id, target, "archive_channel_id", archiv_channel.id)
        await self._reply(
            ctx,
            f"\u2705 Archiv-Channel f\u00fcr <#{target}> auf {archiv_channel.mention} gesetzt. Geschlossene, "
            f"abgeschlossene und abgelaufene Posts dieses Spiels werden k\u00fcnftig dorthin verschoben.",
        )

    @gruppe_setup.command(name="geschlossen", description="Was mit geschlossenen Posts passiert (behalten/loeschen)")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_geschlossen(self, ctx: commands.Context, modus: str) -> None:
        val = modus.strip().lower()
        if val in ("behalten", "keep", "bleiben"):
            action = "keep"
        elif val in ("loeschen", "l\u00f6schen", "delete", "entfernen"):
            action = "delete"
        else:
            await self._reply(ctx, "\u274c Bitte **behalten** oder **loeschen** angeben.")
            return

        # Ein Archiv-Channel hat Vorrang \u2013 daher wird er f\u00fcr ALLE Spiele deaktiviert,
        # damit die globale Einstellung behalten/loeschen eindeutig greift.
        for p in list_profiles(ctx.guild.id):
            if p.get("group_channel_id"):
                set_profile_field(ctx.guild.id, p["group_channel_id"], "archive_channel_id", None)
        set_guild_setting(ctx.guild.id, "archive_channel_id", None)
        set_guild_setting(ctx.guild.id, "closed_post_action", action)

        if action == "keep":
            await self._reply(ctx, "\u2705 Geschlossene Posts bleiben **im Channel** (Archiv f\u00fcr alle Spiele aus).")
        else:
            await self._reply(ctx, "\u2705 Geschlossene Posts werden **gel\u00f6scht** (Archiv f\u00fcr alle Spiele aus).")

    @gruppe_setup.command(name="loeschen", description="L\u00f6scht eine Gruppe per ID (aus dem Post-Footer), z.B. f\u00fcr kaputte alte Posts")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_loeschen(self, ctx: commands.Context, gruppen_id: str) -> None:
        guild_id = ctx.guild.id
        group = find_group_by_public_id(guild_id, gruppen_id)
        if not group or group.get("guild_id") != guild_id:
            await self._reply(
                ctx,
                f"\u274c Keine Gruppe mit der ID **{gruppen_id}** gefunden. "
                f"Die ID steht im Fu\u00dfzeilentext des Gruppen-Posts (z.B. `ID: a1b2c3d4`).",
            )
            return

        msg_id  = group.get("message_id")
        goal    = resolve_goal_name(group)

        # Beteiligte informieren (au\u00dfer der l\u00f6schenden Person)
        await notify_group_deleted(
            self.bot, group,
            reason=f"von einem Admin (**{ctx.author.display_name}**) gel\u00f6scht",
            exclude_id=ctx.author.id,
        )

        # Forum-Thread (falls vorhanden) schlie\u00dfen/l\u00f6schen + Channel-Post entfernen
        await delete_forum_post(self.bot, group, archive=True)
        channel = ctx.guild.get_channel(group.get("channel_id") or 0)
        if channel and msg_id:
            try:
                message = await channel.fetch_message(msg_id)
                await message.delete()
            except Exception:
                pass

        delete_group(guild_id, msg_id)
        await refresh_overview(self.bot, guild_id, group["channel_id"])
        await self._reply(ctx, f"\U0001f5d1\ufe0f Gruppe **{goal}** (ID `{gruppen_id}`) wurde gel\u00f6scht.")

    @gruppe_setup.command(name="info", description="Zeigt die aktuelle Konfiguration")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_info(self, ctx: commands.Context) -> None:
        s     = get_guild_settings(ctx.guild.id)
        guild = ctx.guild

        embed = discord.Embed(title="\u2699\ufe0f RO Group Finder \u2013 Konfiguration", color=COLOR_OPEN)

        profiles = list_profiles(guild.id)
        if profiles:
            for p in profiles:
                gch   = guild.get_channel(p.get("group_channel_id") or 0)
                forum = guild.get_channel(p.get("forum_channel_id") or 0)
                arch  = guild.get_channel(p.get("archive_channel_id") or 0)
                prole = guild.get_role(p.get("ping_role_id") or 0)
                dash  = "\u2014"
                gch_m   = gch.mention if gch else dash
                forum_m = forum.mention if forum else dash
                arch_m  = arch.mention if arch else dash
                prole_m = prole.mention if prole else dash
                n_cls   = len(p.get("classes", []))
                n_goals = len(p.get("goals", []))
                lines = [
                    f"\ud83d\udccc Gruppen-Channel: {gch_m}",
                    f"\ud83d\udcac Forum: {forum_m}",
                    f"\ud83d\uddc4\ufe0f Archiv: {arch_m}",
                    f"\ud83d\udd14 Ping-Rolle: {prole_m}",
                    f"\ud83c\udff7\ufe0f {n_cls} Klassen, {n_goals} Ziele",
                ]
                embed.add_field(
                    name=f"\ud83c\udfae {p.get('game_name', p.get('game_key', '?'))}",
                    value="\n".join(lines), inline=False,
                )
        else:
            embed.add_field(
                name="\ud83c\udfae Spiele",
                value="Noch keine Spiele eingerichtet \u2013 `/gruppe-setup spiele`.",
                inline=False,
            )

        embed.add_field(name="\u2500\u2500 Serverweit \u2500\u2500", value="\u200b", inline=False)

        closed_val = "Löschen" if s.get("closed_post_action") == "delete" else "Im Channel behalten"
        embed.add_field(name="\U0001f5c4️ Geschlossene Posts", value=closed_val, inline=False)

        embed.add_field(name="\U0001f512 Nur-Befehle",        value="An" if s.get("readonly_enforced") else "Aus", inline=True)
        se_val = "Aus" if not s.get("group_finish_after_start_hours") else f"{s['group_finish_after_start_hours']} Std. nach Start"
        embed.add_field(name="\U0001f3c1 Auto-Ende",          value=se_val, inline=True)
        embed.add_field(name="\U0001f4d5 Thread schlie\u00dfen",   value=f"{s['thread_close_hours']} Std. nach Ende", inline=True)
        embed.add_field(name="\U0001f5d1\ufe0f Thread l\u00f6schen",    value=f"{s['thread_delete_hours']} Std. nach Ende", inline=True)
        embed.add_field(name="\u23f0 Erinnerung",              value=f"{s['reminder_minutes']} Min. vor Start",  inline=True)
        embed.add_field(name="\U0001f5d1\ufe0f Cleanup",      value=f"Nach {s['cleanup_days']} Tagen Inaktivit\u00e4t", inline=True)
        embed.add_field(name="\u26a0\ufe0f Vorwarnung",        value=f"{s['warning_days']} Tage vor Ablauf",      inline=True)
        embed.add_field(name="\u23f3 Wartelisten-Timeout",     value=f"{s['waitlist_timeout_minutes']} Minuten",  inline=True)
        embed.add_field(name="\U0001f30d Zeitzone",                value=s.get("timezone", "Europe/Berlin"),          inline=True)
        await self._reply(ctx, embed=embed)

    @gruppe_setup.command(name="erinnerung", description="Stellt ein wann Erinnerungen gesendet werden")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_erinnerung(self, ctx: commands.Context, minuten: int) -> None:
        if minuten < 5 or minuten > 1440:
            await self._reply(ctx, "\u274c Wert muss zwischen 5 und 1440 Minuten liegen.")
            return
        set_guild_setting(ctx.guild.id, "reminder_minutes", minuten)
        await self._reply(ctx, f"\u2705 Erinnerungen werden **{minuten} Minuten** vor Start gesendet.")

    @gruppe_setup.command(name="cleanup", description="Stellt die Ablaufzeit f\u00fcr inaktive Gruppen ein")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_cleanup(self, ctx: commands.Context, tage: int) -> None:
        if tage < 1 or tage > 90:
            await self._reply(ctx, "\u274c Wert muss zwischen 1 und 90 Tagen liegen.")
            return
        set_guild_setting(ctx.guild.id, "cleanup_days", tage)
        await self._reply(ctx, f"\u2705 Gruppen laufen nach **{tage} Tagen** Inaktivit\u00e4t ab.")

    @gruppe_setup.command(name="warnung", description="Stellt ein wie viele Tage vor Ablauf der Ersteller gewarnt wird")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_warnung(self, ctx: commands.Context, tage: int) -> None:
        settings = get_guild_settings(ctx.guild.id)
        if tage < 1 or tage >= settings["cleanup_days"]:
            await self._reply(
                ctx,
                f"\u274c Wert muss zwischen 1 und {settings['cleanup_days'] - 1} Tagen liegen "
                f"(kleiner als die Ablaufzeit von {settings['cleanup_days']} Tagen).",
            )
            return
        set_guild_setting(ctx.guild.id, "warning_days", tage)
        await self._reply(ctx, f"\u2705 Der Ersteller wird **{tage} Tage** vor Ablauf vorgewarnt.")

    @gruppe_setup.command(name="zeitzone", description="Setzt die Zeitzone f\u00fcr Termine (z.B. Europe/Berlin)")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_zeitzone(self, ctx: commands.Context, zeitzone: str) -> None:
        zeitzone = zeitzone.strip()
        if not is_valid_timezone(zeitzone):
            await self._reply(
                ctx,
                "\u274c Unbekannte Zeitzone. Bitte einen **IANA-Namen** angeben, z.B. "
                "`Europe/Berlin`, `Europe/London` oder `America/New_York`.",
            )
            return
        set_guild_setting(ctx.guild.id, "timezone", zeitzone)
        await self._reply(
            ctx,
            f"\u2705 Zeitzone auf **{zeitzone}** gesetzt. Termin-Eingaben werden ab jetzt "
            f"in dieser Zone interpretiert.",
        )

    @gruppe_setup.command(name="timeout", description="Stellt den Wartelisten-Timeout ein")
    @commands.guild_only()
    @commands.admin()
    async def gruppe_config_timeout(self, ctx: commands.Context, minuten: int) -> None:
        if minuten < 5 or minuten > 120:
            await self._reply(ctx, "\u274c Wert muss zwischen 5 und 120 Minuten liegen.")
            return
        set_guild_setting(ctx.guild.id, "waitlist_timeout_minutes", minuten)
        await self._reply(ctx, f"\u2705 Wartelisten-Timeout auf **{minuten} Minuten** gesetzt.")

    @gruppe_config_startende.error
    @gruppe_config_threadschliessen.error
    @gruppe_config_threadloeschen.error
    @gruppe_config_readonly.error
    @gruppe_config_archiv.error
    @gruppe_config_geschlossen.error
    @gruppe_config_loeschen.error
    @gruppe_config_info.error
    @gruppe_config_erinnerung.error
    @gruppe_config_cleanup.error
    @gruppe_config_warnung.error
    @gruppe_config_zeitzone.error
    @gruppe_config_timeout.error
    async def admin_error(self, ctx: commands.Context, error) -> None:
        # Reds admin()-Check wirft CheckFailure (nicht MissingPermissions).
        # NoPrivateMessage (guild_only) ist ebenfalls eine CheckFailure-Unterklasse
        # und wird hier absichtlich nicht mit der Admin-Meldung überschrieben.
        if isinstance(error, commands.NoPrivateMessage):
            return
        if isinstance(error, (commands.MissingPermissions, commands.CheckFailure)):
            await self._reply(
                ctx,
                "\u274c Nur die **@Admin-Rolle** (bzw. Server-/Bot-Owner) darf diese "
                "Einstellungen \u00e4ndern.",
            )

    async def _reply(
        self,
        ctx:     commands.Context,
        content: str = "",
        *,
        embed:   Optional[discord.Embed] = None,
        embeds:  Optional[list]          = None,
    ) -> None:
        kwargs: dict = {}
        if content:
            kwargs["content"] = content
        if embed:
            kwargs["embed"] = embed
        if embeds:
            kwargs["embeds"] = embeds
        if ctx.interaction:
            kwargs["ephemeral"] = True
            if ctx.interaction.response.is_done():
                await ctx.interaction.followup.send(**kwargs)
            else:
                await ctx.interaction.response.send_message(**kwargs)
        else:
            await ctx.send(**kwargs)

    def _group_ping(self, guild: Optional[discord.Guild], guild_id: int,
                    channel_id: Optional[int] = None):
        """
        Liefert (content, allowed_mentions) für eine von einem Spieler erstellte
        Gruppe. Die Ping-Rolle stammt aus dem Spiel-Profil des Channels (sonst Alt-
        Setting). Ist keine gesetzt/mehr vorhanden, wird kein Ping gesendet.
        """
        role_id = get_ping_role_for_channel(guild_id, channel_id)
        role    = guild.get_role(role_id) if (guild and role_id) else None
        if not role:
            return None, None
        return role.mention, discord.AllowedMentions(roles=[role])

        # ─────────────────────────────────────────────────────────────────────────
    # INTERACTION HANDLER
    # Alle Button/Select-Callbacks werden über on_interaction geroutet.
    # ─────────────────────────────────────────────────────────────────────────

    @commands.Cog.listener("on_interaction")
    async def on_interaction(self, interaction: discord.Interaction) -> None:
        if interaction.type != discord.InteractionType.component:
            return

        custom_id = interaction.data.get("custom_id", "")
        parts     = custom_id.split(":")

        if len(parts) < 2:
            return

        action  = parts[0]

        # ── DM-Aktionen (Vorwarnung / Ablauf) ─────────────────────────────────
        # Diese Buttons stecken in DMs, daher ist interaction.guild_id None und
        # die guild_id/group_id sind in der custom_id kodiert.
        if action == "group_extend":
            await self._handle_group_extend(interaction, parts)
            return
        if action == "group_recreate":
            await self._handle_group_recreate(interaction, parts)
            return
        if action == "overview_create":
            # Button unter der Übersicht → Erstell-Wizard starten.
            await self._begin_create_wizard(interaction)
            return
        if action == "history_copy":
            # Verlaufs-Auswahl → Gruppe aus Vorlage (ohne Spieler) neu erstellen.
            await self._handle_history_copy(interaction)
            return

        msg_id  = int(parts[1]) if parts[1].isdigit() else None

        # ── Dispatcher ────────────────────────────────────────────────────────
        handlers = {
            "group_join":             self._handle_join,
            "group_leave":            self._handle_leave,
            "group_finish":           self._handle_finish,
            "group_reopen":           self._handle_group_reopen,
            "group_manage":           self._handle_manage,
            "join_slot_select":       self._handle_join_slot_select,
            "join_class_select":      self._handle_join_class_select,
            "join_confirm":           self._handle_join_confirm,
            "join_cancel":            self._handle_join_cancel,
            "manage_members":         self._handle_manage_members,
            "manage_member_add":      self._handle_manage_member_add,
            "manage_member_add_slot": self._handle_manage_member_add_slot,
            "manage_member_add_class": self._handle_manage_member_add_class,
            "manage_member_add_user": self._handle_manage_member_add_user,
            "manage_member_add_external": self._handle_manage_member_add_external,
            "manage_slots":           self._handle_manage_slots,
            "manage_slot_add":        self._handle_manage_slot_add,
            "manage_slot_remove":     self._handle_manage_slot_remove,
            "manage_edit":            self._handle_manage_edit,
            "manage_transfer":        self._handle_manage_transfer,
            "manage_transfer_select": self._handle_manage_transfer_select,
            "manage_make_generic":    self._handle_manage_make_generic,
            "manage_delete":          self._handle_manage_delete,
            "manage_remove_member":   self._handle_manage_remove_member,
            "manage_back":            self._handle_manage_back,
            "manage_delete_confirm":  self._handle_manage_delete_confirm,
            "manage_delete_cancel":   self._handle_manage_delete_cancel,
            "edit_select":            self._handle_edit_select,
        }

        handler = handlers.get(action)
        if handler and msg_id:
            await handler(interaction, msg_id, parts)

    # ─────────────────────────────────────────────────────────────────────────
    # BEITRETEN-FLOW
    # ─────────────────────────────────────────────────────────────────────────

    async def _handle_join(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        # Sicherheitsnetz: falls der Button eine veraltete/temporäre ID trägt,
        # ist die Nachricht des Buttons selbst der Gruppen-Post.
        if not group and interaction.message:
            group = get_group_by_message(interaction.guild_id, interaction.message.id)
            if group:
                msg_id = interaction.message.id
        if not group:
            await interaction.response.send_message("❌ Gruppe nicht gefunden.", ephemeral=True)
            return

        user_id = interaction.user.id

        if is_user_in_group(group, user_id):
            await interaction.response.send_message(
                "ℹ️ Du bist bereits in dieser Gruppe.", ephemeral=True
            )
            return

        if is_user_in_waitlist(group, user_id):
            await interaction.response.send_message(
                "ℹ️ Du bist bereits auf der Warteliste.", ephemeral=True
            )
            return

        open_slots = get_open_slots(group)

        if not open_slots:
            # Auf Warteliste setzen
            await interaction.response.send_modal(
                WaitlistJoinModal(group, user_id, self.scheduler)
            )
            return

        # Session anlegen
        session_key = f"{interaction.guild_id}:{user_id}"
        single_slot_index = open_slots[0]["slot_index"] if len(open_slots) == 1 else None
        session = {
            "msg_id":     msg_id,
            "guild_id":   interaction.guild_id,
            "channel_id": group.get("channel_id"),
            "slot_index": single_slot_index,
            "class_display": None,
            "class_emoji":   None,
        }
        _join_sessions[session_key] = session
        # Bei nur einem offenen Slot ist der Slot bereits fix → Klasse vorbelegen,
        # damit das gefilterte Dropdown und der Bestätigen-Button sofort passen.
        if single_slot_index is not None:
            self._preset_session_class_for_slot(session, group, single_slot_index)

        view = build_join_slot_view(group, user_id, selected_slot_index=single_slot_index)
        if not view:
            await interaction.response.send_message("❌ Keine Slots verfügbar.", ephemeral=True)
            return

        embed = discord.Embed(
            title="🟢 Gruppe beitreten",
            description=(
                f"**{group.get('goal_custom') or group.get('goal', '?')}**\n\n"
                "Wähle deinen Slot und deine Klasse aus."
            ),
            color=COLOR_OPEN,
        )
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    def _preset_session_class_for_slot(self, session: dict, group: dict, slot_index: int) -> None:
        """
        Belegt die Session-Klasse passend zum gewählten Slot vor:
          - Klassen-Slot → feste Klasse (Auswahl ist eh vorgegeben)
          - Rollen-Slot  → zurücksetzen (Spieler MUSS eine konkrete Klasse wählen)
          - Frei-Slot    → zurücksetzen (Spieler muss aktiv wählen)
        Verhindert außerdem, dass eine vorher für einen anderen Slot getroffene
        Auswahl „hängen bleibt".
        """
        slot = next((s for s in group.get("slots", []) if s["slot_index"] == slot_index), None)
        if not slot:
            return
        stype = slot.get("slot_type")
        if stype == SLOT_TYPE_CLASS and slot.get("class_key"):
            cls = get_class_by_key(group.get("guild_id"), slot["class_key"], group.get("channel_id"))
            if cls:
                session["class_display"] = cls["name"]
                session["class_emoji"]   = cls.get("emoji", slot.get("emoji", "⚔️"))
                return
        # Rollen-Slot / Frei / unbekannt: Auswahl zurücksetzen → Klasse ist Pflicht.
        session["class_display"] = None
        session["class_emoji"]   = None

    async def _handle_join_slot_select(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        user_id     = interaction.user.id
        session_key = f"{interaction.guild_id}:{user_id}"
        session     = _join_sessions.get(session_key)
        if session is None:
            await interaction.response.defer()
            return

        selected = int(interaction.data["values"][0])
        session["slot_index"] = selected

        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        # Klasse an den neuen Slot anpassen und Dropdown passend neu aufbauen,
        # damit nur noch zum Slot passende Klassen/Rollen wählbar sind.
        self._preset_session_class_for_slot(session, group, selected)
        view = build_join_slot_view(group, user_id, selected_slot_index=selected)
        if view is None:
            await interaction.response.defer()
            return
        await interaction.response.edit_message(view=view)

    async def _handle_join_class_select(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        user_id     = interaction.user.id
        session_key = f"{interaction.guild_id}:{user_id}"
        if session_key not in _join_sessions:
            await interaction.response.defer()
            return

        value = interaction.data["values"][0]
        # Deaktivierter Platzhalter ("Bitte zuerst Slot wählen") – ignorieren.
        if ":" not in value:
            await interaction.response.defer()
            return
        # Format: "role:dd" oder "class:dieb"
        vtype, vkey = value.split(":", 1)

        if vtype == "role":
            role = ROLE_TYPES.get(vkey, {})
            _join_sessions[session_key]["class_display"] = role.get("name", vkey)
            _join_sessions[session_key]["class_emoji"]   = role.get("emoji", "❓")
        else:
            classes = load_classes(interaction.guild_id, interaction.channel_id)
            cls = next((c for c in classes if c["key"] == vkey), None)
            if cls:
                _join_sessions[session_key]["class_display"] = cls["name"]
                _join_sessions[session_key]["class_emoji"]   = cls.get("emoji", "⚔️")

        await interaction.response.defer()

    async def _handle_join_confirm(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        user_id     = interaction.user.id
        session_key = f"{interaction.guild_id}:{user_id}"
        session     = _join_sessions.get(session_key)

        if not session:
            await interaction.response.send_message("❌ Session abgelaufen.", ephemeral=True)
            return

        if not session.get("class_display"):
            await interaction.response.send_message(
                "⚠️ Bitte wähle erst deine Klasse aus.", ephemeral=True
            )
            return

        await interaction.response.send_modal(JoinConfirmModal(session_key, self))

    async def _handle_join_cancel(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        session_key = f"{interaction.guild_id}:{interaction.user.id}"
        _join_sessions.pop(session_key, None)
        await interaction.response.edit_message(
            content="❌ Abgebrochen.", embed=None, view=None
        )

    async def _complete_join(
        self,
        interaction: discord.Interaction,
        session_key: str,
        ingame_name: str,
    ) -> None:
        """Finalisiert den Beitritts-Flow nach Modal-Submit."""
        session = _join_sessions.pop(session_key, None)
        if not session:
            return

        guild_id  = session["guild_id"]
        msg_id    = session["msg_id"]
        group     = get_group_by_message(guild_id, msg_id)

        if not group:
            await interaction.followup.send("❌ Gruppe nicht gefunden.", ephemeral=True)
            return

        slot_index    = session.get("slot_index")
        class_display = session.get("class_display", "?")
        class_emoji   = session.get("class_emoji", "❓")
        user_id       = interaction.user.id
        username      = interaction.user.display_name

        # Wenn kein Slot gewählt → ersten offenen nehmen
        if slot_index is None:
            open_slots = get_open_slots(group)
            if not open_slots:
                await interaction.followup.send("❌ Keine Slots mehr verfügbar.", ephemeral=True)
                return
            slot_index = open_slots[0]["slot_index"]

        # Bei klassenspezifischen Slots ist die Klasse durch den Slot festgelegt.
        # Die Klassen-Auswahl aus dem Dropdown wird hier bewusst überschrieben,
        target_slot = next((s for s in group["slots"] if s["slot_index"] == slot_index), None)
        if target_slot and target_slot.get("slot_type") == SLOT_TYPE_CLASS and target_slot.get("class_key"):
            slot_cls = get_class_by_key(group.get("guild_id"), target_slot["class_key"], group.get("channel_id"))
            if slot_cls:
                class_display = slot_cls["name"]
                class_emoji   = slot_cls.get("emoji", target_slot.get("emoji", "⚔️"))
        elif target_slot and target_slot.get("slot_type") == SLOT_TYPE_ROLE and target_slot.get("role_key"):
            # Rollen-Slots verlangen eine KONKRETE Klasse mit passender default_role
            # ("beliebig" = jede Klasse). Nur wenn die Rolle gar keine Klasse hat,
            # ist die generische Rolle als Fallback erlaubt.
            rkey     = target_slot["role_key"]
            classes  = load_classes(group.get("guild_id"), group.get("channel_id"))
            concrete = classes if rkey == "beliebig" else [c for c in classes if rkey in class_roles(c)]
            sel_cls  = next((c for c in concrete if c["name"] == class_display), None)
            if sel_cls:
                class_display = sel_cls["name"]
                class_emoji   = sel_cls.get("emoji", target_slot.get("emoji", "⚔️"))
            elif concrete:
                # Slot verlangt eine konkrete Klasse, es kam aber keine gültige an.
                await interaction.followup.send(
                    "❌ Für diesen Slot musst du eine konkrete Klasse auswählen.",
                    ephemeral=True,
                )
                return

        success = fill_slot(
            group        = group,
            slot_index   = slot_index,
            user_id      = user_id,
            username     = username,
            ingame_name  = ingame_name,
            filled_class = class_display,
            filled_emoji = class_emoji,
        )

        if not success:
            await interaction.followup.send("❌ Slot ist bereits belegt.", ephemeral=True)
            return

        touch_group_activity(group)
        save_group(guild_id, group)

        # Ersteller benachrichtigen
        await notify_creator_join(
            self.bot, group, ingame_name, class_display, class_emoji, slot_index
        )

        # Beigetretenen Spieler im Forum-Thread pingen (findet so sofort den
        # richtigen Diskussionsbeitrag – auch bei vielen Beiträgen).
        await notify_join_in_forum(
            self.bot, group, user_id,
            ingame_name=ingame_name, class_display=class_display, class_emoji=class_emoji,
        )

        # Embed aktualisieren
        channel = interaction.guild.get_channel(group["channel_id"])
        if channel:
            try:
                message = await channel.fetch_message(msg_id)
                await message.edit(
                    embed=build_group_embed(group),
                    view=build_group_action_view(group),
                )
            except Exception:
                pass

        # Gruppe voll?
        if not get_open_slots(group):
            await notify_group_full(self.bot, group)

        # Übersicht aktualisieren (Belegung/Status geändert)
        await refresh_overview(self.bot, guild_id, group["channel_id"])

        await interaction.followup.send(
            f"✅ Du bist der Gruppe beigetreten als **{class_emoji} {class_display}**!",
            ephemeral=True,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # VERLASSEN
    # ─────────────────────────────────────────────────────────────────────────

    async def _handle_leave(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.send_message("❌ Gruppe nicht gefunden.", ephemeral=True)
            return

        user_id = interaction.user.id

        # Gruppenersteller kann nicht verlassen
        if user_id == group.get("creator_id"):
            await interaction.response.send_message(
                "❌ Als Gruppenersteller kannst du die Gruppe nicht verlassen. "
                "Nutze ⚙️ **Verwalten** → 🗑️ **Gruppe löschen** um sie aufzulösen.",
                ephemeral=True,
            )
            return

        # Warteliste zuerst prüfen
        if is_user_in_waitlist(group, user_id):
            remove_from_waitlist(group, user_id)
            touch_group_activity(group)
            save_group(interaction.guild_id, group)
            await interaction.response.send_message(
                "✅ Du wurdest von der Warteliste entfernt.", ephemeral=True
            )
            return

        slot_index = find_user_slot(group, user_id)
        if slot_index is None:
            await interaction.response.send_message(
                "ℹ️ Du bist nicht in dieser Gruppe.", ephemeral=True
            )
            return

        # Bestätigungs-View
        view = _LeaveConfirmView(group, slot_index, self)
        await interaction.response.send_message(
            "❓ Möchtest du die Gruppe wirklich verlassen?",
            view=view,
            ephemeral=True,
        )

    async def complete_leave(
        self,
        interaction: discord.Interaction,
        group:       Dict,
        slot_index:  int,
    ) -> None:
        """Führt das Verlassen durch nach Bestätigung."""
        guild_id = interaction.guild_id
        msg_id   = group["message_id"]

        # Interaktion sofort bestätigen, bevor DMs/Übersicht laufen (10062-Schutz).
        await interaction.response.edit_message(
            content="⏳ Du verlässt die Gruppe …", view=None
        )

        player_name = (
            group["slots"][slot_index].get("filled_by_ingame")
            or group["slots"][slot_index].get("filled_by_name", "?")
        )

        clear_slot(group, slot_index)
        touch_group_activity(group)
        save_group(guild_id, group)

        await notify_creator_leave(self.bot, group, player_name, slot_index)
        await notify_leave_in_forum(self.bot, group, player_name)
        await refresh_overview(self.bot, guild_id, group["channel_id"])
        await notify_subscribers(self.bot, group)   # freier Slot → Abonnenten

        # Embed aktualisieren
        channel = interaction.guild.get_channel(group["channel_id"])
        if channel:
            try:
                message = await channel.fetch_message(msg_id)
                await message.edit(
                    embed=build_group_embed(group),
                    view=build_group_action_view(group),
                )
            except Exception:
                pass

        # Nächsten Wartelisten-Spieler benachrichtigen
        await self.scheduler.notify_next_waitlist_public(group)

        try:
            await interaction.edit_original_response(
                content="✅ Du hast die Gruppe verlassen.", view=None
            )
        except discord.HTTPException:
            pass

    # ─────────────────────────────────────────────────────────────────────────
    # VERWALTUNG
    # ─────────────────────────────────────────────────────────────────────────

    async def _is_leader_or_admin(
        self, interaction: discord.Interaction, group: Dict
    ) -> bool:
        """
        True wenn der Nutzer der aktuelle Gruppenführer ODER ein Server-Admin ist
        (Server-Owner, Discord-Rechte Administrator/Server verwalten, oder Reds
        Admin-/Owner-Modell).
        """
        if interaction.user.id == group.get("creator_id"):
            return True
        return await self._is_admin(interaction)

    async def _is_admin(self, interaction: discord.Interaction) -> bool:
        """
        True wenn der Nutzer ein Server-Admin ist (Server-Owner, Discord-Rechte
        Administrator/Server verwalten, oder Reds Admin-/Owner-Modell).
        """
        user = interaction.user
        if interaction.guild and interaction.guild.owner_id == user.id:
            return True
        perms = getattr(user, "guild_permissions", None)
        if perms and (perms.administrator or perms.manage_guild):
            return True
        try:
            if await self.bot.is_owner(user) or await self.bot.is_admin(user):
                return True
        except Exception:
            pass
        return False

    async def _handle_manage(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.send_message("❌ Gruppe nicht gefunden.", ephemeral=True)
            return

        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.send_message(
                "❌ Nur der Gruppenführer oder ein Admin kann die Gruppe verwalten.", ephemeral=True
            )
            return

        embed = discord.Embed(
            title="⚙️ Gruppe verwalten",
            description=f"**{group.get('goal_custom') or group.get('goal', '?')}**",
            color=COLOR_OPEN,
        )
        is_admin = await self._is_admin(interaction)
        await interaction.response.send_message(
            embed=embed, view=build_manage_view(group, is_admin=is_admin), ephemeral=True
        )

    async def _handle_group_reopen(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        """Öffnet eine abgeschlossene Gruppe wieder (Leiter/Admin)."""
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.send_message("❌ Gruppe nicht gefunden.", ephemeral=True)
            return

        if group.get("status") != "finished":
            await interaction.response.send_message(
                "ℹ️ Diese Gruppe kann nicht mehr wieder geöffnet werden.", ephemeral=True
            )
            return

        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.send_message(
                "❌ Nur der Gruppenleiter oder ein Admin kann die Gruppe wieder öffnen.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        # Status/Timer zurücksetzen (setzt auch reopened_at → Auto-Ende-Timer neu)
        reopen_group(group)

        # Thread reaktivieren – oder neu erstellen, falls schon gelöscht.
        if group.get("thread_deleted") or not group.get("forum_thread_id"):
            group["forum_thread_id"] = None
            await create_forum_post(self.bot, group)
        else:
            reopened = await reopen_forum_post(self.bot, group)
            if not reopened:
                group["forum_thread_id"] = None
                await create_forum_post(self.bot, group)

        save_group(interaction.guild_id, group)

        # Post-Ansicht + Übersicht aktualisieren
        await self._refresh_group_message(group)
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])

    async def _handle_finish(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        """Gruppenleiter oder Admin markiert die Gruppe als abgeschlossen."""
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.send_message("❌ Gruppe nicht gefunden.", ephemeral=True)
            return

        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.send_message(
                "❌ Nur der Gruppenleiter oder ein Admin kann die Gruppe abschließen.", ephemeral=True
            )
            return

        view = _FinishConfirmView(group, self)
        await interaction.response.send_message(
            "✅ Gruppe als abgeschlossen markieren? "
            "Alle Mitglieder werden benachrichtigt. Der Beitrag bekommt einen "
            "**🔓 Wieder öffnen**-Button; der Diskussions-Thread wird später "
            "automatisch geschlossen und aufgeräumt.",
            view=view,
            ephemeral=True,
        )

    async def complete_finish(
        self, interaction: discord.Interaction, group: dict
    ) -> None:
        """
        Markiert die Gruppe als abgeschlossen (Status 'finished'). Der Post bleibt
        mit "Wieder öffnen"-Button erhalten; Thread & Post werden anschließend von
        der Aufräum-Pipeline (_task_lifecycle) zeitgesteuert behandelt.
        """
        from .notifications import notify_group_finished
        guild_id  = interaction.guild_id

        # Interaktion sofort bestätigen, bevor DMs/Übersicht laufen (10062-Schutz).
        await interaction.response.edit_message(
            content="⏳ Gruppe wird abgeschlossen …", view=None
        )

        # Gruppe beenden – Post bleibt vorerst mit "Wieder öffnen"-Button erhalten.
        # Thread schließen/löschen übernimmt die Aufräum-Pipeline (_task_lifecycle).
        set_group_ended(group, "finished")
        save_group(guild_id, group)

        # Alle Mitglieder benachrichtigen + Post auf Abgeschlossen-Ansicht bringen
        await notify_group_finished(self.bot, group)
        await self._refresh_group_message(group)
        await refresh_overview(self.bot, guild_id, group["channel_id"])

        try:
            await interaction.edit_original_response(
                content="✅ **Gruppe wurde abgeschlossen. GG!** Du kannst sie am Post wieder öffnen.",
                view=None,
            )
        except discord.HTTPException:
            pass

    async def _handle_manage_members(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        embed = discord.Embed(
            title="👥 Mitglieder verwalten",
            description=(
                "• **Entfernen:** Spieler aus der Gruppe nehmen.\n"
                "• **➕ Spieler manuell eintragen:** externe Teilnehmer (z. B. ohne "
                "Discord) auf einen freien Platz setzen, um diesen zu blocken."
            ),
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(
            embed=embed, view=build_manage_members_view(group)
        )

    async def _handle_manage_member_add(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.defer()
            return

        if not get_open_slots(group):
            await interaction.response.edit_message(
                embed=discord.Embed(
                    title="👥 Mitglieder verwalten",
                    description="ℹ️ Es ist kein Platz mehr frei. Füge zuerst unter "
                                "**🗂️ Plätze verwalten** einen Platz hinzu.",
                    color=COLOR_OPEN,
                ),
                view=build_manage_members_view(group),
            )
            return

        embed = discord.Embed(
            title="➕ Spieler manuell eintragen",
            description="Wähle den Platz, den der Spieler belegen soll.",
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(
            embed=embed, view=build_member_add_slot_view(group)
        )

    async def _handle_manage_member_add_slot(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.defer()
            return

        slot_index = int(interaction.data["values"][0])
        slot       = next((s for s in group["slots"] if s["slot_index"] == slot_index), None)
        if slot is None or slot.get("filled_by_id") is not None:
            await interaction.response.send_message(
                "❌ Dieser Platz ist nicht (mehr) frei.", ephemeral=True
            )
            return

        # Rollen-/Freitext-Slots lassen i. d. R. mehrere Klassen zu (z. B. DD →
        # Beschwörer/Jäger/…). Gibt es mehr als eine Option, erst die Klasse wählen
        # lassen; bei genau einer (z. B. Klassen-Slot) direkt zum Namens-Modal.
        options = _build_join_class_options_for_slot(
            slot, group.get("guild_id"), group.get("channel_id")
        )
        if len(options) > 1:
            embed = discord.Embed(
                title="➕ Spieler manuell eintragen",
                description=f"Slot {slot_index + 1}: {slot['emoji']} **{slot['display_name']}**\n"
                            "Wähle die Klasse/Rolle des Spielers.",
                color=COLOR_OPEN,
            )
            await interaction.response.edit_message(
                embed=embed, view=build_member_add_class_view(group, slot_index)
            )
            return

        display, emoji = self._resolve_fill_choice(
            group, options[0].value if options else "", slot
        )
        await self._show_member_add_target(interaction, group, slot_index, display, emoji)

    async def _handle_manage_member_add_class(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.defer()
            return

        slot_index = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
        slot       = next((s for s in group["slots"] if s["slot_index"] == slot_index), None)
        if slot is None or slot.get("filled_by_id") is not None:
            await interaction.response.send_message(
                "❌ Dieser Platz ist nicht (mehr) frei.", ephemeral=True
            )
            return

        display, emoji = self._resolve_fill_choice(
            group, interaction.data["values"][0], slot
        )
        await self._show_member_add_target(interaction, group, slot_index, display, emoji)

    def _resolve_fill_choice(self, group: Dict, value: str, slot: Dict) -> tuple:
        """
        Löst einen Auswahlwert ("class:<key>" / "role:<key>") in (Anzeigename, Emoji)
        auf. Fallback ist der Slot selbst (z. B. bei fehlender Auswahl).
        """
        if ":" in value:
            vtype, vkey = value.split(":", 1)
            if vtype == "class":
                cls = get_class_by_key(group.get("guild_id"), vkey, group.get("channel_id"))
                if cls:
                    return cls["name"], cls.get("emoji", "⚔️")
            role = ROLE_TYPES.get(vkey)
            if role:
                return role["name"], role["emoji"]
        return slot.get("display_name", "?"), slot.get("emoji", "❓")

    async def _show_member_add_target(
        self,
        interaction:   discord.Interaction,
        group:         Dict,
        slot_index:    int,
        class_display: str,
        class_emoji:   str,
    ) -> None:
        """
        Zeigt die Ziel-Auswahl: ein echtes Discord-Mitglied verknüpfen (zählt wie
        eine normale Anmeldung) ODER einen externen Spieler nur per Name eintragen.
        Die (nicht custom_id-sichere) Klassen-Info wird in einer kurzlebigen Session
        gehalten.
        """
        key = f"{interaction.guild_id}:{interaction.user.id}"
        _member_add_sessions[key] = {
            "msg_id":        group.get("message_id"),
            "slot_index":    slot_index,
            "class_display": class_display,
            "class_emoji":   class_emoji,
        }
        embed = discord.Embed(
            title="➕ Spieler manuell eintragen",
            description=(
                f"Slot {slot_index + 1}: {class_emoji} **{class_display}**\n\n"
                "• **Discord-Mitglied verknüpfen** – wird wie eine normale Anmeldung "
                "behandelt (echte Erwähnung, bekommt Gruppen-DMs).\n"
                "• **Externer Spieler** – nur ein Name, blockt den Platz (für Leute "
                "ohne Discord)."
            ),
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(
            embed=embed, view=build_member_add_target_view(group)
        )

    def _resolved_user_name(self, interaction: discord.Interaction, member_id: int) -> str:
        """Ermittelt den Anzeigenamen eines ausgewählten Users (auch wenn nicht gecacht)."""
        member = interaction.guild.get_member(member_id) if interaction.guild else None
        if member:
            return member.display_name
        data = interaction.data.get("resolved", {}) or {}
        m = (data.get("members") or {}).get(str(member_id)) or {}
        u = (data.get("users") or {}).get(str(member_id)) or {}
        return m.get("nick") or u.get("global_name") or u.get("username") or f"User {member_id}"

    async def _handle_manage_member_add_user(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.defer()
            return

        key  = f"{interaction.guild_id}:{interaction.user.id}"
        sess = _member_add_sessions.get(key)
        if not sess:
            await interaction.response.send_message(
                "⚠️ Die Auswahl ist abgelaufen. Bitte starte **➕ Spieler manuell "
                "eintragen** erneut.", ephemeral=True
            )
            return

        values = interaction.data.get("values") or []
        if not values:
            await interaction.response.defer()
            return
        member_id   = int(values[0])
        member_name = self._resolved_user_name(interaction, member_id)

        if is_user_in_group(group, member_id):
            await interaction.response.send_message(
                f"ℹ️ <@{member_id}> ist bereits in dieser Gruppe.", ephemeral=True
            )
            return

        await interaction.response.send_modal(
            AddMemberNameModal(sess, member_id, member_name, self)
        )

    async def _handle_manage_member_add_external(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.defer()
            return

        key  = f"{interaction.guild_id}:{interaction.user.id}"
        sess = _member_add_sessions.get(key)
        if not sess:
            await interaction.response.send_message(
                "⚠️ Die Auswahl ist abgelaufen. Bitte starte **➕ Spieler manuell "
                "eintragen** erneut.", ephemeral=True
            )
            return

        await interaction.response.send_modal(
            AddMemberNameModal(sess, None, None, self)
        )

    async def complete_member_add(
        self,
        interaction: discord.Interaction,
        session:     Dict,
        member_id:   Optional[int],
        member_name: Optional[str],
        ingame_name: str,
    ) -> None:
        """
        Trägt einen Spieler auf den in der Session hinterlegten Slot ein – entweder
        als verknüpftes Discord-Mitglied (``member_id`` gesetzt, zählt wie eine
        Anmeldung) oder als externen Spieler (nur Name, Platzhalter-Owner).
        """
        key           = f"{interaction.guild_id}:{interaction.user.id}"
        msg_id        = session.get("msg_id")
        slot_index    = session.get("slot_index")
        class_display = session.get("class_display")
        class_emoji   = session.get("class_emoji")

        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.send_message("❌ Gruppe nicht gefunden.", ephemeral=True)
            return

        slot = next((s for s in group["slots"] if s["slot_index"] == slot_index), None)
        if slot is None or slot.get("filled_by_id") is not None:
            await interaction.response.send_message(
                "❌ Dieser Platz ist nicht (mehr) frei.", ephemeral=True
            )
            return

        linked = member_id is not None
        if linked:
            if is_user_in_group(group, member_id):
                await interaction.response.send_message(
                    f"ℹ️ <@{member_id}> ist bereits in dieser Gruppe.", ephemeral=True
                )
                return
            owner_id     = member_id
            display_name = member_name or f"User {member_id}"
            ingame       = ingame_name or display_name
        else:
            if not ingame_name:
                await interaction.response.send_message(
                    "⚠️ Bitte gib einen Namen ein.", ephemeral=True
                )
                return
            # Externe Spieler haben keinen eigenen Discord-Account: Platzhalter-Owner
            # ist der Gruppenführer (bzw. bei führungslosen Gruppen der Admin).
            owner_id     = group.get("creator_id") or interaction.user.id
            display_name = ingame_name
            ingame       = ingame_name

        success = fill_slot(
            group        = group,
            slot_index   = slot_index,
            user_id      = owner_id,
            username     = display_name,
            ingame_name  = ingame,
            filled_class = class_display or slot["display_name"],
            filled_emoji = class_emoji or slot["emoji"],
        )
        if not success:
            await interaction.response.send_message(
                "❌ Der Platz konnte nicht belegt werden.", ephemeral=True
            )
            return
        slot["filled_external"] = not linked
        if linked:
            # Falls das Mitglied auf der Warteliste stand → dort entfernen.
            remove_from_waitlist(group, member_id)

        _member_add_sessions.pop(key, None)
        touch_group_activity(group)
        save_group(interaction.guild_id, group)

        # WICHTIG: Zuerst (schnell) auf die Modal-Interaction antworten – die
        # langsamen Netzwerk-Updates danach, sonst läuft das 3-Sekunden-Fenster der
        # Interaction ab (Fehler 10062 "Unknown interaction").
        #
        # Das ursprüngliche (ephemere) Menü wird direkt zurückgesetzt: Gibt es noch
        # freie Plätze, erscheint wieder die Slot-Auswahl, sodass sofort ein weiterer
        # Spieler eingetragen werden kann (ohne Rest-Auswahl des vorigen Spielers).
        who   = f"<@{member_id}>" if linked else f"**{ingame}**"
        label = f"{class_emoji or slot['emoji']} {class_display or slot['display_name']}"
        note  = f"✅ {who} ({label}) wurde auf Slot {slot_index + 1} eingetragen."

        if get_open_slots(group):
            embed = discord.Embed(
                title="➕ Spieler manuell eintragen",
                description=note + "\n\nWähle den nächsten Platz, um einen weiteren "
                                   "Spieler einzutragen.",
                color=COLOR_OPEN,
            )
            view = build_member_add_slot_view(group)
        else:
            embed = discord.Embed(
                title="👥 Mitglieder verwalten",
                description=note + "\n\nℹ️ Alle Plätze sind jetzt belegt.",
                color=COLOR_OPEN,
            )
            view = build_manage_members_view(group)

        await interaction.response.edit_message(embed=embed, view=view)

        # Im Forum-Thread ankündigen – verknüpfte Mitglieder werden dabei gepingt und
        # dem Thread als Teilnehmer hinzugefügt (wie bei einer normalen Anmeldung);
        # externe Spieler werden nur namentlich genannt (kein Ping).
        await notify_join_in_forum(
            self.bot, group, member_id if linked else None,
            ingame_name=ingame, class_display=class_display, class_emoji=class_emoji,
        )

        await self._refresh_group_message(group)
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])

    async def _handle_manage_remove_member(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        slot_index  = int(interaction.data["values"][0])
        slot        = next((s for s in group["slots"] if s["slot_index"] == slot_index), None)
        player_id   = slot["filled_by_id"] if slot else None
        player_name = (slot.get("filled_by_ingame") or slot.get("filled_by_name", "?")) if slot else "?"
        is_external = bool(slot.get("filled_external")) if slot else False

        clear_slot(group, slot_index)
        touch_group_activity(group)
        save_group(interaction.guild_id, group)

        # Spieler benachrichtigen – externe Spieler (Platzhalter-Owner =
        # Gruppenführer) jedoch NICHT, sonst bekäme der Eintragende die
        # "du wurdest entfernt"-DM.
        if player_id and not is_external:
            await notify_player_removed(self.bot, group, player_id)

        await notify_creator_removed(self.bot, group, player_name, slot_index)
        await notify_leave_in_forum(self.bot, group, player_name, removed=True)
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])
        await notify_subscribers(self.bot, group)   # freier Slot → Abonnenten

        # Nächsten Wartelisten-Spieler benachrichtigen
        await self.scheduler.notify_next_waitlist_public(group)

        # Embed aktualisieren
        channel = interaction.guild.get_channel(group["channel_id"])
        if channel:
            try:
                message = await channel.fetch_message(msg_id)
                await message.edit(
                    embed=build_group_embed(group),
                    view=build_group_action_view(group),
                )
            except Exception:
                pass

        # View neu bauen
        view = build_manage_members_view(group)
        embed = discord.Embed(
            title="👥 Mitglieder verwalten",
            description=f"✅ **{player_name}** wurde entfernt.",
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(embed=embed, view=view)

    # ── Plätze (Slots) hinzufügen / entfernen ─────────────────────────────────

    def _manage_slots_embed(self, group: Dict, note: Optional[str] = None) -> discord.Embed:
        """Übersichts-Embed für das Platz-Verwaltungsmenü."""
        cap   = get_max_players(group.get("guild_id"), group.get("channel_id"))
        count = len(group.get("slots", []))
        desc  = (
            f"Aktuell **{count}** Plätze (max. **{cap}**).\n\n"
            "➕ Neuen Platz (Rolle oder Klasse) hinzufügen – bis zur Maximalgröße.\n"
            "➖ Platz entfernen – auch belegte; der Spieler wird dann aus der "
            "Gruppe genommen."
        )
        if note:
            desc = f"{note}\n\n{desc}"
        return discord.Embed(title="🗂️ Plätze verwalten", description=desc, color=COLOR_OPEN)

    async def _handle_manage_slots(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.send_message(
                "❌ Nur der Gruppenführer oder ein Admin kann Plätze verwalten.",
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(
            embed=self._manage_slots_embed(group),
            view=build_manage_slots_view(group),
        )

    async def _handle_manage_slot_add(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.defer()
            return

        value = interaction.data["values"][0]
        if ":" not in value:
            await interaction.response.defer()
            return
        vtype, vkey = value.split(":", 1)

        if vtype == "role":
            role = ROLE_TYPES.get(vkey)
            if not role:
                await interaction.response.defer()
                return
            new_slot = add_slot(
                group, SLOT_TYPE_ROLE,
                display_name=role["name"], emoji=role["emoji"], role_key=vkey,
            )
        else:  # class
            cls = get_class_by_key(group.get("guild_id"), vkey, group.get("channel_id"))
            if not cls:
                await interaction.response.defer()
                return
            new_slot = add_slot(
                group, SLOT_TYPE_CLASS,
                display_name=cls["name"], emoji=cls.get("emoji", "⚔️"), class_key=vkey,
            )

        if new_slot is None:
            await interaction.response.edit_message(
                embed=self._manage_slots_embed(
                    group, note="🚫 Maximale Spielerzahl bereits erreicht."
                ),
                view=build_manage_slots_view(group),
            )
            return

        touch_group_activity(group)
        save_group(interaction.guild_id, group)

        await self._refresh_group_message(group)
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])
        await notify_subscribers(self.bot, group)   # neuer offener Slot → Abonnenten

        await interaction.response.edit_message(
            embed=self._manage_slots_embed(
                group,
                note=f"✅ Platz hinzugefügt: {new_slot['emoji']} **{new_slot['display_name']}**.",
            ),
            view=build_manage_slots_view(group),
        )

    async def _handle_manage_slot_remove(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return
        if not await self._is_leader_or_admin(interaction, group):
            await interaction.response.defer()
            return

        if len(group.get("slots", [])) <= 1:
            await interaction.response.edit_message(
                embed=self._manage_slots_embed(
                    group, note="⚠️ Der letzte verbleibende Platz kann nicht entfernt werden."
                ),
                view=build_manage_slots_view(group),
            )
            return

        slot_index  = int(interaction.data["values"][0])
        removed      = remove_slot(group, slot_index)
        if removed is None:
            await interaction.response.defer()
            return

        player_id   = removed.get("filled_by_id")
        player_name = removed.get("filled_by_ingame") or removed.get("filled_by_name", "?")
        is_external = bool(removed.get("filled_external"))

        touch_group_activity(group)
        save_group(interaction.guild_id, group)

        # War der Platz belegt, wird der Spieler aus der Gruppe genommen → melden.
        # Externe Spieler (Platzhalter-Owner = Gruppenführer) NICHT per DM anpingen,
        # sonst bekäme der Eintragende die "du wurdest entfernt"-Nachricht.
        if player_id:
            if not is_external:
                await notify_player_removed(self.bot, group, player_id)
            await notify_leave_in_forum(self.bot, group, player_name, removed=True)

        await self._refresh_group_message(group)
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])

        note = (
            f"✅ Platz entfernt – **{player_name}** wurde aus der Gruppe genommen."
            if player_id else
            f"✅ Platz {slot_index + 1} entfernt."
        )
        await interaction.response.edit_message(
            embed=self._manage_slots_embed(group, note=note),
            view=build_manage_slots_view(group),
        )

    async def _handle_manage_edit(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        embed = discord.Embed(
            title="✏️ Gruppe bearbeiten",
            description="Was möchtest du ändern?",
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(embed=embed, view=build_edit_view(group))

    async def _handle_edit_select(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group  = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        field = interaction.data["values"][0]
        modal_map = {
            "datetime":     EditDateTimeModal,
            "recurrence":   None,  # Select-basiert, wird separat behandelt
            "comment":      EditCommentModal,
            "level":        EditLevelModal,
            "goal":         EditGoalModal,
            "requirements": EditRequirementsModal,
        }

        modal_cls = modal_map.get(field)
        if modal_cls:
            await interaction.response.send_modal(modal_cls(group, self))
        elif field == "recurrence":
            await interaction.response.send_message(
                "Wiederholung:", view=EditRecurrenceView(group, self), ephemeral=True
            )

    async def _handle_manage_transfer(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        view = build_transfer_view(group)
        has_candidates = any(isinstance(c, ui.Select) for c in view.children)
        if not has_candidates:
            await interaction.response.edit_message(
                content="ℹ️ Es gibt keine anderen Mitglieder, an die du die Führung übergeben könntest.",
                embed=None,
                view=build_manage_view(group),
            )
            return

        embed = discord.Embed(
            title="👑 Führung übergeben",
            description="Wähle das Mitglied, das die neue Gruppenführung übernehmen soll.",
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(content=None, embed=embed, view=view)

    async def _handle_manage_transfer_select(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        slot_index = int(interaction.data["values"][0])
        slot = next((s for s in group["slots"] if s["slot_index"] == slot_index), None)
        if not slot or not slot.get("filled_by_id"):
            await interaction.response.edit_message(
                content="❌ Mitglied nicht gefunden.",
                embed=None,
                view=build_manage_view(group),
            )
            return

        old_leader_name = group.get("creator_name", "?")
        new_id     = slot["filled_by_id"]
        new_name   = slot.get("filled_by_name") or slot.get("filled_by_ingame") or "?"
        new_ingame = slot.get("filled_by_ingame")

        # Interaktion sofort bestätigen, bevor Post/Forum/Übersicht laufen (10062-Schutz).
        await interaction.response.edit_message(
            content="⏳ Führung wird übergeben …", embed=None, view=None
        )

        set_group_leader(group, new_id, new_name, new_ingame)
        touch_group_activity(group)
        save_group(interaction.guild_id, group)

        # Gruppen-Post aktualisieren (zeigt neuen Ersteller) + Forum benachrichtigen
        await self._refresh_group_message(group)
        await notify_leader_change_in_forum(
            self.bot, group, new_id, new_name, old_leader_name
        )
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])

        try:
            await interaction.edit_original_response(
                content=f"✅ Die Gruppenführung wurde an **{new_name}** übergeben.",
                embed=None,
                view=None,
            )
        except discord.HTTPException:
            pass

    async def _handle_manage_make_generic(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        """Wandelt eine Gruppe in eine offene Gruppe ohne Ersteller um (nur Admins)."""
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        if not await self._is_admin(interaction):
            await interaction.response.edit_message(
                content="❌ Nur ein Admin kann eine Gruppe in eine offene Gruppe umwandeln.",
                embed=None,
                view=build_manage_view(group, is_admin=False),
            )
            return

        if group.get("is_generic"):
            await interaction.response.edit_message(
                content="ℹ️ Diese Gruppe ist bereits eine offene Gruppe.",
                embed=None,
                view=build_manage_view(group, is_admin=True),
            )
            return

        # Interaktion sofort bestätigen, bevor Post/Übersicht laufen (10062-Schutz).
        await interaction.response.edit_message(
            content="⏳ Gruppe wird in eine offene Gruppe umgewandelt …", embed=None, view=None
        )

        make_group_generic(group)
        touch_group_activity(group)
        save_group(interaction.guild_id, group)

        await self._refresh_group_message(group)
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])

        try:
            await interaction.edit_original_response(
                content=(
                    "✅ Die Gruppe ist jetzt eine **offene Gruppe** ohne Ersteller. "
                    "Der bisherige Ersteller bleibt als normales Mitglied, die Verwaltung "
                    "übernehmen ab jetzt nur noch Admins."
                ),
                embed=None,
                view=None,
            )
        except discord.HTTPException:
            pass

    async def _handle_manage_delete(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        confirm_view = _DeleteConfirmView(group, self)
        await interaction.response.edit_message(
            content=(
                "⚠️ **Gruppe löschen?**\n"
                "• **Normal** – Post wird entfernt, der Diskussions-Thread wird erst später "
                "geschlossen und dann gelöscht/archiviert.\n"
                "• **Sofort** – Post **und** Thread werden sofort komplett entfernt."
            ),
            embed=None,
            view=confirm_view,
        )

    async def _handle_manage_delete_confirm(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        mode = parts[2] if len(parts) > 2 else "normal"
        await self._delete_group(interaction, group, mode=mode)

    async def _handle_manage_delete_cancel(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        embed = discord.Embed(
            title="⚙️ Gruppe verwalten",
            description=f"**{group.get('goal_custom') or group.get('goal', '?')}**",
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(
            content=None, embed=embed, view=build_manage_view(group)
        )

    async def _handle_manage_back(
        self, interaction: discord.Interaction, msg_id: int, parts: list
    ) -> None:
        group = get_group_by_message(interaction.guild_id, msg_id)
        if not group:
            await interaction.response.defer()
            return

        embed = discord.Embed(
            title="⚙️ Gruppe verwalten",
            description=f"**{group.get('goal_custom') or group.get('goal', '?')}**",
            color=COLOR_OPEN,
        )
        await interaction.response.edit_message(
            content=None, embed=embed, view=build_manage_view(group)
        )

    async def _delete_group(
        self, interaction: discord.Interaction, group: Dict, *, mode: str = "normal"
    ) -> None:
        """
        Löscht eine Gruppe.

        mode="normal": Post wird entfernt; der Thread durchläuft die Aufräum-
                       Pipeline (erst schließen, dann löschen/archivieren).
        mode="sofort": Post UND Thread werden sofort entfernt, Record gelöscht.
        """
        guild_id  = interaction.guild_id
        msg_id    = group.get("message_id")

        # Interaktion SOFORT bestätigen (3-Sekunden-Fenster), bevor die langsamen
        # Aufgaben (DMs, Forum, Übersicht) laufen (10062-Schutz).
        await interaction.response.edit_message(
            content="🗑️ **Gruppe wird gelöscht …**", embed=None, view=None
        )

        # Wer hat gelöscht? Ersteller vs. Admin → korrekte Meldung, Leiter wird
        # informiert, wenn ein Admin gelöscht hat.
        if interaction.user.id == group.get("creator_id"):
            reason = "vom Gruppenleiter gelöscht"
        else:
            reason = f"von einem Admin (**{interaction.user.display_name}**) gelöscht"
        await notify_group_deleted(
            self.bot, group, reason=reason, exclude_id=interaction.user.id
        )

        # Gruppe als beendet markieren und Post finalisieren (Archiv/löschen)
        set_group_ended(group, "deleted")
        await finalize_group_post(self.bot, group, allow_keep=False)
        group["post_finalized"] = True
        group["post_removed"]   = True

        if mode == "sofort":
            # Thread sofort löschen (Zusammenfassung ins Archiv, falls gesetzt)
            await delete_forum_post(self.bot, group, archive=True)
            delete_group(guild_id, msg_id)
            final_txt = "🗑️ **Gruppe und Thread wurden gelöscht.**"
        else:
            # Thread der Pipeline überlassen (erst schließen, dann löschen)
            save_group(guild_id, group)
            final_txt = (
                "🗑️ **Gruppe gelöscht.** Der Diskussions-Thread wird noch "
                "geschlossen und später gelöscht/archiviert."
            )

        await refresh_overview(self.bot, guild_id, group["channel_id"])

        try:
            await interaction.edit_original_response(content=final_txt, embed=None, view=None)
        except discord.HTTPException:
            pass

    async def apply_group_edit(
        self,
        interaction: discord.Interaction,
        group:       Dict,
        changes:     Dict,
    ) -> None:
        """
        Hilfsmethode: Wendet Änderungen an, speichert, aktualisiert Embed,
        benachrichtigt Mitglieder.
        """
        update_group_fields(group, **changes)
        touch_group_activity(group)
        save_group(interaction.guild_id, group)

        # Embed im Channel aktualisieren
        channel = interaction.guild.get_channel(group["channel_id"])
        if channel:
            try:
                message = await channel.fetch_message(group["message_id"])
                await message.edit(
                    embed=build_group_embed(group),
                    view=build_group_action_view(group),
                )
            except Exception:
                pass

        await notify_edit(self.bot, group, changes)
        await refresh_overview(self.bot, interaction.guild_id, group["channel_id"])

    # ─────────────────────────────────────────────────────────────────────────
    # DM-AKTIONEN: SUCHE AKTIV HALTEN / ERNEUT SUCHEN
    # ─────────────────────────────────────────────────────────────────────────

    async def _handle_group_extend(
        self, interaction: discord.Interaction, parts: list
    ) -> None:
        """
        Vorwarnungs-Button "Suche aktiv halten": setzt den Inaktivitäts-Timer
        zurück, damit die Gruppe weiter bestehen bleibt.
        custom_id-Format: group_extend:<guild_id>:<message_id>
        """
        if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
            return

        guild_id = int(parts[1])
        msg_id   = int(parts[2])
        group    = get_group_by_message(guild_id, msg_id)

        if not group or group.get("status") in ("expired", "closed", "finished"):
            await interaction.response.edit_message(
                content="ℹ️ Diese Gruppensuche existiert nicht mehr.",
                embed=None, view=None,
            )
            return

        if interaction.user.id != group.get("creator_id"):
            await interaction.response.send_message(
                "❌ Nur der Ersteller kann die Suche aktiv halten.", ephemeral=True
            )
            return

        touch_group_activity(group)
        save_group(guild_id, group)

        # Post im Channel aktualisieren (Footer zeigt neues Ablaufdatum)
        await self._refresh_group_message(group)

        expires = group.get("expires_at", "")[:10]
        await interaction.response.edit_message(
            content=(
                f"✅ **Deine Suche bleibt aktiv.**\n"
                f"Sie läuft nun frühestens am **{expires}** ab, sofern keine "
                f"weitere Aktivität stattfindet."
            ),
            embed=None, view=None,
        )

    async def _handle_group_recreate(
        self, interaction: discord.Interaction, parts: list
    ) -> None:
        """
        Ablauf-Button "Erneut suchen": postet eine abgelaufene Gruppe mit
        denselben Einstellungen erneut.
        custom_id-Format: group_recreate:<guild_id>:<group_id>
        """
        if len(parts) < 3 or not parts[1].isdigit():
            return

        guild_id = int(parts[1])
        group_id = parts[2]
        snapshot = get_expired_snapshot(group_id)

        if not snapshot:
            await interaction.response.edit_message(
                content="ℹ️ Diese Suche ist nicht mehr verfügbar und kann nicht erneut erstellt werden.",
                embed=None, view=None,
            )
            return

        if interaction.user.id != snapshot.get("creator_id"):
            await interaction.response.send_message(
                "❌ Nur der ursprüngliche Ersteller kann diese Suche erneut erstellen.",
                ephemeral=True,
            )
            return

        # Channel holen (DM → kein interaction.guild verfügbar)
        channel_id = snapshot["channel_id"]
        channel    = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception:
                await interaction.response.edit_message(
                    content="❌ Der Gruppen-Channel konnte nicht gefunden werden.",
                    embed=None, view=None,
                )
                return

        # Termin nur übernehmen wenn er in der Zukunft liegt
        dt = None
        dt_str = snapshot.get("datetime")
        if dt_str:
            try:
                parsed = datetime.fromisoformat(dt_str)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                if parsed > datetime.now(timezone.utc):
                    dt = parsed
            except ValueError:
                pass

        new_group = create_group(
            guild_id       = guild_id,
            channel_id     = channel_id,
            creator_id     = snapshot["creator_id"],
            creator_name   = snapshot.get("creator_name", interaction.user.display_name),
            creator_ingame = snapshot.get("creator_ingame"),
            goal           = snapshot.get("goal", ""),
            goal_custom    = snapshot.get("goal_custom"),
            player_count   = snapshot["player_count"],
            slots          = reset_slots(snapshot["slots"]),
            dt             = dt,
            recurrence     = snapshot.get("recurrence", "none"),
            comment        = snapshot.get("comment"),
            level_min      = snapshot.get("level_min"),
            level_max      = snapshot.get("level_max"),
            requirements   = snapshot.get("requirements"),
        )
        new_group["level_mode"] = snapshot.get("level_mode", "none")

        # Ersteller wieder in seinen ursprünglichen Slot setzen (falls vorhanden)
        creator_id = snapshot["creator_id"]
        old_slot = next(
            (s for s in snapshot.get("slots", []) if s.get("filled_by_id") == creator_id),
            None,
        )
        if old_slot is not None:
            idx = old_slot["slot_index"]
            if idx < len(new_group["slots"]):
                slot = new_group["slots"][idx]
                slot["filled_by_id"]     = creator_id
                slot["filled_by_name"]   = old_slot.get("filled_by_name")
                slot["filled_by_ingame"] = old_slot.get("filled_by_ingame")
                slot["filled_class"]     = old_slot.get("filled_class") or slot["display_name"]
                slot["filled_emoji"]     = old_slot.get("filled_emoji") or slot["emoji"]

        # Posten – ohne Buttons senden, echte ID holen, dann Buttons setzen.
        try:
            new_group["message_id"] = 0
            message = await channel.send(embed=build_group_embed(new_group))
            set_group_message_id(new_group, message.id)
            save_group(guild_id, new_group)
            await message.edit(view=build_group_action_view(new_group))

            # Forum-Diskussionspost erstellen (best effort).
            await create_forum_post(self.bot, new_group)
            save_group(guild_id, new_group)
            await message.edit(embed=build_group_embed(new_group))
            await refresh_overview(self.bot, guild_id, new_group["channel_id"], move_to_bottom=True)
            await notify_subscribers(self.bot, new_group)
        except Exception:
            await interaction.response.edit_message(
                content="❌ Die Suche konnte nicht erneut erstellt werden.",
                embed=None, view=None,
            )
            return

        # Snapshot verbrauchen
        delete_expired_snapshot(group_id)

        # Auch im Verlauf als Vorlage auffrischen.
        record_group_history(new_group)

        msg_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{message.id}"
        await interaction.response.edit_message(
            content=(
                f"✅ **Deine Suche wurde erneut erstellt!**\n"
                f"🔗 [Hier ansehen]({msg_url})"
            ),
            embed=None, view=None,
        )

    async def _handle_history_copy(self, interaction: discord.Interaction) -> None:
        """
        Startet aus einer Verlaufs-Vorlage den Erstell-Wizard (vorbefüllt, ohne
        Spieler, ohne Termin). Gepostet wird in den Ursprungs-Channel der Vorlage,
        damit das richtige Spiel-Profil (Klassen/Ziele) gilt.
        """
        values = interaction.data.get("values") or []
        if not values:
            await interaction.response.defer()
            return

        entry = get_history_entry(interaction.guild_id, values[0])
        if not entry:
            await interaction.response.send_message(
                "❌ Diese Vorlage ist nicht mehr verfügbar.", ephemeral=True
            )
            return

        channel_id = entry.get("channel_id") or get_group_channel(interaction.guild_id)
        if not channel_id or not interaction.guild.get_channel(channel_id):
            await interaction.response.send_message(
                "❌ Der ursprüngliche Gruppen-Channel existiert nicht mehr. "
                "Bitte erstelle die Gruppe über `/gruppe erstellen`.",
                ephemeral=True,
            )
            return

        if interaction.user.id in _wizard_sessions:
            del _wizard_sessions[interaction.user.id]

        state = build_state_from_group(
            entry,
            guild_id       = interaction.guild_id,
            channel_id     = channel_id,
            creator_id     = interaction.user.id,
            creator_name   = interaction.user.display_name,
            reset_datetime = True,
        )
        session = WizardSession(
            state       = state,
            on_complete = self._wizard_complete,
            on_cancel   = self._wizard_cancel,
        )
        _wizard_sessions[interaction.user.id] = session
        await session.start(interaction)

    # ─────────────────────────────────────────────────────────────────────────
    # READ-ONLY-ENFORCEMENT
    # ─────────────────────────────────────────────────────────────────────────

    async def _apply_readonly(self, channel: discord.TextChannel) -> bool:
        """
        Macht den Gruppen-Channel zu einem "nur Befehle"-Channel.

        Wichtig: Das Eingabefeld muss AKTIV bleiben, sonst lassen sich auch keine
        Slash-Commands tippen. Deshalb wird hier NICHT die Schreibrechte-Sperre
        gesetzt, stattdessen bleibt Schreiben+Slash-Commands erlaubt, und der
        on_message-Listener (_enforce_command_only) löscht jede getippte Nachricht
        sofort wieder. So wirkt der Channel wie read-only, Befehle gehen aber.

        Thread-Erstellung wird weiterhin per Permission unterbunden.
        Gibt True bei Erfolg zurück, False bei fehlenden Rechten.
        """
        guild = channel.guild
        try:
            await channel.set_permissions(
                guild.default_role,
                send_messages=True,
                use_application_commands=True,
                create_public_threads=False,
                create_private_threads=False,
                send_messages_in_threads=False,
                view_channel=True,
                reason="RO Group Finder: Gruppen-Channel nur für Befehle (Auto-Löschung)",
            )
            return True
        except discord.Forbidden:
            return False
        except discord.HTTPException:
            return False

    async def _clear_readonly(self, channel: discord.TextChannel) -> bool:
        """Hebt die Channel-Overwrites für @everyone wieder auf."""
        guild = channel.guild
        try:
            await channel.set_permissions(
                guild.default_role,
                overwrite=None,
                reason="RO Group Finder: Befehls-Modus aufgehoben",
            )
            return True
        except (discord.Forbidden, discord.HTTPException):
            return False

    @commands.Cog.listener("on_message")
    async def _enforce_command_only(self, message: discord.Message) -> None:
        """
        Hält den Gruppen-Channel frei von normalem Chat: löscht jede von einem
        normalen User getippte Nachricht sofort. Slash-Commands erzeugen keine
        Nachricht und bleiben daher unberührt.

        Ausgenommen: der Bot selbst und Moderatoren (Nachrichten verwalten).
        Greift nur wenn readonly_enforced für die Guild aktiv ist.
        """
        if message.guild is None or message.author.bot:
            return

        if message.channel.id not in get_group_channel_ids(message.guild.id):
            return

        if not get_guild_settings(message.guild.id).get("readonly_enforced"):
            return

        perms = getattr(message.author, "guild_permissions", None)
        if perms and (perms.manage_messages or perms.administrator):
            return

        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return

        # Privat per DM hinweisen – kein öffentlicher Post im Channel. Sind die
        # DMs des Nutzers zu, passiert nichts (die Nachricht ist trotzdem gelöscht).
        try:
            await message.author.send(
                f"ℹ️ Der Kanal {message.channel.mention} ist **nur für `/gruppe`-Befehle** – "
                f"deine Nachricht wurde dort entfernt.\n"
                f"Zum Austausch nutze bitte den Forum-Beitrag der jeweiligen Gruppe."
            )
        except (discord.Forbidden, discord.HTTPException):
            pass

    async def _refresh_group_message(self, group: Dict) -> None:
        """Aktualisiert Embed + View des Gruppen-Posts im Channel (best effort)."""
        channel_id = group.get("channel_id")
        msg_id     = group.get("message_id")
        if not channel_id or not msg_id:
            return
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception:
                return
        try:
            message = await channel.fetch_message(msg_id)
            await message.edit(
                embed=build_group_embed(group),
                view=build_group_action_view(group),
            )
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# BENACHRICHTIGUNGS-EINSTELLUNGEN (pro Spieler)
# ─────────────────────────────────────────────────────────────────────────────

def _notif_prefs_embed(prefs: Dict[str, bool]) -> discord.Embed:
    """Baut das Übersichts-Embed für die Benachrichtigungs-Einstellungen."""
    lines = []
    for key, meta in NOTIFICATION_CATEGORIES.items():
        state = "✅" if prefs.get(key, True) else "🚫"
        lines.append(f"{state} {meta['emoji']} **{meta['label']}** – {meta['desc']}")
    return discord.Embed(
        title="🔔 Deine Benachrichtigungen",
        description=(
            "Wähle unten aus, welche **DMs** du vom Bot erhalten möchtest. "
            "Alles was du **abwählst**, wird nicht mehr gesendet.\n\n"
            + "\n".join(lines)
        ),
        color=COLOR_OPEN,
    )


class _NotifPrefsView(ui.View):
    """Ephemeral-View mit Mehrfachauswahl zum An-/Abschalten von Benachrichtigungen."""

    def __init__(self, user_id: int, prefs: Dict[str, bool]):
        super().__init__(timeout=180)
        self.user_id = user_id

        options = [
            discord.SelectOption(
                label=meta["label"],
                value=key,
                emoji=meta["emoji"],
                description=meta["desc"][:100],
                default=prefs.get(key, True),
            )
            for key, meta in NOTIFICATION_CATEGORIES.items()
        ]
        sel = ui.Select(
            placeholder="Aktive Benachrichtigungen wählen...",
            min_values=0,
            max_values=len(options),
            options=options,
        )
        sel.callback = self._callback
        self.add_item(sel)

    async def _callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "❌ Das sind nicht deine Einstellungen.", ephemeral=True
            )
            return

        selected  = set(interaction.data.get("values", []))
        new_prefs = {key: (key in selected) for key in NOTIFICATION_CATEGORIES}
        set_user_notif_prefs(self.user_id, new_prefs)

        # View mit aktualisierten Häkchen neu aufbauen
        await interaction.response.edit_message(
            embed=_notif_prefs_embed(new_prefs),
            view=_NotifPrefsView(self.user_id, new_prefs),
        )


# ─────────────────────────────────────────────────────────────────────────────
# ABO / LFG-ALARM (pro Spieler)
# ─────────────────────────────────────────────────────────────────────────────

def _abo_embed(sub: Dict, guild_id: Optional[int] = None) -> discord.Embed:
    """Übersichts-Embed des aktuellen Abos."""
    lines = []
    if sub.get("all"):
        lines.append("🔔 **Alle neuen Gruppen**")
    if sub.get("goals"):
        gm = {g["key"]: g for g in load_goals(guild_id)}
        lines.append("🎯 **Ziele:** " + ", ".join(gm.get(k, {}).get("name", k) for k in sub["goals"]))
    if sub.get("roles"):
        lines.append("🎭 **Rollen:** " + ", ".join(ROLE_TYPES.get(k, {}).get("name", k) for k in sub["roles"]))
    if sub.get("classes"):
        cm = {c["key"]: c for c in load_classes(guild_id)}
        lines.append("⚔️ **Klassen:** " + ", ".join(cm.get(k, {}).get("name", k) for k in sub["classes"]))

    desc = (
        "Du bekommst eine **DM**, sobald eine passende Gruppe entsteht oder ein "
        "passender Platz frei wird.\n\n"
    )
    desc += "\n".join(lines) if lines else "*Aktuell hast du nichts abonniert.*"
    return discord.Embed(title="🔔 Deine Abos", description=desc, color=COLOR_OPEN)


class _AboView(ui.View):
    """Ephemere Verwaltung der Abos (Ziele / Rollen / Klassen / alle)."""

    def __init__(self, user_id: int, guild_id: int, sub: Dict):
        super().__init__(timeout=180)
        self.user_id  = user_id
        self.guild_id = guild_id
        self.sub      = sub

        goals = load_goals(guild_id)
        if goals:
            g_opts = [
                discord.SelectOption(
                    label=g["name"][:100], value=g["key"],
                    emoji=g.get("emoji") or None, default=g["key"] in sub["goals"],
                )
                for g in goals[:25]
            ]
            self.add_item(self._make_select("Ziele abonnieren…", g_opts, 0, self._on_goals))

        r_opts = [
            discord.SelectOption(
                label=r["name"], value=k, emoji=r.get("emoji") or None,
                default=k in sub["roles"],
            )
            for k, r in ROLE_TYPES.items()
        ]
        self.add_item(self._make_select("Rollen abonnieren…", r_opts, 1, self._on_roles))

        classes = load_classes(self.guild_id)
        if classes:
            c_opts = [
                discord.SelectOption(
                    label=c["name"][:100], value=c["key"],
                    description=(c.get("description") or None) and c["description"][:100],
                    emoji=c.get("emoji") or None, default=c["key"] in sub["classes"],
                )
                for c in classes[:25]
            ]
            self.add_item(self._make_select("Klassen abonnieren…", c_opts, 2, self._on_classes))

        all_on = sub.get("all")
        btn = ui.Button(
            label="🔔 Alle neuen Gruppen: AN" if all_on else "🔕 Alle neuen Gruppen: AUS",
            style=discord.ButtonStyle.success if all_on else discord.ButtonStyle.secondary,
            row=3,
        )
        btn.callback = self._on_toggle_all
        self.add_item(btn)

    @staticmethod
    def _make_select(placeholder, options, row, callback) -> ui.Select:
        sel = ui.Select(placeholder=placeholder, min_values=0,
                        max_values=len(options), options=options, row=row)
        sel.callback = callback
        return sel

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ Das sind nicht deine Abos.", ephemeral=True)
            return False
        return True

    async def _save_and_refresh(self, interaction: discord.Interaction) -> None:
        set_user_subscription(self.guild_id, self.user_id, self.sub)
        await interaction.response.edit_message(
            embed=_abo_embed(self.sub, self.guild_id),
            view=_AboView(self.user_id, self.guild_id, self.sub),
        )

    async def _on_goals(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        self.sub["goals"] = list(interaction.data.get("values", []))
        await self._save_and_refresh(interaction)

    async def _on_roles(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        self.sub["roles"] = list(interaction.data.get("values", []))
        await self._save_and_refresh(interaction)

    async def _on_classes(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        self.sub["classes"] = list(interaction.data.get("values", []))
        await self._save_and_refresh(interaction)

    async def _on_toggle_all(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        self.sub["all"] = not self.sub.get("all")
        await self._save_and_refresh(interaction)


# ─────────────────────────────────────────────────────────────────────────────
# LEAVE CONFIRM VIEW
# ─────────────────────────────────────────────────────────────────────────────

class _LeaveConfirmView(ui.View):
    def __init__(self, group: Dict, slot_index: int, cog: ROGroupFinder):
        super().__init__(timeout=60)
        self.group      = group
        self.slot_index = slot_index
        self.cog        = cog

    @ui.button(label="✅ Ja, verlassen", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        await self.cog.complete_leave(interaction, self.group, self.slot_index)

    @ui.button(label="✕ Abbrechen", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.edit_message(content="Abgebrochen.", view=None)


# ─────────────────────────────────────────────────────────────────────────────
# FINISH CONFIRM VIEW
# ─────────────────────────────────────────────────────────────────────────────

class _FinishConfirmView(ui.View):
    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__(timeout=60)
        self.group = group
        self.cog   = cog

    @ui.button(label="✅ Ja, abschließen", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction: discord.Interaction, button: ui.Button):
        await self.cog.complete_finish(interaction, self.group)

    @ui.button(label="✕ Abbrechen", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.edit_message(content="Abgebrochen.", view=None)


# ─────────────────────────────────────────────────────────────────────────────
# DELETE CONFIRM VIEW
# ─────────────────────────────────────────────────────────────────────────────

class _DeleteConfirmView(ui.View):
    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__(timeout=60)
        self.group = group
        self.cog   = cog
        msg_id     = str(group.get("message_id", ""))
        self.add_item(ui.Button(
            label="🗑️ Normal löschen",
            style=discord.ButtonStyle.danger,
            custom_id=f"manage_delete_confirm:{msg_id}:normal",
        ))
        self.add_item(ui.Button(
            label="💥 Sofort alles löschen",
            style=discord.ButtonStyle.danger,
            custom_id=f"manage_delete_confirm:{msg_id}:sofort",
        ))
        self.add_item(ui.Button(
            label="✕ Abbrechen",
            style=discord.ButtonStyle.secondary,
            custom_id=f"manage_delete_cancel:{msg_id}",
        ))


# ─────────────────────────────────────────────────────────────────────────────
# SPIEL-PROFIL-SETUP VIEW  (/gruppe-setup spiele – Spiel → Channel + Forum)
# ─────────────────────────────────────────────────────────────────────────────

class _ProfileSetupView(ui.View):
    """
    Ephemeres Menü für Admins: Spiel wählen → Gruppen-Channel + Forum zuordnen und
    als Spiel-Profil speichern. Mehrfach nutzbar, um mehrere Spiele einzurichten.
    """

    # Sentinel: Ping-Rolle wurde in dieser Sitzung nicht angefasst (→ beim Speichern
    # unverändert lassen, statt eine bestehende Rolle zu überschreiben).
    _PING_UNSET = object()

    def __init__(self, cog: "ROGroupFinder", guild_id: int, presets: List[Dict]):
        super().__init__(timeout=300)
        self.cog      = cog
        self.guild_id = guild_id
        self._names   = {p["key"]: p["game_name"] for p in presets}
        self.sel_game_key: Optional[str]      = None
        self.sel_group_channel_id: Optional[int] = None
        self.sel_forum_channel_id: Optional[int] = None
        # None = Ping aus, int = Rollen-ID, _PING_UNSET = nicht angefasst.
        self.sel_ping_role_id: Any = self._PING_UNSET
        self._status: str = ""

        game_opts = [
            discord.SelectOption(label=p["game_name"][:100], value=p["key"],
                                 description=f"Preset: {p['key']}"[:100])
            for p in presets[:25]
        ]
        self.game_select = ui.Select(placeholder="1) Spiel wählen…", options=game_opts, row=0)
        self.game_select.callback = self._on_game
        self.add_item(self.game_select)

        self.group_select = ui.ChannelSelect(
            placeholder="2) Gruppen-Channel wählen…",
            channel_types=[discord.ChannelType.text], row=1,
        )
        self.group_select.callback = self._on_group
        self.add_item(self.group_select)

        self.forum_select = ui.ChannelSelect(
            placeholder="3) Forum-Channel wählen (optional)…",
            channel_types=[discord.ChannelType.forum], row=2,
        )
        self.forum_select.callback = self._on_forum
        self.add_item(self.forum_select)

        # Leere Auswahl erlaubt (min_values=0) → bedeutet „Ping aus".
        self.ping_select = ui.RoleSelect(
            placeholder="4) Ping-Rolle wählen (optional, leer = aus)…",
            min_values=0, max_values=1, row=3,
        )
        self.ping_select.callback = self._on_ping
        self.add_item(self.ping_select)

        save_btn = ui.Button(label="💾 Speichern", style=discord.ButtonStyle.success, row=4)
        save_btn.callback = self._on_save
        self.add_item(save_btn)

        remove_btn = ui.Button(label="🗑️ Channel-Zuordnung entfernen",
                               style=discord.ButtonStyle.danger, row=4)
        remove_btn.callback = self._on_remove
        self.add_item(remove_btn)

    def _guild(self) -> Optional[discord.Guild]:
        return self.cog.bot.get_guild(self.guild_id)

    def build_embed(self, guild: Optional[discord.Guild] = None) -> discord.Embed:
        guild = guild or self._guild()
        embed = discord.Embed(
            title="🎮 Spiele einrichten",
            description=(
                "Ordne jedem Spiel einen **Gruppen-Channel** und ein **Forum** zu und klicke "
                "**Speichern**. Wiederhole das für weitere Spiele.\n"
            ),
            color=COLOR_OPEN,
        )
        # Aktuelle Auswahl
        dash = "—"
        sel_game = self._names.get(self.sel_game_key, dash)
        gch = guild.get_channel(self.sel_group_channel_id) if (guild and self.sel_group_channel_id) else None
        fch = guild.get_channel(self.sel_forum_channel_id) if (guild and self.sel_forum_channel_id) else None
        gch_m = gch.mention if gch else dash
        fch_m = fch.mention if fch else dash
        if self.sel_ping_role_id is self._PING_UNSET:
            ping_m = "(unverändert)"
        elif self.sel_ping_role_id is None:
            ping_m = "aus"
        else:
            prole = guild.get_role(self.sel_ping_role_id) if guild else None
            ping_m = prole.mention if prole else f"<@&{self.sel_ping_role_id}>"
        embed.add_field(
            name="Aktuelle Auswahl",
            value=(f"Spiel: **{sel_game}**\n"
                   f"Gruppen-Channel: {gch_m}\n"
                   f"Forum: {fch_m}\n"
                   f"Ping-Rolle: {ping_m}"),
            inline=False,
        )
        # Bereits konfigurierte Profile
        profiles = list_profiles(self.guild_id)
        if profiles:
            lines = []
            for p in profiles:
                c = guild.get_channel(p.get("group_channel_id") or 0) if guild else None
                f = guild.get_channel(p.get("forum_channel_id") or 0) if guild else None
                r = guild.get_role(p.get("ping_role_id") or 0) if guild else None
                game_name = p.get("game_name", p.get("game_key", "?"))
                c_m = c.mention if c else dash
                f_m = f.mention if f else dash
                r_m = r.mention if r else dash
                lines.append(f"**{game_name}** → {c_m} (Forum: {f_m}, Ping: {r_m})")
            embed.add_field(name="Eingerichtete Spiele", value="\n".join(lines), inline=False)
        if self._status:
            embed.add_field(name="​", value=self._status, inline=False)
        return embed

    async def _refresh(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(embed=self.build_embed(interaction.guild), view=self)

    async def _on_game(self, interaction: discord.Interaction) -> None:
        self.sel_game_key = self.game_select.values[0]
        self._status = ""
        await self._refresh(interaction)

    async def _on_group(self, interaction: discord.Interaction) -> None:
        self.sel_group_channel_id = self.group_select.values[0].id
        self._status = ""
        await self._refresh(interaction)

    async def _on_forum(self, interaction: discord.Interaction) -> None:
        self.sel_forum_channel_id = self.forum_select.values[0].id
        self._status = ""
        await self._refresh(interaction)

    async def _on_ping(self, interaction: discord.Interaction) -> None:
        # Leere Auswahl → Ping aus (None); sonst die gewählte Rollen-ID.
        self.sel_ping_role_id = self.ping_select.values[0].id if self.ping_select.values else None
        self._status = ""
        await self._refresh(interaction)

    async def _on_save(self, interaction: discord.Interaction) -> None:
        if not self.sel_game_key or not self.sel_group_channel_id:
            self._status = "⚠️ Bitte mindestens **Spiel** und **Gruppen-Channel** wählen."
            await self._refresh(interaction)
            return

        # Gruppen-Channel darf nicht schon einem ANDEREN Spiel zugeordnet sein.
        existing = get_profile_by_channel(self.guild_id, self.sel_group_channel_id)
        if existing and existing.get("game_key") != self.sel_game_key:
            self._status = (f"⚠️ <#{self.sel_group_channel_id}> gehört bereits zu "
                            f"**{existing.get('game_name', existing.get('game_key'))}**. "
                            f"Entferne es zuerst oder wähle einen anderen Channel.")
            await self._refresh(interaction)
            return

        prof = add_or_update_profile(
            self.guild_id, self.sel_game_key,
            self.sel_group_channel_id, self.sel_forum_channel_id,
        )
        if prof is None:
            self._status = f"❌ Preset `{self.sel_game_key}` konnte nicht geladen werden."
            await self._refresh(interaction)
            return

        # Ping-Rolle nur übernehmen, wenn sie in dieser Sitzung angefasst wurde –
        # sonst bleibt eine bereits gesetzte Rolle des Profils erhalten.
        if self.sel_ping_role_id is not self._PING_UNSET:
            set_profile_field(self.guild_id, self.sel_group_channel_id,
                              "ping_role_id", self.sel_ping_role_id)

        # Readonly anwenden (falls serverweit aktiv) und Übersicht posten.
        guild = interaction.guild
        channel = guild.get_channel(self.sel_group_channel_id) if guild else None
        if isinstance(channel, discord.TextChannel) and \
                get_guild_settings(self.guild_id).get("readonly_enforced"):
            await self.cog._apply_readonly(channel)
        await refresh_overview(self.cog.bot, self.guild_id, self.sel_group_channel_id, move_to_bottom=True)

        self._status = (f"✅ **{prof.get('game_name', self.sel_game_key)}** → "
                        f"<#{self.sel_group_channel_id}> gespeichert "
                        f"({len(prof.get('classes', []))} Klassen, {len(prof.get('goals', []))} Ziele).")
        # Auswahl für das nächste Spiel zurücksetzen.
        self.sel_game_key = None
        self.sel_group_channel_id = None
        self.sel_forum_channel_id = None
        self.sel_ping_role_id = self._PING_UNSET
        await self._refresh(interaction)

    async def _on_remove(self, interaction: discord.Interaction) -> None:
        if not self.sel_group_channel_id:
            self._status = "⚠️ Wähle den **Gruppen-Channel** des zu entfernenden Spiels."
            await self._refresh(interaction)
            return
        ok = remove_profile(self.guild_id, self.sel_group_channel_id)
        self._status = (f"🗑️ Zuordnung für <#{self.sel_group_channel_id}> entfernt."
                        if ok else "ℹ️ Für diesen Channel war kein Spiel eingerichtet.")
        self.sel_group_channel_id = None
        await self._refresh(interaction)


# ─────────────────────────────────────────────────────────────────────────────
# JOIN CONFIRM MODAL (In-Game-Name eingeben)
# ─────────────────────────────────────────────────────────────────────────────

class JoinConfirmModal(ui.Modal, title="Beitreten bestätigen"):
    ingame_name = ui.TextInput(
        label="Dein In-Game-Name",
        max_length=50,
    )

    def __init__(self, session_key: str, cog: ROGroupFinder):
        super().__init__()
        self.session_key = session_key
        self.cog         = cog
        # Platzhalter spielabhängig (session_key = "{guild_id}:{user_id}")
        try:
            guild_id = int(session_key.split(":", 1)[0])
        except (ValueError, IndexError):
            guild_id = None
        channel_id = (_join_sessions.get(session_key) or {}).get("channel_id")
        self.ingame_name.placeholder = get_char_placeholder(guild_id, channel_id)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.cog._complete_join(
            interaction, self.session_key, self.ingame_name.value.strip()
        )


# ─────────────────────────────────────────────────────────────────────────────
# WAITLIST JOIN MODAL
# ─────────────────────────────────────────────────────────────────────────────

class WaitlistJoinModal(ui.Modal, title="Warteliste beitreten"):
    ingame_name = ui.TextInput(
        label="Dein In-Game-Name",
        max_length=50,
    )
    class_input = ui.TextInput(
        label="Deine Klasse / Rolle",
        placeholder="z.B. Dieb, Magier, Heiler, ...",
        max_length=30,
    )

    def __init__(self, group: Dict, user_id: int, scheduler: GroupScheduler):
        super().__init__()
        self.group     = group
        self.user_id   = user_id
        self.scheduler = scheduler
        # Platzhalter spielabhängig (aus dem Profil des Gruppen-Channels)
        self.ingame_name.placeholder = get_char_placeholder(group.get("guild_id"), group.get("channel_id"))

    async def on_submit(self, interaction: discord.Interaction):
        position = add_to_waitlist(
            group         = self.group,
            user_id       = self.user_id,
            username      = interaction.user.display_name,
            ingame_name   = self.ingame_name.value.strip(),
            class_display = self.class_input.value.strip(),
            class_emoji   = "⚔️",
        )
        touch_group_activity(self.group)
        save_group(self.group["guild_id"], self.group)
        await notify_waitlist_joined(
            interaction.client, self.group, self.user_id, position
        )
        await interaction.response.send_message(
            f"⏳ Du bist auf **Platz {position}** der Warteliste.", ephemeral=True
        )


# ─────────────────────────────────────────────────────────────────────────────
# MANUELLER SPIELER-EINTRAG (Discord-Mitglied verknüpfen oder externer Name)
# ─────────────────────────────────────────────────────────────────────────────

class AddMemberNameModal(ui.Modal):
    """
    Namenseingabe für den manuellen Spieler-Eintrag.

    - Verknüpftes Discord-Mitglied (``member_id`` gesetzt): In-Game-Name optional,
      Vorgabe ist der Discord-Anzeigename.
    - Externer Spieler (``member_id`` None): Name ist Pflicht.
    """

    def __init__(self, session: Dict, member_id: Optional[int],
                 member_name: Optional[str], cog: ROGroupFinder):
        self.linked      = member_id is not None
        super().__init__(title="Spieler verknüpfen" if self.linked else "Externen Spieler eintragen")
        self.session     = session
        self.member_id   = member_id
        self.member_name = member_name
        self.cog         = cog
        self.name_input = ui.TextInput(
            label="In-Game-Name",
            required=not self.linked,
            max_length=50,
            placeholder=(member_name if self.linked else "z. B. In-Game-Name des Spielers"),
        )
        self.add_item(self.name_input)

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.complete_member_add(
            interaction, self.session, self.member_id, self.member_name,
            self.name_input.value.strip(),
        )


# ─────────────────────────────────────────────────────────────────────────────
# EDIT MODALS
# ─────────────────────────────────────────────────────────────────────────────

class EditDateTimeModal(ui.Modal, title="Datum & Zeit ändern"):
    date_input = ui.TextInput(label="Datum (TT.MM.JJJJ)", placeholder="17.11.2024", max_length=10)
    time_input = ui.TextInput(label="Uhrzeit (HH:MM)",    placeholder="21:00",      max_length=5)

    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__()
        self.group = group
        self.cog   = cog

    async def on_submit(self, interaction: discord.Interaction):
        raw    = f"{self.date_input.value.strip()} {self.time_input.value.strip()}"
        dt_utc = parse_local_input(raw, interaction.guild_id)
        if dt_utc is None:
            await interaction.response.send_message(
                "❌ Ungültiges Format. Bitte Datum als **TT.MM.JJJJ** und "
                "Uhrzeit als **HH:MM** eingeben (z.B. `24.12.2026` / `20:30`).",
                ephemeral=True,
            )
            return
        await self.cog.apply_group_edit(interaction, self.group, {"datetime": dt_utc.isoformat()})
        await interaction.response.send_message("✅ Datum & Zeit aktualisiert.", ephemeral=True)


class EditCommentModal(ui.Modal, title="Kommentar ändern"):
    comment = ui.TextInput(
        label="Kommentar", style=discord.TextStyle.paragraph,
        max_length=300, required=False,
    )

    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__()
        self.group = group
        self.cog   = cog

    async def on_submit(self, interaction: discord.Interaction):
        text = self.comment.value.strip()
        await self.cog.apply_group_edit(interaction, self.group, {"comment": text or None})
        await interaction.response.send_message("✅ Kommentar aktualisiert.", ephemeral=True)


class EditLevelModal(ui.Modal, title="Level-Anforderung ändern"):
    min_lvl = ui.TextInput(
        label="Mindest-Level (leer = Anforderung entfernen)",
        placeholder="z.B. 50 – leer lassen entfernt das Level",
        max_length=3,
        required=False,
    )
    max_lvl = ui.TextInput(
        label="Max-Level (leer = nur Mindest-Level)",
        max_length=3,
        required=False,
    )

    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__()
        self.group = group
        self.cog   = cog
        # Aktuelle Werte vorbefüllen
        if group.get("level_min") is not None:
            self.min_lvl.default = str(group["level_min"])
        if group.get("level_max") is not None:
            self.max_lvl.default = str(group["level_max"])

    async def on_submit(self, interaction: discord.Interaction):
        min_raw = self.min_lvl.value.strip()

        # Leeres Mindest-Level → Anforderung komplett entfernen
        if not min_raw:
            await self.cog.apply_group_edit(
                interaction, self.group,
                {"level_mode": "none", "level_min": None, "level_max": None},
            )
            await interaction.response.send_message("✅ Level-Anforderung entfernt.", ephemeral=True)
            return

        try:
            level_min = int(min_raw)
        except ValueError:
            await interaction.response.send_message("❌ Ungültiger Level-Wert.", ephemeral=True)
            return

        changes = {"level_min": level_min, "level_mode": "min", "level_max": None}
        max_val = self.max_lvl.value.strip()
        if max_val:
            try:
                changes["level_max"] = int(max_val)
                changes["level_mode"] = "range"
            except ValueError:
                pass

        await self.cog.apply_group_edit(interaction, self.group, changes)
        await interaction.response.send_message("✅ Level-Anforderung aktualisiert.", ephemeral=True)


class EditRequirementsModal(ui.Modal, title="Anforderungen ändern"):
    """Dynamisches Edit-Modal für spielspezifische Mindestwerte (z. B. GS, Kampfkraft).

    Ein optionales Zahlenfeld pro Requirement-Def der Guild. Leer → Wert entfernen,
    gültige Zahl → setzen, ungültige Eingabe → bisherigen Wert beibehalten.
    """

    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__()
        self.group = group
        self.cog   = cog
        self._inputs = []  # Liste von (key, TextInput)
        current = group.get("requirements") or {}
        for d in get_requirement_defs(group.get("guild_id"), group.get("channel_id"))[:5]:
            val = current.get(d["key"])
            ti = ui.TextInput(
                label=d["name"][:45],
                placeholder=d.get("placeholder", "")[:100],
                default=str(val) if val is not None else None,
                max_length=12,
                required=False,
            )
            self.add_item(ti)
            self._inputs.append((d["key"], ti))

    async def on_submit(self, interaction: discord.Interaction):
        reqs = dict(self.group.get("requirements") or {})
        for key, ti in self._inputs:
            raw = ti.value.strip().replace(".", "").replace(",", "")
            if not raw:
                reqs.pop(key, None)
                continue
            try:
                reqs[key] = int(raw)
            except ValueError:
                pass

        await self.cog.apply_group_edit(interaction, self.group, {"requirements": reqs})
        await interaction.response.send_message("✅ Anforderungen aktualisiert.", ephemeral=True)


class EditGoalModal(ui.Modal, title="Ziel ändern"):
    goal = ui.TextInput(label="Neues Ziel", placeholder="z.B. Grind: Orc Village", max_length=100)

    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__()
        self.group = group
        self.cog   = cog

    async def on_submit(self, interaction: discord.Interaction):
        text = self.goal.value.strip()
        await self.cog.apply_group_edit(interaction, self.group, {"goal_custom": text, "goal": text})
        await interaction.response.send_message("✅ Ziel aktualisiert.", ephemeral=True)


class EditRecurrenceView(ui.View):
    def __init__(self, group: Dict, cog: ROGroupFinder):
        super().__init__(timeout=60)
        self.group = group
        self.cog   = cog
        options    = [
            discord.SelectOption(label=label, value=key)
            for key, label in RECURRENCE_OPTIONS.items()
        ]
        sel = ui.Select(placeholder="Wiederholung wählen...", options=options)
        sel.callback = self._callback
        self.add_item(sel)

    async def _callback(self, interaction: discord.Interaction):
        await self.cog.apply_group_edit(
            interaction, self.group, {"recurrence": interaction.data["values"][0]}
        )
        await interaction.response.send_message("✅ Wiederholung aktualisiert.", ephemeral=True)
