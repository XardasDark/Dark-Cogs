"""
group_embed.py – Discord-Embed und Action-Views für aktive Gruppenpost

Verantwortlich für:
  - build_group_embed()         Haupt-Embed des Gruppen-Posts
  - build_group_action_view()   Buttons unter dem Post (Beitreten / Verlassen / Verwalten)
  - build_manage_view()         Verwaltungsmenü für den Gruppenersteller
  - build_join_class_view()     Klassen/Rollen-Auswahl beim Beitreten
  - build_manage_member_view()  Mitglieder-Entfernen-Menü für Ersteller
  - build_edit_view()           Bearbeitungsmenü für den Gruppenersteller
"""

import discord
from discord import ui
from typing import Optional, Dict, List

from .constants import (
    COLOR_OPEN, COLOR_FULL, COLOR_CLOSED, COLOR_EXPIRED, COLOR_FINISHED,
    GROUP_STATUS, ROLE_TYPES, RECURRENCE_OPTIONS,
    SLOT_TYPE_ROLE, SLOT_TYPE_CLASS, SLOT_TYPE_FREE,
)
from .data_manager import (
    load_classes, get_open_slots, get_filled_slots,
    is_user_in_group, is_user_in_waitlist,
    format_datetime_display, resolve_goal_name, get_requirement_defs,
    class_roles, get_max_players,
)


# ─────────────────────────────────────────────────────────────────────────────
# HAUPT-EMBED
# ─────────────────────────────────────────────────────────────────────────────

def build_group_embed(group: Dict) -> discord.Embed:
    """Baut das vollständige Discord-Embed für einen Gruppen-Post."""

    status    = group.get("status", "open")
    color_map = {
        "open":     COLOR_OPEN,
        "full":     COLOR_FULL,
        "closed":   COLOR_CLOSED,
        "expired":  COLOR_EXPIRED,
        "finished": COLOR_FINISHED,
    }
    color = color_map.get(status, COLOR_OPEN)

    # Ziel-Anzeige (Key → lesbarer Name auflösen)
    goal_text = resolve_goal_name(group)

    embed = discord.Embed(
        title=f"🗡️ Gruppenanfrage: {goal_text}",
        color=color,
    )

    # ── Kopfzeile ─────────────────────────────────────────────────────────────
    if group.get("is_generic"):
        embed.add_field(
            name="🤖 Offene Gruppe",
            value="Kein fester Ersteller",
            inline=True,
        )
    else:
        creator_id   = group.get("creator_id")
        creator_name = group.get("creator_name") or "Unbekannt"
        creator_val  = f"<@{creator_id}>" if creator_id else creator_name
        embed.add_field(name="👑 Ersteller",   value=creator_val,                  inline=True)
    embed.add_field(name="👥 Spieler",      value=str(group.get("player_count", "?")), inline=True)
    embed.add_field(name="📊 Status",       value=_status_label(status),       inline=True)

    # ── Level-Anforderung ─────────────────────────────────────────────────────
    level_str = _level_display(group)
    embed.add_field(name="🔢 Level",        value=level_str,                   inline=True)

    # ── Zusatz-Anforderungen (spielspezifisch, z. B. Gear Score / Kampfkraft) ──
    reqs = group.get("requirements") or {}
    for d in get_requirement_defs(group.get("guild_id"), group.get("channel_id")):
        val = reqs.get(d["key"])
        if val is not None:
            emoji = d.get("emoji", "")
            embed.add_field(
                name=f"{emoji} {d['name']}".strip(),
                value=f"ab {val:,}".replace(",", "."),
                inline=True,
            )

    # ── Datum & Zeit ──────────────────────────────────────────────────────────
    dt_display = format_datetime_display(group.get("datetime"), group.get("guild_id"))
    rec = RECURRENCE_OPTIONS.get(group.get("recurrence", "none"), "Einmalig")
    embed.add_field(name="📅 Datum & Zeit", value=dt_display,                  inline=True)
    embed.add_field(name="🔄 Wiederholung", value=rec,                         inline=True)

    # ── Slots ─────────────────────────────────────────────────────────────────
    slot_lines = _build_slot_lines(group)
    add_chunked_field(
        embed,
        f"🗂️ Slots ({_count_filled(group)}/{group.get('player_count', 0)})",
        slot_lines,
    )

    # ── Warteschlange ─────────────────────────────────────────────────────────
    waitlist = group.get("waitlist", [])
    if waitlist:
        wl_lines = [
            f"`{i + 1}.` {w['class_emoji']} **{w.get('ingame_name') or w['username']}**"
            + (f" ({w['class_display']})" if w.get("class_display") else "")
            for i, w in enumerate(waitlist)
        ]
        add_chunked_field(embed, f"⏳ Warteliste ({len(waitlist)})", wl_lines)

    # ── Kommentar ─────────────────────────────────────────────────────────────
    comment = group.get("comment")
    if comment:
        embed.add_field(name="💬 Kommentar", value=comment, inline=False)

    # ── Forum-Diskussionspost ─────────────────────────────────────────────────
    forum_thread_id = group.get("forum_thread_id")
    if forum_thread_id:
        guild_id = group.get("guild_id")
        embed.add_field(
            name="💬 Diskussion",
            value=f"[Zum Diskussionsbeitrag](https://discord.com/channels/{guild_id}/{forum_thread_id})",
            inline=False,
        )

    # ── Footer ────────────────────────────────────────────────────────────────
    expires = group.get("expires_at", "")[:10]
    embed.set_footer(text=f"ID: {group.get('group_id', '?')[:8]}  |  Läuft bei Inaktivität ab: {expires}")

    return embed


# ─────────────────────────────────────────────────────────────────────────────
# ACTION-VIEW  (Buttons unter dem Post)
# ─────────────────────────────────────────────────────────────────────────────

def build_group_action_view(group: Dict) -> ui.View:
    """
    Erstellt die Button-Leiste unter dem Gruppen-Post.
    Die Callbacks werden im cog.py als persistent View registriert.
    Hier wird nur die View mit korrekten Labels und Disabled-States erstellt.
    """
    view    = ui.View(timeout=None)
    status  = group.get("status", "open")
    msg_id  = str(group.get("message_id", ""))

    # Abgeschlossene Gruppen: nur ein "Wieder öffnen"-Button (Leiter/Admin,
    # Prüfung im Callback). Solange der Post existiert, ist Reopen möglich.
    if status == "finished":
        view.add_item(ui.Button(
            label="🔓 Wieder öffnen",
            style=discord.ButtonStyle.success,
            custom_id=f"group_reopen:{msg_id}",
        ))
        return view

    inactive = status in ("closed", "expired", "finished")

    # Beitreten (auch bei vollen Gruppen möglich → landet auf Warteliste)
    join_btn = ui.Button(
        label="🟢 Beitreten" if status != "full" else "⏳ Warteliste",
        style=discord.ButtonStyle.success,
        custom_id=f"group_join:{msg_id}",
        disabled=inactive,
    )
    view.add_item(join_btn)

    # Verlassen
    leave_btn = ui.Button(
        label="🔴 Verlassen",
        style=discord.ButtonStyle.danger,
        custom_id=f"group_leave:{msg_id}",
        disabled=inactive,
    )
    view.add_item(leave_btn)

    # Gruppe abschließen (sichtbar solange aktiv – auch wenn nicht voll;
    # Prüfung ob Ersteller im Callback)
    if not inactive:
        finish_btn = ui.Button(
            label="✅ Gruppe abschließen",
            style=discord.ButtonStyle.primary,
            custom_id=f"group_finish:{msg_id}",
        )
        view.add_item(finish_btn)

    # Verwalten (nur Ersteller – Prüfung im Callback)
    manage_btn = ui.Button(
        label="⚙️ Verwalten",
        style=discord.ButtonStyle.secondary,
        custom_id=f"group_manage:{msg_id}",
        disabled=inactive,
    )
    view.add_item(manage_btn)

    return view


# ─────────────────────────────────────────────────────────────────────────────
# JOIN-FLOW: Klassen-/Rollen-Auswahl beim Beitreten
# ─────────────────────────────────────────────────────────────────────────────

def build_join_slot_view(group: Dict, user_id: int,
                         selected_slot_index: Optional[int] = None) -> Optional[ui.View]:
    """
    Gibt eine Ephemeral-View zurück, mit der der Spieler einen offenen Slot
    und die passende Klasse/Rolle auswählen kann.

    Das Klassen-/Rollen-Dropdown wird IMMER auf den konkret gewählten Slot
    gefiltert (``selected_slot_index``) – bei nur einem offenen Slot automatisch
    auf diesen. So sieht man für einen DD-Slot nur DD-Optionen, für einen
    Kleriker-Slot nur den Kleriker usw. Solange bei mehreren offenen Slots noch
    keiner gewählt ist, bleibt das Klassen-Dropdown deaktiviert.
    """
    open_slots = get_open_slots(group)
    if not open_slots:
        return None

    view   = ui.View(timeout=120)
    msg_id = str(group.get("message_id", ""))
    multiple = len(open_slots) > 1

    # Effektiv gewählter Slot: explizit gewählt, sonst der einzige offene.
    effective_index = selected_slot_index
    if effective_index is None and not multiple:
        effective_index = open_slots[0]["slot_index"]
    effective_slot = next((s for s in open_slots if s["slot_index"] == effective_index), None)

    # Slot-Auswahl (nur wenn mehrere offen) – der aktuelle Slot wird vorausgewählt.
    if multiple:
        slot_options = [
            discord.SelectOption(
                label=f"Slot {s['slot_index'] + 1}: {s['emoji']} {s['display_name']}"[:100],
                value=str(s["slot_index"]),
                default=(s["slot_index"] == effective_index),
            )
            for s in open_slots[:25]
        ]
        slot_sel = ui.Select(
            placeholder="Slot wählen...",
            options=slot_options,
            custom_id=f"join_slot_select:{msg_id}:{user_id}",
            row=0,
        )
        view.add_item(slot_sel)

    # Klasse/Rolle Auswahl – strikt auf den gewählten Slot beschränkt.
    if effective_slot is not None:
        class_options = _build_join_class_options_for_slot(effective_slot, group.get("guild_id"), group.get("channel_id"))
        class_sel = ui.Select(
            placeholder=f"Klasse / Rolle für {effective_slot.get('display_name', 'Slot')}..."[:150],
            options=class_options,
            custom_id=f"join_class_select:{msg_id}:{user_id}",
            row=1,
        )
    else:
        # Noch kein Slot gewählt → deaktivierter Platzhalter.
        class_sel = ui.Select(
            placeholder="Bitte zuerst oben einen Slot wählen...",
            options=[discord.SelectOption(label="—", value="none")],
            disabled=True,
            custom_id=f"join_class_select:{msg_id}:{user_id}",
            row=1,
        )
    view.add_item(class_sel)

    confirm_btn = ui.Button(
        label="✅ Beitreten bestätigen",
        style=discord.ButtonStyle.success,
        custom_id=f"join_confirm:{msg_id}:{user_id}",
        row=4,
    )
    view.add_item(confirm_btn)

    cancel_btn = ui.Button(
        label="✕ Abbrechen",
        style=discord.ButtonStyle.secondary,
        custom_id=f"join_cancel:{msg_id}:{user_id}",
        row=4,
    )
    view.add_item(cancel_btn)

    return view


def _build_join_class_options_for_slot(slot: Dict, guild_id: Optional[int] = None,
                                       channel_id: Optional[int] = None) -> List[discord.SelectOption]:
    """
    Erstellt die Klassen-/Rollen-Optionen für GENAU EINEN Slot:
      - SLOT_TYPE_CLASS → nur diese eine Klasse (de facto vorausgefüllt)
      - SLOT_TYPE_ROLE  → die generische Rolle + alle Klassen mit passender
                          ``default_role`` (z. B. DD-Slot → DD + alle DD-Klassen)
      - SLOT_TYPE_FREE  → alle Rollen + alle Klassen
    """
    options: List[discord.SelectOption] = []
    seen: set = set()

    def add_role(key: str) -> None:
        role = ROLE_TYPES.get(key)
        if not role:
            return
        val = f"role:{key}"
        if val not in seen:
            options.append(discord.SelectOption(label=f"{role['emoji']} {role['name']}", value=val))
            seen.add(val)

    def add_class(cls: Dict) -> None:
        val = f"class:{cls['key']}"
        if val not in seen:
            options.append(discord.SelectOption(
                label=f"{cls.get('emoji', '⚔️')} {cls['name']}",
                value=val,
                description=(cls.get("description") or None) and cls["description"][:100],
            ))
            seen.add(val)

    classes = load_classes(guild_id, channel_id)
    stype   = slot.get("slot_type")

    if stype == SLOT_TYPE_CLASS and slot.get("class_key"):
        cls = next((c for c in classes if c["key"] == slot["class_key"]), None)
        if cls:
            add_class(cls)

    elif stype == SLOT_TYPE_ROLE and slot.get("role_key"):
        rkey = slot["role_key"]
        # Rollen-Slots verlangen eine KONKRETE Klasse – keine generische Rolle.
        # "beliebig" = jede Klasse, sonst jede Klasse, die DIESE Rolle füllen kann
        # (class_roles() berücksichtigt flexible Klassen wie den Druiden).
        for cls in classes:
            if rkey == "beliebig" or rkey in class_roles(cls):
                add_class(cls)
        # Nur falls die Rolle gar keine passende Klasse hat (z. B. Mobber ohne
        # eigene Klassen), bleibt die generische Rolle als einzige Option, damit
        # der Slot überhaupt befüllbar ist.
        if not options:
            add_role(rkey)

    else:  # SLOT_TYPE_FREE oder unbekannt → alles erlauben
        for key in ROLE_TYPES:
            add_role(key)
        for cls in classes:
            add_class(cls)

    # Fallback, falls z. B. die hinterlegte Klasse nicht mehr existiert.
    return options[:25] if options else [
        discord.SelectOption(label="Beliebig", value="role:beliebig", emoji="❓")
    ]


def _build_join_class_options_for_slots(open_slots: List[Dict], guild_id: Optional[int] = None) -> List[discord.SelectOption]:
    """
    Erstellt die Klassen/Rollen-Optionen basierend auf den offenen Slots.
    - Nur Klassen die konkret gesucht werden (SLOT_TYPE_CLASS)
    - Nur Rollen die gesucht werden (SLOT_TYPE_ROLE)
    - Bei Freitext-Slots: alle Optionen erlaubt
    """
    has_free = any(s.get("slot_type") == SLOT_TYPE_FREE for s in open_slots)
    class_keys = {s.get("class_key") for s in open_slots if s.get("slot_type") == SLOT_TYPE_CLASS and s.get("class_key")}
    role_keys  = {s.get("role_key")  for s in open_slots if s.get("slot_type") == SLOT_TYPE_ROLE  and s.get("role_key")}

    options = []
    seen    = set()

    # Generische Rollen zuerst – so bleiben die Auffang-Optionen (inkl. „Beliebig")
    # auch bei Freitext-Slots garantiert im 25er-Limit von Discord erhalten.
    for key, role in ROLE_TYPES.items():
        if has_free or key in role_keys:
            val = f"role:{key}"
            if val not in seen:
                options.append(discord.SelectOption(
                    label=f"{role['emoji']} {role['name']}",
                    value=val,
                ))
                seen.add(val)

    # Spezifische Klassen (1. & 2. Jobs; 2. Jobs per Beschreibung markiert)
    for cls in load_classes(guild_id):
        if has_free or cls["key"] in class_keys:
            val = f"class:{cls['key']}"
            if val not in seen:
                options.append(discord.SelectOption(
                    label=f"{cls.get('emoji','⚔️')} {cls['name']}",
                    value=val,
                    description=(cls.get("description") or None) and cls["description"][:100],
                ))
                seen.add(val)

    return options[:25] if options else [
        discord.SelectOption(label="Beliebig", value="role:beliebig", emoji="❓")
    ]


# ─────────────────────────────────────────────────────────────────────────────
# VERWALTUNGS-VIEW  (für den Gruppenersteller)
# ─────────────────────────────────────────────────────────────────────────────

def build_manage_view(group: Dict, is_admin: bool = False) -> ui.View:
    """
    Verwaltungsmenü – für Gruppenführer und Admins.

    ``is_admin`` schaltet Admin-exklusive Aktionen frei (z.B. das Umwandeln in
    eine offene Gruppe). Bei bereits generischen Gruppen entfällt die
    Führungsübergabe.
    """
    view      = ui.View(timeout=120)
    msg_id    = str(group.get("message_id", ""))
    generic   = bool(group.get("is_generic"))

    buttons = [
        ("👥 Mitglieder verwalten", f"manage_members:{msg_id}",  discord.ButtonStyle.primary),
        ("🗂️ Plätze verwalten",     f"manage_slots:{msg_id}",    discord.ButtonStyle.primary),
        ("✏️ Gruppe bearbeiten",    f"manage_edit:{msg_id}",     discord.ButtonStyle.primary),
    ]
    if not generic:
        # Führung übergeben ergibt nur bei Gruppen mit Ersteller Sinn.
        buttons.append(
            ("👑 Führung übergeben", f"manage_transfer:{msg_id}", discord.ButtonStyle.secondary)
        )
    if is_admin and not generic:
        # Nur Admins dürfen eine Gruppe in eine offene Gruppe umwandeln.
        buttons.append(
            ("🤖 In offene Gruppe umwandeln", f"manage_make_generic:{msg_id}", discord.ButtonStyle.secondary)
        )
    buttons.append(
        ("🗑️ Gruppe löschen", f"manage_delete:{msg_id}", discord.ButtonStyle.danger)
    )

    for label, custom_id, style in buttons:
        view.add_item(ui.Button(label=label, style=style, custom_id=custom_id))

    return view


def build_transfer_view(group: Dict) -> ui.View:
    """
    Zeigt die aktuellen Mitglieder (außer dem derzeitigen Führer) zur Auswahl
    des neuen Gruppenführers. Leer-View wenn keine übergabefähigen Mitglieder.
    """
    view      = ui.View(timeout=120)
    msg_id    = str(group.get("message_id", ""))
    leader_id = group.get("creator_id")

    candidates = [
        s for s in get_filled_slots(group)
        if s.get("filled_by_id") and s.get("filled_by_id") != leader_id
    ]

    if candidates:
        options = [
            discord.SelectOption(
                label=f"{s.get('filled_by_ingame') or s.get('filled_by_name', '?')} "
                      f"(Slot {s['slot_index'] + 1}: {s['display_name']})"[:100],
                value=str(s["slot_index"]),
            )
            for s in candidates[:25]
        ]
        sel = ui.Select(
            placeholder="Neuen Gruppenführer wählen...",
            options=options,
            custom_id=f"manage_transfer_select:{msg_id}",
            row=0,
        )
        view.add_item(sel)

    back_btn = ui.Button(
        label="← Zurück",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_back:{msg_id}",
        row=4,
    )
    view.add_item(back_btn)
    return view


def build_manage_members_view(group: Dict) -> ui.View:
    """
    Mitglieder verwalten: beigetretene Spieler entfernen und Spieler manuell
    eintragen (z. B. externe Teilnehmer ohne Discord, um deren Platz zu blocken).
    """
    view     = ui.View(timeout=120)
    msg_id   = str(group.get("message_id", ""))
    filled   = get_filled_slots(group)
    open_cnt = len(get_open_slots(group))

    if filled:
        remove_options = [
            discord.SelectOption(
                label=f"Slot {s['slot_index'] + 1}: {s.get('filled_by_ingame') or s.get('filled_by_name', '?')} ({s['display_name']})",
                value=str(s["slot_index"]),
            )
            for s in filled[:25]
        ]
        view.add_item(ui.Select(
            placeholder="Spieler entfernen...",
            options=remove_options,
            custom_id=f"manage_remove_member:{msg_id}",
            row=0,
        ))

    # Manuell eintragen nur anbieten, wenn es überhaupt einen freien Platz gibt.
    if open_cnt > 0:
        view.add_item(ui.Button(
            label="➕ Spieler manuell eintragen",
            style=discord.ButtonStyle.success,
            custom_id=f"manage_member_add:{msg_id}",
            row=1,
        ))

    view.add_item(ui.Button(
        label="← Zurück",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_back:{msg_id}",
        row=4,
    ))
    return view


def build_member_add_slot_view(group: Dict) -> ui.View:
    """Auswahl des offenen Slots, den ein manuell eingetragener Spieler belegt."""
    view      = ui.View(timeout=120)
    msg_id    = str(group.get("message_id", ""))
    open_slots = get_open_slots(group)

    if open_slots:
        options = [
            discord.SelectOption(
                label=f"Slot {s['slot_index'] + 1}: {s['emoji']} {s['display_name']}"[:100],
                value=str(s["slot_index"]),
            )
            for s in open_slots[:25]
        ]
        view.add_item(ui.Select(
            placeholder="Welchen Platz soll der Spieler belegen?",
            options=options,
            custom_id=f"manage_member_add_slot:{msg_id}",
            row=0,
        ))

    view.add_item(ui.Button(
        label="← Zurück",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_members:{msg_id}",
        row=4,
    ))
    return view


def build_member_add_class_view(group: Dict, slot_index: int) -> ui.View:
    """
    Klassen-/Rollen-Auswahl für einen manuell eingetragenen Spieler.

    Nutzt dieselbe Logik wie der Beitritts-Flow: Bei einem Rollen-Slot (z. B. DD)
    stehen alle Klassen zur Wahl, die diese Rolle füllen können (z. B. Beschwörer).
    """
    view   = ui.View(timeout=120)
    msg_id = str(group.get("message_id", ""))
    slot   = next((s for s in group.get("slots", []) if s["slot_index"] == slot_index), None)
    options = (
        _build_join_class_options_for_slot(slot, group.get("guild_id"), group.get("channel_id"))
        if slot else []
    )
    view.add_item(ui.Select(
        placeholder="Welche Klasse/Rolle spielt der Spieler?",
        options=options[:25] or [discord.SelectOption(label="Beliebig", value="role:beliebig")],
        custom_id=f"manage_member_add_class:{msg_id}:{slot_index}",
        row=0,
    ))
    view.add_item(ui.Button(
        label="← Zurück",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_member_add:{msg_id}",
        row=4,
    ))
    return view


def build_member_add_target_view(group: Dict) -> ui.View:
    """
    Ziel-Auswahl für den manuellen Eintrag: ein echtes Discord-Mitglied verknüpfen
    (zählt wie eine Anmeldung) oder einen externen Spieler nur per Name eintragen.
    """
    view   = ui.View(timeout=120)
    msg_id = str(group.get("message_id", ""))

    view.add_item(ui.UserSelect(
        placeholder="Discord-Mitglied verknüpfen…",
        min_values=1,
        max_values=1,
        custom_id=f"manage_member_add_user:{msg_id}",
        row=0,
    ))
    view.add_item(ui.Button(
        label="🙋 Externer Spieler (ohne Discord)",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_member_add_external:{msg_id}",
        row=1,
    ))
    view.add_item(ui.Button(
        label="← Zurück",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_member_add:{msg_id}",
        row=4,
    ))
    return view


def build_history_view(entries: List[Dict]) -> ui.View:
    """
    Auswahlmenü des Gruppen-Verlaufs: jede früher erstellte Gruppe als Vorlage.
    Der ausgewählte ``template_id`` wird als Select-Value übergeben.
    """
    from datetime import datetime  # lokal: nur hier benötigt

    view = ui.View(timeout=180)
    options: List[discord.SelectOption] = []
    for e in entries[:25]:
        label = (e.get("label") or e.get("goal") or "Gruppe")[:100]
        count = e.get("player_count") or len(e.get("slots", []))
        rec   = RECURRENCE_OPTIONS.get(e.get("recurrence", "none"), "")
        when  = ""
        try:
            when = datetime.fromisoformat(e["recorded_at"]).strftime("%d.%m.%Y")
        except (KeyError, ValueError, TypeError):
            pass
        desc_parts = [f"{count} Plätze"]
        if rec and e.get("recurrence") != "none":
            desc_parts.append(rec)
        if when:
            desc_parts.append(f"zuletzt {when}")
        options.append(discord.SelectOption(
            label=label,
            value=e.get("template_id", ""),
            description=" · ".join(desc_parts)[:100],
        ))

    view.add_item(ui.Select(
        placeholder="Vorlage zum erneut Erstellen wählen…",
        options=options or [discord.SelectOption(label="—", value="none")],
        custom_id="history_copy:select",
        row=0,
    ))
    return view


def build_manage_slots_view(group: Dict) -> ui.View:
    """
    Plätze nachträglich hinzufügen oder entfernen – für Gruppenführer/Admins.

    - Hinzufügen: ein neuer (leerer) Rollen- oder Klassen-Slot, bis zur maximalen
      Spielerzahl des Spiels.
    - Entfernen: ein beliebiger Slot, AUCH wenn er bereits belegt ist (der Spieler
      wird dann aus der Gruppe genommen). Der letzte verbleibende Slot kann nicht
      entfernt werden.
    """
    view   = ui.View(timeout=120)
    msg_id = str(group.get("message_id", ""))
    slots  = group.get("slots", [])
    cap    = get_max_players(group.get("guild_id"), group.get("channel_id"))
    at_cap = len(slots) >= cap

    # ── Row 0: Platz hinzufügen (Rollen + Klassen) ────────────────────────────
    add_options: List[discord.SelectOption] = []
    for key, role in ROLE_TYPES.items():
        add_options.append(discord.SelectOption(
            label=f"{role['emoji']} {role['name']}",
            value=f"role:{key}",
        ))
    for cls in load_classes(group.get("guild_id"), group.get("channel_id")):
        add_options.append(discord.SelectOption(
            label=f"{cls.get('emoji', '⚔️')} {cls['name']}"[:100],
            value=f"class:{cls['key']}",
            description=(cls.get("description") or None) and cls["description"][:100],
        ))
    view.add_item(ui.Select(
        placeholder=("🚫 Maximale Spielerzahl erreicht" if at_cap else "➕ Platz hinzufügen…"),
        options=add_options[:25] or [discord.SelectOption(label="—", value="none")],
        custom_id=f"manage_slot_add:{msg_id}",
        row=0,
        disabled=at_cap,
    ))

    # ── Row 1: Platz entfernen (letzten Slot nicht entfernbar) ────────────────
    if len(slots) > 1:
        rm_options = []
        for s in slots[:25]:
            occ = s.get("filled_by_ingame") or s.get("filled_by_name")
            tag = f" – {occ}" if occ else " – frei"
            rm_options.append(discord.SelectOption(
                label=f"Slot {s['slot_index'] + 1}: {s['emoji']} {s['display_name']}{tag}"[:100],
                value=str(s["slot_index"]),
            ))
        view.add_item(ui.Select(
            placeholder="➖ Platz entfernen…",
            options=rm_options,
            custom_id=f"manage_slot_remove:{msg_id}",
            row=1,
        ))

    view.add_item(ui.Button(
        label="← Zurück",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_back:{msg_id}",
        row=4,
    ))
    return view


def build_edit_view(group: Dict) -> ui.View:
    """Bearbeitungsoptionen für den Gruppenersteller."""
    view   = ui.View(timeout=120)
    msg_id = str(group.get("message_id", ""))

    edit_options = [
        discord.SelectOption(label="📅 Datum & Zeit ändern",    value="datetime"),
        discord.SelectOption(label="🔄 Wiederholung ändern",    value="recurrence"),
        discord.SelectOption(label="💬 Kommentar ändern",        value="comment"),
        discord.SelectOption(label="📊 Level-Anforderung ändern", value="level"),
        discord.SelectOption(label="🎯 Ziel ändern",             value="goal"),
    ]
    # Zusatz-Anforderungen nur anbieten, wenn das Spiel welche definiert
    if get_requirement_defs(group.get("guild_id"), group.get("channel_id")):
        edit_options.append(
            discord.SelectOption(label="⚙️ Anforderungen (z. B. Gear Score)", value="requirements")
        )
    edit_sel = ui.Select(
        placeholder="Was möchtest du bearbeiten?",
        options=edit_options,
        custom_id=f"edit_select:{msg_id}",
        row=0,
    )
    view.add_item(edit_sel)

    back_btn = ui.Button(
        label="← Zurück",
        style=discord.ButtonStyle.secondary,
        custom_id=f"manage_back:{msg_id}",
        row=4,
    )
    view.add_item(back_btn)
    return view


# ─────────────────────────────────────────────────────────────────────────────
# INTERNE HILFSFUNKTIONEN
# ─────────────────────────────────────────────────────────────────────────────

def add_chunked_field(embed: discord.Embed, base_name: str, lines: List[str], inline: bool = False) -> None:
    """
    Fügt eine Liste von Zeilen als ein oder mehrere Embed-Felder hinzu, sodass kein
    Feldwert das Discord-Limit von 1024 Zeichen überschreitet. Nötig für große
    Gruppen (z. B. 20er-Korps), bei denen die Slot-/Wartelisten-Zeilen sonst das
    Limit sprengen und Discord das Embed komplett ablehnt.

    Das erste Feld trägt `base_name`, Folge-Felder einen unsichtbaren Namen
    (Zero-Width-Space), damit sie optisch als Fortsetzung erscheinen.
    """
    if not lines:
        embed.add_field(name=base_name, value="–", inline=inline)
        return

    chunks: List[str] = []
    cur: List[str] = []
    cur_len = 0
    for line in lines:
        add_len = len(line) + (1 if cur else 0)  # +1 für das \n
        if cur and cur_len + add_len > 1024:
            chunks.append("\n".join(cur))
            cur, cur_len = [line], len(line)
        else:
            cur.append(line)
            cur_len += add_len
    if cur:
        chunks.append("\n".join(cur))

    for idx, chunk in enumerate(chunks):
        embed.add_field(name=base_name if idx == 0 else "​", value=chunk, inline=inline)


def _build_slot_lines(group: Dict) -> List[str]:
    """Erstellt die Slot-Zeilen für das Embed."""
    lines = []
    for slot in group.get("slots", []):
        emoji    = slot.get("emoji", "❓")
        name     = slot.get("display_name", "Slot")
        if slot.get("filled_by_id"):
            uid       = slot["filled_by_id"]
            ingame    = slot.get("filled_by_ingame", "")
            cls_e     = slot.get("filled_emoji", "")
            cls       = slot.get("filled_class", "")
            if slot.get("filled_external"):
                # Manuell eingetragener Spieler ohne Discord-Account: nur Name,
                # keine (falsche) Mention des Platzhalter-Owners.
                who = f"**{ingame}**" if ingame else "**(extern)**"
            else:
                # DC-Mention + Ingame-Name
                name_part = f" ({ingame})" if ingame else ""
                who = f"<@{uid}>{name_part}"
            lines.append(f"{emoji} **{name}**: {cls_e} {who}" + (f" *[{cls}]*" if cls and cls != ingame else ""))
        else:
            lines.append(f"{emoji} **{name}**: *Offen*")
    return lines


def _count_filled(group: Dict) -> int:
    return sum(1 for s in group.get("slots", []) if s.get("filled_by_id"))


def _status_label(status: str) -> str:
    icons = {"open": "🟢 Offen", "full": "🟡 Voll", "closed": "🔴 Geschlossen", "expired": "⚫ Abgelaufen", "finished": "✅ Abgeschlossen"}
    return icons.get(status, status)


def _level_display(group: Dict) -> str:
    mode = group.get("level_mode", "none")
    if mode == "min":
        return f"Ab Level {group.get('level_min', '?')}"
    if mode == "range":
        return f"Level {group.get('level_min', '?')}–{group.get('level_max', '?')}"
    return "Kein Level erforderlich"
