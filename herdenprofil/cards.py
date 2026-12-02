"""
cards.py – Pillow-Rendering der Charakterkarte (Shugo-Style)

Erzeugt aus einem GameCharacter ein PNG: Header (Portrait, Name, Titel, Meta,
Combat Power, Gear Score), Titel-Zeile (angezeigter + Stat-Titel), Ausrüstung in
drei Spalten mit Item-Icons und Rarität-Farbkodierung, Arcana mit Icons, Pet &
Flügel mit Icons, Footer mit Rarität-Legende.

Design:
  • Pillow wird LAZY importiert; ohne Pillow liefert `render_card` None und der
    Aufrufer nutzt das Embed-Fallback.
  • Alle Bilder (Portrait + Icons) kommen aus dem ImageCache (einmal geladen,
    danach von Platte/Speicher). Das Zeichnen läuft synchron im Executor.
  • Fonts: `assets/fonts/` hat Vorrang, sonst DejaVu (System), sonst Default.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from . import constants as C
from .providers.base import EquipItem, GameCharacter

log = logging.getLogger("red.dark-cogs.herdenprofil.cards")

_ASSETS_FONTS = os.path.join(os.path.dirname(__file__), "assets", "fonts")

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

# ── Palette ──────────────────────────────────────────────────────────────────
_BG_TOP = (17, 21, 31)
_BG_BOTTOM = (12, 15, 23)
_PANEL = (22, 27, 40)
_LINE = (38, 45, 62)
_INK = (215, 220, 237)
_INK_DIM = (139, 147, 167)
_INK_FAINT = (102, 110, 130)
# Akzent für Überschriften/Rahmen/Marke – bewusst BLAU, damit es sich klar von
# der (lila) „Legend"-Rarität unterscheidet.
_ACCENT = (123, 158, 224)   # #7b9ee0 – Stahlblau
_ACCENT_DIM = (86, 112, 166)  # dezentere Variante für Rahmen/Trennlinien-Akzente
_CP = (236, 194, 76)
_WHITE = (244, 245, 251)
# Dezente Füllung für den Haupttitel-Chip (hebt ihn ohne farbige Umrandung hervor).
_MAIN_TITLE_FILL = (30, 38, 56)

# Stat-Titel-Icons (Kategorie) – shugos eigene Grafiken.
_SHUGO_TITLE_IMG = {
    "attack": "https://shugo.gg/assets/images/titles/title-attack.webp",
    "defense": "https://shugo.gg/assets/images/titles/title-defense.webp",
    "etc": "https://shugo.gg/assets/images/titles/title-utility.webp",
}
# Fallback-Farbpunkt, falls ein Icon nicht geladen werden kann.
_TITLE_CAT = {
    "attack": (216, 107, 107),
    "defense": (107, 159, 216),
    "etc": (154, 164, 178),
}


def _title_img_url(category: str) -> str:
    return _SHUGO_TITLE_IMG.get((category or "etc").lower(), _SHUGO_TITLE_IMG["etc"])

# ── Layout ───────────────────────────────────────────────────────────────────
_W = 900
_PAD = 28
_PORTRAIT_W, _PORTRAIT_H = 118, 142
_ROW_H = 27
_GEAR_ICON = 22
_ARC_ICON = 34
_COMP_ICON = 34

_GROUP_WEAPON = {"mainhand", "subhand"}
_GROUP_ARMOR = {"helmet", "torso", "pants", "shoulder", "gloves", "boots", "cape", "belt"}


# ─────────────────────────────────────────────────────────────────────────────
# Öffentliche API
# ─────────────────────────────────────────────────────────────────────────────
def pillow_available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except Exception:
        return False


async def render_card(char: GameCharacter, images) -> Optional[io.BytesIO]:
    """Rendert die Karte als PNG-BytesIO, oder None wenn Pillow fehlt/Fehler.

    `images` ist ein ImageCache; alle Portraits/Icons werden darüber geladen."""
    if not pillow_available():
        return None

    urls: List[str] = []
    if char.portrait_url:
        urls.append(char.portrait_url)
    for it in list(char.equipment) + list(char.arcana):
        if it.icon:
            urls.append(it.icon)
    for t in char.titles:
        if not t.displayed:
            urls.append(_title_img_url(t.category))
    class_icon = char.extra.get("class_icon") if isinstance(char.extra, dict) else None
    if class_icon:
        urls.append(class_icon)
    if char.pet and char.pet.icon:
        urls.append(char.pet.icon)
    if char.wings and char.wings.icon:
        urls.append(char.wings.icon)

    icon_bytes: Dict[str, bytes] = {}
    if images is not None:
        try:
            icon_bytes = await images.fetch_many(urls)
        except Exception:  # noqa: BLE001
            log.debug("Icon-Vorladen fehlgeschlagen", exc_info=True)

    loop = asyncio.get_event_loop()
    try:
        return await loop.run_in_executor(None, _draw, char, icon_bytes)
    except Exception:  # noqa: BLE001
        log.exception("Karten-Rendering fehlgeschlagen")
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
# Farb-/Zahlen-Helfer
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


# ─────────────────────────────────────────────────────────────────────────────
# Haupt-Zeichnung
# ─────────────────────────────────────────────────────────────────────────────
def _draw(char: GameCharacter, icons: Dict[str, bytes]) -> io.BytesIO:
    from PIL import Image, ImageDraw

    weapons, armor, jewelry = _group_equipment(char)
    rows = max(len(weapons), len(armor), len(jewelry), 1)

    header_h = 24 + _PORTRAIT_H + 24
    titles_h = 54
    gear_h = 16 + 22 + rows * _ROW_H + 14
    arcana_h = 16 + 20 + _ARC_ICON + 14 if char.arcana else 0
    comp_h = 66 if (char.pet or char.wings) else 0
    footer_h = 40
    height = header_h + titles_h + gear_h + arcana_h + comp_h + footer_h

    img = Image.new("RGB", (_W, height), _BG_BOTTOM)
    draw = ImageDraw.Draw(img)
    for yy in range(height):
        t = yy / max(height - 1, 1)
        draw.line([(0, yy), (_W, yy)],
                  fill=tuple(int(_BG_TOP[i] + (_BG_BOTTOM[i] - _BG_TOP[i]) * t) for i in range(3)))

    y = 0
    y = _draw_header(draw, img, char, icons, y, header_h)
    y = _draw_titles(draw, img, char, icons, y, titles_h)
    y = _draw_gear(draw, img, char, icons, weapons, armor, jewelry, y, gear_h)
    if arcana_h:
        y = _draw_arcana(draw, img, char, icons, y, arcana_h)
    if comp_h:
        y = _draw_companions(draw, img, char, icons, y, comp_h)
    _draw_footer(draw, char, y, footer_h)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _hline(draw, y: int) -> None:
    draw.line([(_PAD, y), (_W - _PAD, y)], fill=_LINE, width=1)


# ── Icons ─────────────────────────────────────────────────────────────────────
def _paste_icon(img, icons: Dict[str, bytes], url: str, x: int, y: int, size: int) -> bool:
    data = icons.get(url) if url else None
    if not data:
        return False
    try:
        from PIL import Image
        ic = Image.open(io.BytesIO(data)).convert("RGBA").resize((size, size), Image.LANCZOS)
        img.paste(ic, (int(x), int(y)), ic)
        return True
    except Exception:  # noqa: BLE001
        return False


def _icon_slot(draw, img, icons, url, x, y, size, grade_rgb) -> None:
    """Zeichnet ein gerahmtes Icon (oder einen Platzhalter-Rahmen)."""
    draw.rounded_rectangle([x, y, x + size, y + size], radius=5, fill=_PANEL)
    if not _paste_icon(img, icons, url, x + 1, y + 1, size - 2):
        draw.ellipse([x + size // 2 - 3, y + size // 2 - 3, x + size // 2 + 3, y + size // 2 + 3],
                     fill=grade_rgb)
    draw.rounded_rectangle([x, y, x + size, y + size], radius=5, outline=grade_rgb, width=1)


# ── Header ────────────────────────────────────────────────────────────────────
def _draw_header(draw, img, char, icons, y0: int, h: int) -> int:
    from PIL import Image

    top = y0 + 24
    px, py = _PAD, top
    pasted = False
    if char.portrait_url and char.portrait_url in icons:
        try:
            p = Image.open(io.BytesIO(icons[char.portrait_url])).convert("RGB")
            img.paste(_fit(p, _PORTRAIT_W, _PORTRAIT_H), (px, py))
            pasted = True
        except Exception:  # noqa: BLE001
            pasted = False
    if not pasted:
        _portrait_placeholder(draw, px, py)
    draw.rounded_rectangle([px, py, px + _PORTRAIT_W, py + _PORTRAIT_H],
                           radius=10, outline=_ACCENT, width=1)
    _badge(draw, px + _PORTRAIT_W // 2, py + _PORTRAIT_H - 12,
           f"LV {char.level}" if char.level else "LV ?")

    # Identitätsblock vertikal zum Portrait zentriert (der redundante Titel über
    # dem Namen entfällt – der Titel steht in der TITEL-Zeile darunter).
    ix = px + _PORTRAIT_W + 22
    cy = top + 26
    draw.text((ix, cy), char.name or "Unbekannt", font=_font(34, bold=True), fill=_WHITE)
    cy += 46
    meta = " · ".join(x for x in [
        char.char_class, char.faction, char.server,
        char.region.upper() if char.region else "",
    ] if x)
    # Klassen-Icon direkt vor der Meta-Zeile, vertikal auf die Textmitte zentriert.
    my = cy + 9  # Mittellinie der Meta-Zeile
    mx = ix
    class_icon = char.extra.get("class_icon") if isinstance(char.extra, dict) else None
    if class_icon and _paste_icon(img, icons, class_icon, ix, my - 10, 20):
        mx += 26
    draw.text((mx, my), meta, font=_font(15), fill=_INK_DIM, anchor="lm")
    cy += 24
    if char.guild:
        draw.text((ix, cy), f"Legion  {char.guild}", font=_font(13), fill=_INK_FAINT)

    rx = _W - _PAD
    draw.text((rx, top), "COMBAT POWER", font=_font(11), fill=_INK_FAINT, anchor="ra")
    draw.text((rx, top + 16), _de_num(char.combat_power), font=_font(40, bold=True),
              fill=_CP, anchor="ra")
    if char.item_level:
        draw.text((rx, top + 72), "GEAR SCORE", font=_font(10), fill=_INK_FAINT, anchor="ra")
        draw.text((rx, top + 86), _de_num(char.item_level), font=_font(17, bold=True),
                  fill=_INK, anchor="ra")

    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


# ── Titel ─────────────────────────────────────────────────────────────────────
def _draw_titles(draw, img, char, icons, y0: int, h: int) -> int:
    cy = y0 + h // 2
    draw.text((_PAD, cy), "TITEL", font=_font(11, bold=True), fill=_ACCENT, anchor="lm")
    x = _PAD + 64
    # Haupttitel (angezeigt): Text in Seltenheitsfarbe, neutrale Umrandung, aber
    # mit dezenter Füllung + Stern, damit er klar hervorsticht.
    displayed = next((t for t in char.titles if t.displayed), None)
    if char.title:
        grade = displayed.grade if displayed else ""
        x = _chip(draw, img, icons, x, cy, char.title, outline=_LINE,
                  text_fill=_grade_rgb(grade), fill=_MAIN_TITLE_FILL, star=True)
    # Stat-Titel: Text in Seltenheitsfarbe, neutrale Umrandung, Kategorie-Icon.
    for t in [t for t in char.titles if not t.displayed][:3]:
        if x > _W - 200:
            break
        cat = (t.category or "etc").lower()
        x = _chip(draw, img, icons, x, cy, t.name, outline=_LINE,
                  text_fill=_grade_rgb(t.grade), icon_url=_title_img_url(cat),
                  dot=_TITLE_CAT.get(cat, _TITLE_CAT["etc"]))
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


# ── Ausrüstung ────────────────────────────────────────────────────────────────
def _draw_gear(draw, img, char, icons, weapons, armor, jewelry, y0: int, h: int) -> int:
    col_w = (_W - 2 * _PAD) // 3
    cols = [("WAFFEN", weapons), ("RÜSTUNG", armor), ("SCHMUCK", jewelry)]
    top = y0 + 16
    for i, (label, items) in enumerate(cols):
        cx = _PAD + i * col_w
        draw.text((cx, top), label, font=_font(11, bold=True), fill=_ACCENT)
        ry = top + 24
        for it in items:
            _gear_row(draw, img, icons, cx, ry, col_w - 18, it)
            ry += _ROW_H
        if i < 2:
            lx = _PAD + (i + 1) * col_w - 9
            draw.line([(lx, top - 4), (lx, y0 + h - 12)], fill=_LINE, width=1)
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


def _gear_row(draw, img, icons, x: int, y: int, w: int, it: EquipItem) -> None:
    rgb = _grade_rgb(it.grade)
    mid = y + _ROW_H // 2
    _icon_slot(draw, img, icons, it.icon, x, y + (_ROW_H - _GEAR_ICON) // 2, _GEAR_ICON, rgb)
    tx = x + _GEAR_ICON + 8
    right = x + w
    enh = f"+{it.enchant}" if it.enchant else ""
    enh_w = 0
    if enh:
        draw.text((right, mid), enh, font=_font(13, bold=True), fill=rgb, anchor="rm")
        enh_w = int(draw.textlength(enh, font=_font(13, bold=True))) + 10
    name = _truncate(draw, it.name, _font(13), right - tx - enh_w)
    draw.text((tx, mid), name, font=_font(13), fill=rgb, anchor="lm")


# ── Arcana ────────────────────────────────────────────────────────────────────
def _draw_arcana(draw, img, char, icons, y0: int, h: int) -> int:
    top = y0 + 16
    draw.text((_PAD, top), "ARCANA", font=_font(11, bold=True), fill=_ACCENT)
    gy = top + 20
    cell_w = (_W - 2 * _PAD) // max(len(char.arcana), 1)
    for i, it in enumerate(char.arcana):
        cx = _PAD + i * cell_w
        rgb = _grade_rgb(it.grade)
        _icon_slot(draw, img, icons, it.icon, cx, gy, _ARC_ICON, rgb)
        tx = cx + _ARC_ICON + 8
        name = _truncate(draw, it.name, _font(12), cell_w - _ARC_ICON - 16)
        # Name oben, Verzauberungsstufe darunter (nicht auf dem Icon).
        draw.text((tx, gy + _ARC_ICON // 2 - 7), name, font=_font(12), fill=_INK, anchor="lm")
        if it.enchant:
            draw.text((tx, gy + _ARC_ICON // 2 + 9), f"+{it.enchant}",
                      font=_font(11, bold=True), fill=rgb, anchor="lm")
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


# ── Pet & Flügel ──────────────────────────────────────────────────────────────
def _draw_companions(draw, img, char, icons, y0: int, h: int) -> int:
    mid = y0 + h // 2
    half = _W // 2

    def block(x, label, name, icon_url, rgb, level=0, enchant=0):
        _icon_slot(draw, img, icons, icon_url, x, mid - _COMP_ICON // 2, _COMP_ICON, rgb)
        tx = x + _COMP_ICON + 12
        # Label + Name als enger Block, vertikal auf die Icon-Mitte zentriert.
        draw.text((tx, mid - 12), label, font=_font(10, bold=True), fill=_INK_FAINT, anchor="lm")
        detail = name
        if level:
            detail += f"  ·  Lv {level}"
        if enchant:
            detail += f"  +{enchant}"
        draw.text((tx, mid + 9), detail, font=_font(15), fill=_INK, anchor="lm")

    if char.pet:
        block(_PAD, "PET", char.pet.name or "—", char.pet.icon, _ACCENT,
              level=char.pet.level)
    if char.wings:
        draw.line([(half - 16, y0 + 10), (half - 16, y0 + h - 10)], fill=_LINE, width=1)
        block(half, "FLÜGEL", char.wings.name or "—", char.wings.icon,
              _grade_rgb(char.wings.grade), enchant=char.wings.enchant)
    bottom = y0 + h
    _hline(draw, bottom)
    return bottom


# ── Footer ────────────────────────────────────────────────────────────────────
def _draw_footer(draw, char, y0: int, h: int) -> None:
    cy = y0 + h // 2
    legend = [("Unique", "#e8a24a"), ("Legend", "#bd7ced"),
              ("Special", "#45cece"), ("Rare", "#58c06a"), ("Normal", "#9aa4b2")]
    x = _PAD
    for name, hexc in legend:
        draw.rounded_rectangle([x, cy - 4, x + 9, cy + 5], radius=2, fill=_hex_rgb(hexc))
        draw.text((x + 14, cy), name, font=_font(11), fill=_INK_FAINT, anchor="lm")
        x += 14 + int(draw.textlength(name, font=_font(11))) + 18

    # Zeitstempel (Stand des Snapshots) + Marke, rechtsbündig.
    if char.fetched_at:
        stand = datetime.datetime.fromtimestamp(char.fetched_at).strftime("%d.%m.%Y %H:%M")
    else:
        stand = "—"
    rx = _W - _PAD
    draw.text((rx, cy), "Herdenprofil", font=_font(11, bold=True), fill=_ACCENT, anchor="rm")
    brand_w = int(draw.textlength("Herdenprofil", font=_font(11, bold=True)))
    draw.text((rx - brand_w - 10, cy), f"Stand: {stand} Uhr  ·",
              font=_font(11), fill=_INK_FAINT, anchor="rm")


# ── kleine Helfer ─────────────────────────────────────────────────────────────
def _badge(draw, cx: int, cy: int, text: str) -> None:
    f = _font(11, bold=True)
    w = draw.textlength(text, font=f)
    draw.rounded_rectangle([cx - w // 2 - 10, cy - 10, cx + w // 2 + 10, cy + 10],
                           radius=10, fill=(9, 11, 18), outline=_ACCENT, width=1)
    draw.text((cx, cy), text, font=f, fill=(243, 238, 252), anchor="mm")


def _chip(draw, img, icons, x: int, cy: int, text: str, *, outline, text_fill,
          fill=None, dot=None, icon_url=None, star: bool = False) -> int:
    f = _font(12)
    tw = int(draw.textlength(text, font=f))
    pad = 11
    lead = 20 if (dot or star or icon_url) else 0
    w = tw + lead
    draw.rounded_rectangle([x, cy - 13, x + w + 2 * pad, cy + 13], radius=13,
                           fill=fill, outline=outline, width=1)
    tx = x + pad
    if star:
        draw.text((tx, cy), "★", font=f, fill=_CP, anchor="lm")
        tx += lead
    elif icon_url and _paste_icon(img, icons, icon_url, tx, cy - 9, 18):
        tx += lead
    elif dot:
        draw.ellipse([tx + 5, cy - 4, tx + 13, cy + 4], fill=dot)
        tx += lead
    draw.text((tx, cy), text, font=f, fill=text_fill, anchor="lm")
    return int(x + w + 2 * pad + 8)


def _portrait_placeholder(draw, x: int, y: int) -> None:
    draw.rounded_rectangle([x, y, x + _PORTRAIT_W, y + _PORTRAIT_H], radius=10, fill=_PANEL)
    draw.text((x + _PORTRAIT_W // 2, y + _PORTRAIT_H // 2), "?",
              font=_font(40, bold=True), fill=_ACCENT, anchor="mm")


def _fit(img, w: int, h: int):
    from PIL import Image
    src_w, src_h = img.size
    scale = max(w / src_w, h / src_h)
    img = img.resize((max(1, int(src_w * scale)), max(1, int(src_h * scale))), Image.LANCZOS)
    nw, nh = img.size
    left, top = (nw - w) // 2, (nh - h) // 2
    return img.crop((left, top, left + w, top + h))


def _truncate(draw, text: str, font, max_w: float) -> str:
    if max_w <= 0:
        return ""
    if draw.textlength(text, font=font) <= max_w:
        return text
    ell = "…"
    while text and draw.textlength(text + ell, font=font) > max_w:
        text = text[:-1]
    return text + ell


# ─────────────────────────────────────────────────────────────────────────────
# Arcana-Detailkarte (Set + Skills)
# ─────────────────────────────────────────────────────────────────────────────
_ARC_BLOCK = 76


async def render_arcana(char: GameCharacter, details, images) -> Optional[io.BytesIO]:
    """details = Liste[(EquipItem, detail-dict)]."""
    if not pillow_available():
        return None
    urls: List[str] = []
    for it, d in details:
        if it.icon:
            urls.append(it.icon)
        for s in (d or {}).get("sub_skills", []) or []:
            if s.get("icon"):
                urls.append(s["icon"])
    icon_bytes: Dict[str, bytes] = {}
    if images is not None:
        try:
            icon_bytes = await images.fetch_many(urls)
        except Exception:  # noqa: BLE001
            pass
    loop = asyncio.get_event_loop()
    try:
        return await loop.run_in_executor(None, _draw_arcana_card, char, details, icon_bytes)
    except Exception:  # noqa: BLE001
        log.exception("Arcana-Karte fehlgeschlagen")
        return None


def _draw_arcana_card(char: GameCharacter, details, icons) -> io.BytesIO:
    from PIL import Image, ImageDraw

    set_info = next((d.get("set") for _it, d in details if d and d.get("set")), None)
    header_h = 72 + (20 if set_info else 0)
    footer_h = 34
    height = header_h + len(details) * _ARC_BLOCK + footer_h

    img = Image.new("RGB", (_W, height), _BG_BOTTOM)
    draw = ImageDraw.Draw(img)
    for yy in range(height):
        t = yy / max(height - 1, 1)
        draw.line([(0, yy), (_W, yy)],
                  fill=tuple(int(_BG_TOP[i] + (_BG_BOTTOM[i] - _BG_TOP[i]) * t) for i in range(3)))

    draw.text((_PAD, 20), "ARCANA", font=_font(12, bold=True), fill=_ACCENT)
    draw.text((_PAD, 38), char.name or "?", font=_font(26, bold=True), fill=_WHITE)
    if set_info:
        draw.text((_PAD, 74), f"Set: {set_info.get('name', '')} · {set_info.get('count', 0)} ausgerüstet",
                  font=_font(13), fill=_CP)
    _hline(draw, header_h)

    y = header_h
    for it, d in details:
        _arcana_block(draw, img, icons, y, it, d or {})
        y += _ARC_BLOCK

    cy = y + footer_h // 2
    draw.text((_PAD, cy), "Skills aus der Spiel-API · Namen aktuell englisch",
              font=_font(10), fill=_INK_FAINT, anchor="lm")
    draw.text((_W - _PAD, cy), "Herdenprofil", font=_font(11, bold=True), fill=_ACCENT, anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _arcana_block(draw, img, icons, y, it, detail) -> None:
    rgb = _grade_rgb(it.grade)
    _icon_slot(draw, img, icons, it.icon, _PAD, y + 8, 44, rgb)
    tx = _PAD + 56
    draw.text((tx, y + 10), it.name or "?", font=_font(16, bold=True), fill=rgb)
    if it.enchant:
        nw = int(draw.textlength(it.name or "?", font=_font(16, bold=True)))
        draw.text((tx + nw + 10, y + 12), f"+{it.enchant}", font=_font(13, bold=True), fill=_CP)

    # Skills (subSkills) als kleine Icons + Name +Level
    sx = tx
    sy = y + 44
    skills = detail.get("sub_skills", []) or []
    if not skills:
        draw.text((sx, sy), "—", font=_font(12), fill=_INK_FAINT, anchor="lm")
    for s in skills:
        label = f"{s.get('name', '')} +{s.get('level', 0)}"
        w = int(draw.textlength(label, font=_font(12)))
        if sx + 20 + w > _W - _PAD:
            break
        if _paste_icon(img, icons, s.get("icon", ""), sx, sy - 8, 16):
            sx += 19
        draw.text((sx, sy), label, font=_font(12), fill=_INK, anchor="lm")
        sx += w + 16
    _hline(draw, y + _ARC_BLOCK)


# ─────────────────────────────────────────────────────────────────────────────
# Leaderboard (pro Spiel)
# ─────────────────────────────────────────────────────────────────────────────
_LB_ROW = 54
_RANK_COLORS = {1: (232, 194, 74), 2: (198, 204, 216), 3: (205, 143, 82)}


async def render_leaderboard(rows, images, *, game_name: str, guild_name: str,
                             sort_label: str, self_id: int) -> Optional[io.BytesIO]:
    """Rendert ein Leaderboard als PNG. `rows` = Liste[(GameCharacter, member_name, user_id)],
    bereits sortiert (Platz 1 zuerst)."""
    if not pillow_available():
        return None
    urls = [c.portrait_url for (c, _m, _u) in rows if c.portrait_url]
    icon_bytes: Dict[str, bytes] = {}
    if images is not None:
        try:
            icon_bytes = await images.fetch_many(urls)
        except Exception:  # noqa: BLE001
            pass
    loop = asyncio.get_event_loop()
    try:
        return await loop.run_in_executor(
            None, _draw_leaderboard, rows, icon_bytes, game_name, guild_name, sort_label, self_id)
    except Exception:  # noqa: BLE001
        log.exception("Leaderboard-Rendering fehlgeschlagen")
        return None


def _draw_leaderboard(rows, icons, game_name, guild_name, sort_label, self_id) -> io.BytesIO:
    from PIL import Image, ImageDraw

    header_h = 76
    footer_h = 36
    height = header_h + len(rows) * _LB_ROW + footer_h

    img = Image.new("RGB", (_W, height), _BG_BOTTOM)
    draw = ImageDraw.Draw(img)
    for yy in range(height):
        t = yy / max(height - 1, 1)
        draw.line([(0, yy), (_W, yy)],
                  fill=tuple(int(_BG_TOP[i] + (_BG_BOTTOM[i] - _BG_TOP[i]) * t) for i in range(3)))

    draw.text((_PAD, 20), "LEADERBOARD", font=_font(12, bold=True), fill=_ACCENT)
    draw.text((_PAD, 38), game_name, font=_font(27, bold=True), fill=_WHITE)
    draw.text((_W - _PAD, 24), guild_name, font=_font(14), fill=_INK_DIM, anchor="ra")
    draw.text((_W - _PAD, 46), f"nach {sort_label} · {len(rows)} Charaktere",
              font=_font(12), fill=_INK_FAINT, anchor="ra")
    _hline(draw, header_h)

    by_cp = sort_label.lower().startswith("combat")
    y = header_h
    for rank, (char, member_name, user_id) in enumerate(rows, start=1):
        _lb_row(draw, img, icons, y, rank, char, member_name, user_id == self_id, by_cp)
        y += _LB_ROW

    cy = y + footer_h // 2
    stand = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
    draw.text((_PAD, cy), f"Stand: {stand} Uhr", font=_font(11), fill=_INK_FAINT, anchor="lm")
    draw.text((_W - _PAD, cy), "Herdenprofil", font=_font(11, bold=True), fill=_ACCENT, anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _lb_row(draw, img, icons, y, rank, char, member_name, is_self, by_cp) -> None:
    mid = y + _LB_ROW // 2
    if is_self:
        draw.rounded_rectangle([_PAD - 8, y + 4, _W - _PAD + 8, y + _LB_ROW - 4],
                               radius=8, fill=(26, 33, 50))

    # Rang (Top 3 als farbiger Kreis, sonst Zahl)
    rc = _RANK_COLORS.get(rank, _INK_DIM)
    if rank <= 3:
        draw.ellipse([_PAD, mid - 15, _PAD + 30, mid + 15], fill=rc)
        draw.text((_PAD + 15, mid), str(rank), font=_font(15, bold=True), fill=_BG_BOTTOM, anchor="mm")
    else:
        draw.text((_PAD + 15, mid), str(rank), font=_font(16, bold=True), fill=rc, anchor="mm")

    # Portrait
    px = _PAD + 44
    _icon_slot(draw, img, icons, char.portrait_url, px, mid - 20, 40, _ACCENT_DIM)

    # Name + Meta
    tx = px + 52
    draw.text((tx, mid - 11), char.name or "?", font=_font(16, bold=True), fill=_WHITE, anchor="lm")
    meta = " · ".join(x for x in [char.char_class, char.server, f"@{member_name}"] if x)
    draw.text((tx, mid + 10), _truncate(draw, meta, _font(12), 430),
              font=_font(12), fill=_INK_DIM, anchor="lm")

    # Primär-/Sekundärwert rechts
    rx = _W - _PAD
    primary = char.combat_power if by_cp else char.item_level
    sec_label, sec_val = ("Gear Score", char.item_level) if by_cp else ("Combat Power", char.combat_power)
    draw.text((rx, mid - 10), _de_num(primary), font=_font(22, bold=True), fill=_CP, anchor="rm")
    draw.text((rx, mid + 11), f"{sec_label} {_de_num(sec_val)}",
              font=_font(11), fill=_INK_FAINT, anchor="rm")
