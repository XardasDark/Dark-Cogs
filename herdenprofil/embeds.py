"""
embeds.py – Embed-Builder für Herdenprofil

Enthält kurze Rückmeldungen (ok/err/info), das Server-Profil-Embed sowie ein
Charakter-Embed als Fallback, falls die Bildkarte (Pillow) nicht verfügbar ist.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

import discord

from . import constants as C
from .providers.base import GameCharacter


def ok(message: str) -> discord.Embed:
    return discord.Embed(description=f"✅ {message}", color=C.COLOR_BRAND)


def err(message: str) -> discord.Embed:
    return discord.Embed(description=f"❌ {message}", color=C.COLOR_DANGER)


def info(title: str, description: str = "") -> discord.Embed:
    return discord.Embed(title=title, description=description or None, color=C.COLOR_INFO)


def leaderboard(game_name: str, rows, sort_label: str, self_id: int) -> discord.Embed:
    """Embed-Fallback des Leaderboards (falls Pillow fehlt).
    rows = Liste[(GameCharacter, member_name, user_id)], bereits sortiert."""
    embed = discord.Embed(title=f"🏆 Leaderboard – {game_name}", color=C.COLOR_BRAND)
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    by_cp = sort_label.lower().startswith("combat")
    lines = []
    for rank, (char, member_name, user_id) in enumerate(rows[:15], start=1):
        tag = medals.get(rank, f"`#{rank}`")
        val = char.combat_power if by_cp else char.item_level
        val_str = f"{val:,}".replace(",", ".")
        mark = " ⬅️" if user_id == self_id else ""
        lines.append(f"{tag} **{char.name}** · {char.char_class or '?'} · {member_name} — "
                     f"{val_str}{mark}")
    embed.description = "\n".join(lines) or "—"
    embed.set_footer(text=f"nach {sort_label} · Herdenprofil")
    return embed


# ── Server-Profil ─────────────────────────────────────────────────────────────
def server_profile(member: discord.Member, data: Dict[str, Any],
                   characters: List) -> discord.Embed:
    """`characters` = Liste[(GameCharacter, verified: bool, is_main: bool)].
    Der Main-Charakter eines Spiels wird mit ⭐ markiert."""
    nickname = data.get("nickname")
    title_name = f"{nickname} ({member.display_name})" if nickname else member.display_name
    embed = discord.Embed(
        title=f"Herdenprofil – {title_name}",
        color=C.COLOR_BRAND,
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Discord", value=f"{member.mention}\n`{member.id}`", inline=True)
    if data.get("pronouns"):
        embed.add_field(name="Pronomen", value=data["pronouns"], inline=True)
    embed.add_field(name="Geburtstag", value=data.get("birthday") or "—", inline=True)

    joined = data.get("joined_at")
    if joined:
        try:
            dt = datetime.fromisoformat(joined)
            embed.add_field(name="Mitglied seit", value=f"<t:{int(dt.timestamp())}:D>", inline=True)
        except ValueError:
            pass
    if data.get("availability"):
        embed.add_field(name="Verfügbarkeit", value=data["availability"], inline=True)

    games = data.get("games") or []
    embed.add_field(name="Spiele", value=", ".join(games) if games else "—", inline=False)

    if data.get("bio"):
        embed.add_field(name="Über mich", value=data["bio"], inline=False)
    if data.get("socials"):
        embed.add_field(name="Links", value=data["socials"], inline=False)

    if characters:
        lines = []
        for ch, verified, is_main in characters:
            star = "⭐ " if is_main else ""
            bits = [f"**{ch.name or '?'}**"]
            if ch.char_class:
                bits.append(ch.char_class)
            if ch.server:
                bits.append(ch.server)
            meta = " · ".join(bits)
            cp = f" · CP {ch.combat_power:,}".replace(",", ".") if ch.combat_power else ""
            mark = " ✅" if verified else ""
            lines.append(f"• {star}{meta}{cp}{mark}")
        embed.add_field(name="Charaktere", value="\n".join(lines), inline=False)
    else:
        embed.add_field(name="Charaktere", value="— noch keine verknüpft —", inline=False)

    embed.set_footer(text="⭐ = Main (pro Spiel) · ✅ = Besitz verifiziert")
    return embed


# ── Charakter-Fallback (ohne Pillow) ──────────────────────────────────────────
def character_fallback(char: GameCharacter) -> discord.Embed:
    grade_hex = C.grade_color(
        char.titles[0].grade if char.titles else ""
    ).lstrip("#")
    embed = discord.Embed(
        title=char.name or "Unbekannt",
        description=f"« {char.title} »" if char.title else None,
        color=int(grade_hex, 16) if grade_hex else C.COLOR_BRAND,
    )
    if char.portrait_url:
        embed.set_thumbnail(url=char.portrait_url)

    meta = " · ".join(x for x in [
        f"Lv {char.level}" if char.level else "",
        char.char_class,
        char.faction,
        char.server,
    ] if x)
    embed.add_field(name="Charakter", value=meta or "—", inline=False)

    if char.combat_power:
        embed.add_field(
            name="Combat Power",
            value=f"{char.combat_power:,}".replace(",", "."),
            inline=True,
        )
    if char.item_level:
        embed.add_field(
            name="Gear Score",
            value=f"{char.item_level:,}".replace(",", "."),
            inline=True,
        )
    if char.guild:
        embed.add_field(name="Legion", value=char.guild, inline=True)

    stat_titles = [t for t in char.titles if not t.displayed]
    if stat_titles:
        embed.add_field(
            name="Ausgerüstete Stat-Titel",
            value="\n".join(f"**{t.name}**" + (f" – {', '.join(t.stats)}" if t.stats else "")
                            for t in stat_titles[:3]),
            inline=False,
        )

    if char.equipment:
        lines = []
        for it in char.equipment[:12]:
            enh = f" +{it.enchant}" if it.enchant else ""
            lines.append(f"`{it.slot:<10}` {it.name}{enh}")
        embed.add_field(name="Ausrüstung", value="\n".join(lines), inline=False)

    companions = []
    if char.pet:
        companions.append(f"🐾 {char.pet.name}")
    if char.wings:
        companions.append(f"🪽 {char.wings.name}")
    if companions:
        embed.add_field(name="Pet & Flügel", value=" · ".join(companions), inline=False)

    embed.set_footer(text="Herdenprofil · Daten aus der öffentlichen Spiel-API")
    return embed
