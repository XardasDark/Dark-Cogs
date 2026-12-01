"""
embeds.py – Embed-Builder für Herdenprofil

Enthält kurze Rückmeldungen (ok/err/info), das Server-Profil-Embed sowie ein
Charakter-Embed als Fallback, falls die Bildkarte (Pillow) nicht verfügbar ist.
"""

from __future__ import annotations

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


# ── Server-Profil ─────────────────────────────────────────────────────────────
def server_profile(member: discord.Member, data: Dict[str, Any],
                   characters: List[GameCharacter]) -> discord.Embed:
    embed = discord.Embed(
        title=f"Herdenprofil – {member.display_name}",
        color=C.COLOR_BRAND,
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Discord", value=f"{member.mention}\n`{member.id}`", inline=True)
    embed.add_field(name="Geburtstag", value=data.get("birthday") or "—", inline=True)

    games = data.get("games") or []
    embed.add_field(name="Spiele", value=", ".join(games) if games else "—", inline=False)

    if characters:
        lines = []
        for ch in characters:
            bits = [f"**{ch.name or '?'}**"]
            if ch.char_class:
                bits.append(ch.char_class)
            if ch.server:
                bits.append(ch.server)
            meta = " · ".join(bits)
            cp = f" · CP {ch.combat_power:,}".replace(",", ".") if ch.combat_power else ""
            lines.append(f"• {meta}{cp}")
        embed.add_field(name="Charaktere", value="\n".join(lines), inline=False)
    else:
        embed.add_field(name="Charaktere", value="— noch keine verknüpft —", inline=False)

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
