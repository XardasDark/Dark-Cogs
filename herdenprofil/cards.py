"""
cards.py – Pillow-Rendering der Charakterkarte (Kupo-/Shugo-Style)

Erzeugt aus einem GameCharacter ein PNG, das dem freigegebenen Mockup folgt:
Header (Portrait, Name, Titel, Meta, Combat Power), Titel-Zeile, Ausrüstung in
drei Spalten (Waffen/Rüstung/Schmuck) mit Rarität-Farbkodierung, Arcana-Zeile,
Pet & Flügel, Footer mit Rarität-Legende.

Design-Entscheidungen:
  • Pillow wird LAZY importiert, damit `/profil` auch ohne installiertes Pillow
    funktioniert (die Serverprofil-Features brauchen kein Rendering).
  • Fonts werden in `assets/fonts/` gesucht (vom Nutzer lieferbar), sonst aus
    gängigen System-Pfaden (DejaVu), sonst Pillows Default-Font.
  • Das eigentliche Zeichnen ist synchron und läuft in einem Executor; nur der
    Portrait-Download ist async (über den geteilten HttpClient).

Erst nach `pip install Pillow` (Red installiert es via info.json requirements)
ist die Karte verfügbar; sonst liefert `render_card` None und der Aufrufer
nutzt das Embed-Fallback.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from . import constants as C
from .providers.base import EquipItem, GameCharacter

log = logging.getLogger("red.dark-cogs.herdenprofil.cards")

_ASSETS_FONTS = os.path.join(os.path.dirname(__file__), "assets", "fonts")

# Font-Kandidaten (regular, bold). assets/fonts/ hat Vorrang.
_FONT_REGULAR_CANDIDATES = [
    os.path.join(_ASSETS_FONTS, "Regular.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial.ttf",
    "C:\\Windows\\Fonts\\segoeui.ttf",
]
_FONT_BOLD_CANDIDATES = [
    os.path.join(_ASSETS_FONTS, "Bold.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "C:\\Windows\\Fonts\\segoeuib.ttf",
]

# ── Palette (identisch zum Mockup) ───────────────────────────────────────────
_BG_TOP = (17, 21, 31)
_BG_BOTTOM = (12, 15, 23)
_PANEL = (22, 27, 40)
_LINE = (38, 45, 62)
_INK = (215, 220, 237)
_INK_DIM = (139, 147, 167)
_INK_FAINT = (102, 110, 130)
_FACTION = (154, 124, 224)
_CP = (236, 194, 76)
_WHITE = (244, 245, 251)

# ── Layout ───────────────────────────────────────────────────────────────────
_W = 900
_PAD = 28
_PORTRAIT_W, _PORTRAIT_H = 118, 142

# Slot-Gruppierung für die drei Spalten (nach slotPosName der Aion-API).
_GROUP_WEAPON = {"mainhand", "subhand"}
_GROUP_ARMOR = {"helmet", "torso", "pants", "shoulder", "gloves", "boots", "cape", "belt"}
# alles andere (necklace, earring, ring, bracelet, rune, amulet) → Schmuck


# ─────────────────────────────────────────────────────────────────────────────
# Öffentliche API
# ─────────────────────────────────────────────────────────────────────────────
def pillow_available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except Exception:
        return False


async def render_card(char: GameCharacter, http) -> Optional[io.BytesIO]:
    """Rendert die Karte als PNG-BytesIO, oder None wenn Pillow fehlt/Fehler."""
    if not pillow_available():
        return None

    portrait_bytes: Optional[bytes] = None
    if char.portrait_url:
        try:
            portrait_bytes = await _download(http, char.portrait_url)
        except Exception as exc:  # noqa: BLE001
            log.debug("Portrait-Download fehlgeschlagen: %s", exc)

    loop = asyncio.get_event_loop()
    try:
        return await loop.run_in_executor(None, _draw, char, portrait_bytes)
    except Exception:  # noqa: BLE001
        log.exception("Karten-Rendering fehlgeschlagen")
        return None


async def _download(http, url: str) -> Optional[bytes]:
    session = await http._ensure_session()  # bewusst den geteilten Client nutzen
    async with session.get(url) as resp:
        if resp.status == 200:
            return await resp.read()
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Font-Handling
# ─────────────────────────────────────────────────────────────────────────────
_font_cache: Dict[Tuple[bool, int], Any] = {}
_regular_path: Optional[str] = None
_bold_path: Optional[str] = None
_paths_resolved = False


def _resolve_font_paths() -> None:
    global _regular_path, _bold_path, _paths_resolved
    if _paths_resolved:
        return
    for p in _FONT_REGULAR_CANDIDATES:
        if os.path.isfile(p):
            _regular_path = p
            break
    for p in _FONT_BOLD_CANDIDATES:
        if os.path.isfile(p):
            _bold_path = p
            break
    _paths_resolved = True


def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    key = (bold, size)
    if key in _font_cache:
        return _font_cache[key]
    _resolve_font_paths()
    path = _bold_path if bold else _regular_path
    try:
        font = ImageFont.truetype(path, size) if path else ImageFont.load_default()
    except Exception:
        font = ImageFont.load_default()
    _font_cache[key] = font
    return font


# ─────────────────────────────────────────────────────────────────────────────
# Zeichnen
# ─────────────────────────────────────────────────────────────────────────────
def _grade_rgb(grade: str) -> Tuple[int, int, int]:
    return _hex_rgb(C.grade_color(grade))


def _hex_rgb(h: str) -> Tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _de_num(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _group_equipment(char: GameCharacter) -> Tuple[List[EquipItem], List[EquipItem], List[EquipItem]]:
    weapons, armor, jewelry = [], [], []
    for it in char.equipment:
        slot = (it.slot or "").lower()
        if slot in _GROUP_WEAPON:
            weapons.append(it)
        elif slot in _GROUP_ARMOR:
            armor.append(it)
        else:
            jewelry.append(it)
    return weapons, armor, jewelry


def _draw(char: GameCharacter, portrait_bytes: Optional[bytes]) -> io.BytesIO:
    from PIL import Image, ImageDraw

    weapons, armor, jewelry = _group_equipment(char)
    rows = max(len(weapons) + 2, len(armor) + 1, len(jewelry) + 1, 1)

    # Höhe dynamisch bestimmen.
    header_h = 24 + _PORTRAIT_H + 24
    titles_h = 52
    gear_h = 44 + rows * 24 + 16
    arcana_h = 70 if char.arcana else 0
    comp_h = 60 if (char.pet or char.wings) else 0
    footer_h = 40
    height = header_h + titles_h + gear_h + arcana_h + comp_h + footer_h

    img = Image.new("RGB", (_W, height), _BG_BOTTOM)
    draw = ImageDraw.Draw(img)

    # Vertikaler Hintergrund-Verlauf.
    for y in range(height):
        t = y / max(height - 1, 1)
        draw.line(
            [(0, y), (_W, y)],
            fill=tuple(int(_BG_TOP[i] + (_BG_BOTTOM[i] - _BG_TOP[i]) * t) for i in range(3)),
        )

    y = 0
    y = _draw_header(draw, img, char, portrait_bytes, y, header_h)
    y = _draw_titles(draw, char, y, titles_h)
    y = _draw_gear(draw, char, weapons, armor, jewelry, y, gear_h)
    if arcana_h:
        y = _draw_arcana(draw, char, y, arcana_h)
    if comp_h:
        y = _draw_companions(draw, char, y, comp_h)
    _draw_footer(draw, y, footer_h)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _hline(draw, y: int) -> None:
    draw.line([(_PAD, y), (_W - _PAD, y)], fill=_LINE, width=1)


def _draw_header(draw, img, char: GameCharacter, portrait_bytes, y0: int, h: int) -> int:
    from PIL import Image, ImageDraw

    top = y0 + 24
    # Portrait
    px, py = _PAD, top
    if portrait_bytes:
        try:
            p = Image.open(io.BytesIO(portrait_bytes)).convert("RGB")
            p = _fit(p, _PORTRAIT_W, _PORTRAIT_H)
            img.paste(p, (px, py))
        except Exception:
            _portrait_placeholder(draw, px, py)
    else:
        _portrait_placeholder(draw, px, py)
    draw.rounded_rectangle([px, py, px + _PORTRAIT_W, py + _PORTRAIT_H],
                           radius=10, outline=(154, 124, 224), width=1)
    # Level-Badge
    lv = f"LV {char.level}" if char.level else "LV ?"
    _badge(draw, px + _PORTRAIT_W // 2, py + _PORTRAIT_H - 12, lv)

    # Identität
    ix = px + _PORTRAIT_W + 22
    cy = top
    if char.title:
        draw.text((ix, cy), f"« {char.title} »", font=_font(15), fill=_FACTION)
        cy += 24
    draw.text((ix, cy), char.name or "Unbekannt", font=_font(34, bold=True), fill=_WHITE)
    cy += 44
    meta = " · ".join(x for x in [
        char.char_class, char.faction, char.server,
        char.region.upper() if char.region else "",
    ] if x)
    draw.text((ix, cy), meta, font=_font(15), fill=_INK_DIM)
    cy += 24
    if char.guild:
        draw.text((ix, cy), f"Legion  {char.guild}", font=_font(13), fill=_INK_FAINT)

    # Combat Power (rechts)
    rx = _W - _PAD
    draw.text((rx, top), "COMBAT POWER", font=_font(11), fill=_INK_FAINT, anchor="ra")
    draw.text((rx, top + 16), _de_num(char.combat_power), font=_font(40, bold=True),
              fill=_CP, anchor="ra")
    if char.item_level:
        draw.text((rx, top + 70), f"Gear Score  {_de_num(char.item_level)}",
                  font=_font(13), fill=_INK_DIM, anchor="ra")

    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


def _draw_titles(draw, char: GameCharacter, y0: int, h: int) -> int:
    cy = y0 + h // 2
    draw.text((_PAD, cy), "TITEL", font=_font(11, bold=True), fill=_FACTION, anchor="lm")
    x = _PAD + 70
    # Angezeigter Titel.
    if char.title:
        x = _chip(draw, x, cy, f"★ {char.title}", fill=_FACTION, text_fill=_WHITE)
    else:
        x = _chip(draw, x, cy, "kein Titel", fill=_LINE, text_fill=_INK_FAINT)
    # Ausgerüstete Stat-Titel (je Attack/Defense/Etc), mit „＋"-Marker.
    stat_titles = [t for t in char.titles if not t.displayed]
    for t in stat_titles[:3]:
        if x > _W - 220:
            break
        x = _chip(draw, x, cy, f"＋ {t.name}", fill=_LINE, text_fill=_INK_DIM)
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


def _draw_gear(draw, char, weapons, armor, jewelry, y0: int, h: int) -> int:
    col_w = (_W - 2 * _PAD) // 3
    cols = [
        ("WAFFEN", weapons),
        ("RÜSTUNG", armor),
        ("SCHMUCK", jewelry),
    ]
    top = y0 + 14
    for i, (label, items) in enumerate(cols):
        cx = _PAD + i * col_w
        draw.text((cx, top), label, font=_font(11, bold=True), fill=_FACTION)
        ry = top + 24
        for it in items:
            _gear_row(draw, cx, ry, col_w - 16, it)
            ry += 24
        # Spaltentrenner
        if i < 2:
            lx = _PAD + (i + 1) * col_w - 8
            draw.line([(lx, top - 4), (lx, y0 + h - 12)], fill=_LINE, width=1)
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


def _gear_row(draw, x: int, y: int, w: int, it: EquipItem) -> None:
    rgb = _grade_rgb(it.grade)
    enh = f"+{it.enchant}" if it.enchant else ""
    ex = f" ✦{it.exceed}" if it.exceed else ""
    # Enchant rechtsbündig, Name links (eingefärbt nach Rarität).
    right = x + w
    if enh:
        draw.text((right, y), enh + ex, font=_font(13, bold=True), fill=rgb, anchor="ra")
    name = _truncate(draw, it.name, _font(13), w - 56)
    draw.text((x, y), name, font=_font(13), fill=rgb)


def _draw_arcana(draw, char: GameCharacter, y0: int, h: int) -> int:
    top = y0 + 14
    draw.text((_PAD, top), "ARCANA", font=_font(11, bold=True), fill=_FACTION)
    x = _PAD
    gy = top + 22
    for it in char.arcana:
        rgb = _grade_rgb(it.grade)
        label = f"+{it.enchant}" if it.enchant else "✦"
        # kleines Gem-Kästchen
        draw.rounded_rectangle([x, gy, x + 26, gy + 34], radius=5, outline=rgb, width=1)
        draw.text((x + 13, gy + 17), label, font=_font(11, bold=True), fill=rgb, anchor="mm")
        name = _truncate(draw, it.name, _font(12), 150)
        draw.text((x + 34, gy + 17), name, font=_font(12), fill=_INK, anchor="lm")
        x += 34 + draw.textlength(name, font=_font(12)) + 24
        if x > _W - 180:
            break
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


def _draw_companions(draw, char: GameCharacter, y0: int, h: int) -> int:
    cy = y0 + h // 2
    half = _W // 2
    if char.pet:
        draw.text((_PAD, cy - 10), "PET", font=_font(10, bold=True), fill=_INK_FAINT)
        draw.text((_PAD, cy + 4), char.pet.name
                  + (f"  ·  Lv {char.pet.level}" if char.pet.level else ""),
                  font=_font(14), fill=_INK, anchor="lm")
    if char.wings:
        draw.text((half, cy - 10), "FLÜGEL", font=_font(10, bold=True), fill=_INK_FAINT)
        wtxt = char.wings.name + (f"  +{char.wings.enchant}" if char.wings.enchant else "")
        rgb = _grade_rgb(char.wings.grade)
        draw.text((half, cy + 4), wtxt, font=_font(14), fill=rgb, anchor="lm")
        draw.line([(half - 14, y0 + 8), (half - 14, y0 + h - 8)], fill=_LINE, width=1)
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


def _draw_footer(draw, y0: int, h: int) -> None:
    cy = y0 + h // 2
    legend = [("Unique", "#e8a24a"), ("Legend", "#bd7ced"),
              ("Special", "#45cece"), ("Rare", "#58c06a"), ("Normal", "#9aa4b2")]
    x = _PAD
    for name, hexc in legend:
        draw.rounded_rectangle([x, cy - 4, x + 9, cy + 5], radius=2, fill=_hex_rgb(hexc))
        draw.text((x + 14, cy), name, font=_font(11), fill=_INK_FAINT, anchor="lm")
        x += 14 + draw.textlength(name, font=_font(11)) + 18
    draw.text((_W - _PAD, cy), "Herdenprofil", font=_font(11, bold=True),
              fill=_FACTION, anchor="rm")


# ── kleine Zeichen-Helfer ─────────────────────────────────────────────────────
def _badge(draw, cx: int, cy: int, text: str) -> None:
    f = _font(11, bold=True)
    w = draw.textlength(text, font=f)
    draw.rounded_rectangle([cx - w // 2 - 10, cy - 10, cx + w // 2 + 10, cy + 10],
                           radius=10, fill=(9, 11, 18), outline=(154, 124, 224), width=1)
    draw.text((cx, cy), text, font=f, fill=(243, 238, 252), anchor="mm")


def _chip(draw, x: int, cy: int, text: str, *, fill, text_fill, dashed: bool = False) -> int:
    f = _font(12)
    w = draw.textlength(text, font=f)
    pad = 11
    outline = fill if not dashed else _INK_FAINT
    draw.rounded_rectangle([x, cy - 13, x + w + 2 * pad, cy + 13], radius=13,
                           outline=outline, width=1)
    draw.text((x + pad, cy), text, font=f, fill=text_fill, anchor="lm")
    return int(x + w + 2 * pad + 8)


def _portrait_placeholder(draw, x: int, y: int) -> None:
    draw.rounded_rectangle([x, y, x + _PORTRAIT_W, y + _PORTRAIT_H], radius=10,
                           fill=_PANEL)
    draw.text((x + _PORTRAIT_W // 2, y + _PORTRAIT_H // 2), "◆",
              font=_font(40), fill=_FACTION, anchor="mm")


def _fit(img, w: int, h: int):
    """Skaliert/beschneidet mittig auf exakt (w, h)."""
    from PIL import Image
    src_w, src_h = img.size
    scale = max(w / src_w, h / src_h)
    img = img.resize((max(1, int(src_w * scale)), max(1, int(src_h * scale))), Image.LANCZOS)
    nw, nh = img.size
    left, top = (nw - w) // 2, (nh - h) // 2
    return img.crop((left, top, left + w, top + h))


def _truncate(draw, text: str, font, max_w: float) -> str:
    if draw.textlength(text, font=font) <= max_w:
        return text
    ell = "…"
    while text and draw.textlength(text + ell, font=font) > max_w:
        text = text[:-1]
    return text + ell
