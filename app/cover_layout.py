"""Lay out exact cover typography, uploaded logos, and clean fallback covers."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from textwrap import wrap

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

SUPPORTED_FORMATS = ("PNG", "JPEG", "WEBP")
MAX_PIXELS = 16_000_000


def load_image(data: bytes, formats=SUPPORTED_FORMATS) -> Image.Image:
    with Image.open(BytesIO(data), formats=formats) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError("Image dimensions exceed the supported limit")
        return ImageOps.exif_transpose(image).convert("RGBA")


FONT_NAMES = ("Montserrat-Bold.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "arialbd.ttf", "seguiemj.ttf")
SCRIPT_FONT_NAMES = (
    "Pacifico-Regular.ttf",
    "DancingScript-Bold.ttf",
    "segoesc.ttf",
    "BRUSHSCI.TTF",
    "DejaVuSerif-BoldItalic.ttf",
    "LiberationSerif-BoldItalic.ttf",
    "georgiai.ttf",
)
_LOCAL_FONT_DIR = str(Path(__file__).resolve().parent.parent / "data" / "fonts")
FONT_DIRS = (
    _LOCAL_FONT_DIR,
    "/usr/share/fonts/TTF",
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/liberation2",
    "/usr/share/fonts/truetype/liberation",
    "C:/Windows/Fonts",
)
FALLBACK_PUNCTUATION = str.maketrans({
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2026": "...",
})


def find_title_font() -> str | None:
    for candidate in (*(str(Path(folder) / name) for folder in FONT_DIRS for name in FONT_NAMES), *FONT_NAMES):
        try:
            ImageFont.truetype(candidate, 12)
            return candidate
        except OSError:
            continue
    return None


def find_script_font() -> str | None:
    for candidate in (*(str(Path(folder) / name) for folder in FONT_DIRS for name in SCRIPT_FONT_NAMES), *SCRIPT_FONT_NAMES):
        try:
            ImageFont.truetype(candidate, 12)
            return candidate
        except OSError:
            continue
    return find_title_font()


def _apply_bottom_scrim(cover: Image.Image, height_frac: float = 0.42, max_alpha: int = 185) -> None:
    """Weicher dunkler Verlauf am unteren Rand, damit Neon-Handschrift-Titel & Artist maximal leuchten."""
    scrim_h = max(24, int(cover.height * height_frac))
    scrim = Image.new("RGBA", (cover.width, scrim_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(scrim)
    for y in range(scrim_h):
        alpha = int(max_alpha * ((y / max(1, scrim_h - 1)) ** 1.45))
        sd.line([(0, y), (cover.width, y)], fill=(6, 10, 24, alpha))
    cover.alpha_composite(scrim, (0, cover.height - scrim_h))


def _draw_rainbow_bar(cover: Image.Image, cx: float, y: float, width: int, height: int) -> None:
    """Zeichnet einen leuchtenden Regenbogen-/Neon-Akzentbalken (wie bei Empathic-Leon-Covern)."""
    bar = Image.new("RGBA", cover.size, (0, 0, 0, 0))
    bd = ImageDraw.Draw(bar)
    x0 = int(cx - width / 2)
    colors = [
        (56, 189, 248),   # Cyan/Hellblau
        (168, 85, 247),   # Violett
        (236, 72, 153),   # Neon-Pink
        (251, 191, 36),   # Warm-Gold
    ]
    steps = max(1, width)
    for i in range(steps):
        t = i / max(1, steps - 1) * (len(colors) - 1)
        idx = min(len(colors) - 2, int(t))
        frac = t - idx
        c0, c1 = colors[idx], colors[idx + 1]
        r = int(c0[0] + (c1[0] - c0[0]) * frac)
        g = int(c0[1] + (c1[1] - c0[1]) * frac)
        b = int(c0[2] + (c1[2] - c0[2]) * frac)
        bd.line([(x0 + i, int(y)), (x0 + i, int(y + height))], fill=(r, g, b, 240))
    cover.alpha_composite(bar.filter(ImageFilter.GaussianBlur(radius=max(4, height * 2))))
    cover.alpha_composite(bar)


def _parse_hex_rgb(val: str | None, default: tuple[int, int, int]) -> tuple[int, int, int]:
    s = (val or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return default


def draw_title(
    cover: Image.Image,
    title: str,
    artist: str = "",
    subtitle: str = "",
    style_key: str = "overlay_neon_script",
    text_color: str = "",
    accent_color: str = "",
    text_position: str = "bottom",
) -> None:
    """Zeichnet 100% fehlerfreie, farblich anpassbare Designer-Typografie (Neon-Handschrift, Regenbogen-Balken, Banner-Layout)."""
    is_banner = cover.width > int(cover.height * 1.35)
    sans_file = find_title_font()
    script_file = find_script_font() if style_key != "overlay_styled" else find_title_font()
    if sans_file is None:
        title = title.translate(FALLBACK_PUNCTUATION)

    def font_sans(sz: int):
        return ImageFont.truetype(sans_file, sz) if sans_file else ImageFont.load_default(size=sz)

    def font_script(sz: int):
        return ImageFont.truetype(script_file, sz) if script_file else ImageFont.load_default(size=sz)

    # Benutzerdefinierte Farben oder passende Stil-Standardfarben
    if style_key == "ai_cinematic_gold":
        def_p, def_s = (255, 196, 86), (255, 132, 64)
    elif style_key == "ai_pop_rainbow":
        def_p, def_s = (56, 189, 248), (236, 72, 153)
    else:
        def_p, def_s = (56, 189, 248), (244, 114, 182)
    glow_primary = _parse_hex_rgb(text_color, def_p)
    glow_secondary = _parse_hex_rgb(accent_color, def_s)

    tmp_draw = ImageDraw.Draw(cover)
    pos = (text_position or "bottom").strip().lower()
    if is_banner:
        cx = cover.width * 0.67
        max_width = cover.width * 0.56
        base_size = max(18, round(cover.height * 0.165))
    else:
        if pos == "top":
            _apply_top_scrim(cover, height_frac=0.38, max_alpha=185)
        elif pos == "bottom":
            _apply_bottom_scrim(cover, height_frac=0.44, max_alpha=195)
        cx = cover.width * 0.5
        max_width = cover.width * 0.86
        base_size = max(16, round(cover.width * 0.105))

    lines = "\n".join(wrap(title, width=18))
    size = base_size
    font = font_script(size)
    while size > 14 and any(tmp_draw.textlength(line, font=font) > max_width for line in lines.splitlines()):
        size -= 2
        font = font_script(size)

    spacing = max(4, size // 6)
    line_count = len(lines.splitlines())
    title_block_h = line_count * (size + spacing)
    total_h = title_block_h + (int(size * 0.65) if artist.strip() else 0) + (int(size * 0.45) if subtitle.strip() else 0)

    if is_banner:
        y_start = max(int(cover.height * 0.14), int((cover.height - total_h) * 0.42))
    elif pos == "top":
        y_start = int(cover.height * 0.06)
    elif pos == "center":
        y_start = max(int(cover.height * 0.18), int((cover.height - total_h) * 0.5))
    else:
        y_start = max(int(cover.height * 0.48), int(cover.height * 0.90 - total_h))

    y_cur = y_start
    if artist.strip():
        art_sz = max(17, round(size * 0.36))
        art_f = font_sans(art_sz)
        art_txt = artist.strip()
        tw_art = int(tmp_draw.textlength(art_txt, font=art_f))
        pad_ax, pad_ay = max(16, art_sz // 2), max(6, art_sz // 4)
        # Dunkle, edle Kontrast-Kapsel hinter dem Künstlernamen (damit er vor JEDEM Hintergrund gestochen scharf bleibt!)
        art_bg = Image.new("RGBA", cover.size, (0, 0, 0, 0))
        ImageDraw.Draw(art_bg).rounded_rectangle(
            [cx - tw_art / 2 - pad_ax, y_cur - pad_ay, cx + tw_art / 2 + pad_ax, y_cur + art_sz + pad_ay],
            radius=max(10, art_sz // 2),
            fill=(8, 12, 26, 190),
            outline=(*glow_primary, 210),
            width=max(2, cover.width // 360),
        )
        cover.alpha_composite(art_bg)
        ad = ImageDraw.Draw(cover)
        ad.text((cx + 2, y_cur + 2), art_txt, font=art_f, anchor="mt", fill=(0, 0, 0, 220))
        ad.text((cx, y_cur), art_txt, font=art_f, anchor="mt", fill=(255, 255, 255, 255))
        bar_y = y_cur + art_sz + pad_ay + 6
        bar_w = min(int(max_width * 0.72), max(100, int(tw_art * 1.2)))
        _draw_rainbow_bar(cover, cx, bar_y, bar_w, max(4, cover.width // 200))
        y_cur = bar_y + max(12, int(art_sz * 0.55))

    # Mehrstufiger 3D-Gradient + dicke dunkle Kontur + Neon-Aura (wie YouTube-/Streaming-Pro-Cover)
    line_list = lines.splitlines() or [title]
    line_step = size + spacing

    def _draw_lines(draw_obj, ox: float, oy: float, **kw) -> None:
        for idx, ln in enumerate(line_list):
            draw_obj.text((ox, oy + idx * line_step), ln, font=font, anchor="mt", **kw)

    # 1) Äußerer Dual-Color Neon-Glow
    g1 = Image.new("RGBA", cover.size, (0, 0, 0, 0))
    _draw_lines(ImageDraw.Draw(g1), cx, y_cur, fill=(*glow_primary, 245))
    g2 = Image.new("RGBA", cover.size, (0, 0, 0, 0))
    _draw_lines(ImageDraw.Draw(g2), cx + 4, y_cur + 4, fill=(*glow_secondary, 220))
    cover.alpha_composite(g1.filter(ImageFilter.GaussianBlur(radius=max(12, size // 5))))
    cover.alpha_composite(g2.filter(ImageFilter.GaussianBlur(radius=max(6, size // 10))))

    # 2) Kräftige dunkle 3D-Kontur + harter Tiefen-Schatten für maximale Lesbarkeit
    outline_w = max(3, size // 18)
    shadow_off = max(4, size // 18)
    draw = ImageDraw.Draw(cover)
    _draw_lines(draw, cx + shadow_off, y_cur + shadow_off, fill=(4, 6, 16, 235), stroke_width=outline_w, stroke_fill=(4, 6, 16, 235))
    _draw_lines(draw, cx, y_cur, fill=(10, 14, 28, 255), stroke_width=outline_w, stroke_fill=(10, 14, 28, 255))

    # 3) Leuchtender Farbverlauf (Weiß-Cyan → Akzentfarbe) direkt IN den Buchstaben
    mask_img = Image.new("L", cover.size, 0)
    _draw_lines(ImageDraw.Draw(mask_img), cx, y_cur, fill=255)
    grad_img = Image.new("RGBA", cover.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad_img)
    y0_g = max(0, int(y_cur - size * 0.2))
    y1_g = min(cover.height, int(y_cur + len(line_list) * line_step + size * 0.2))
    c_top = (255, 255, 255)
    c_mid = tuple(int(255 * 0.45 + glow_primary[i] * 0.55) for i in range(3))
    c_bot = tuple(int(255 * 0.25 + glow_secondary[i] * 0.75) for i in range(3))
    span = max(1, y1_g - y0_g)
    for yy in range(y0_g, y1_g):
        t = (yy - y0_g) / span
        if t < 0.45:
            f = t / 0.45
            col = tuple(int(c_top[i] + (c_mid[i] - c_top[i]) * f) for i in range(3))
        else:
            f = (t - 0.45) / 0.55
            col = tuple(int(c_mid[i] + (c_bot[i] - c_mid[i]) * f) for i in range(3))
        gd.line([(0, yy), (cover.width, yy)], fill=(*col, 255))
    grad_img.putalpha(mask_img)
    cover.alpha_composite(grad_img)

    if subtitle.strip():
        sub_y = y_cur + title_block_h + max(8, size // 6)
        sub_sz = max(14, round(size * 0.30))
        sub_f = font_sans(sub_sz)
        sub_txt = subtitle.strip()
        tw = int(tmp_draw.textlength(sub_txt, font=sub_f))
        pad_x, pad_y = max(16, sub_sz // 2), max(7, sub_sz // 4)
        pill = Image.new("RGBA", cover.size, (0, 0, 0, 0))
        pd = ImageDraw.Draw(pill)
        pd.rounded_rectangle(
            [cx - tw / 2 - pad_x, sub_y - pad_y, cx + tw / 2 + pad_x, sub_y + sub_sz + pad_y],
            radius=max(10, sub_sz // 2),
            fill=(10, 15, 32, 210),
            outline=(*glow_secondary, 240),
            width=max(2, cover.width // 320),
        )
        cover.alpha_composite(pill)
        ImageDraw.Draw(cover).text((cx, sub_y), sub_txt, font=sub_f, anchor="mt", fill=(255, 255, 255, 255))


def _palette_for_mood(text: str) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    low = text.lower()
    if any(k in low for k in ("synth", "80s", "neon", "cyber", "techno", "dance", "edm")):
        return (26, 14, 58), (112, 24, 118), (64, 212, 255)
    if any(k in low for k in ("acoustic", "piano", "ballad", "folk", "country", "warm", "soul")):
        return (44, 22, 18), (138, 66, 36), (255, 198, 120)
    if any(k in low for k in ("rock", "metal", "dark", "trap", "hip hop", "rap")):
        return (18, 18, 24), (72, 24, 34), (255, 108, 88)
    if any(k in low for k in ("jazz", "lo-fi", "chill", "ambient", "dreamy")):
        return (16, 36, 48), (42, 86, 98), (168, 232, 214)
    return (24, 20, 52), (48, 78, 134), (169, 223, 255)


def render_fallback_cover(
    title: str = "",
    subtitle: str = "SAL AI",
    reference_bytes: bytes | None = None,
    size: int = 1024,
) -> bytes:
    """Erzeugt ein modernes, stimmungsvolles Thumbnail-Cover (PNG) passend zu Genre/Stimmung."""
    size = max(256, min(int(size), 2048))
    c_top, c_bot, c_acc = _palette_for_mood(f"{title} {subtitle}")
    canvas = Image.new("RGBA", (size, size), (*c_top, 255))
    draw = ImageDraw.Draw(canvas)

    # Diagonal-inspirierter Farbverlauf
    for y in range(size):
        ratio = y / max(1, size - 1)
        r = int(c_top[0] + (c_bot[0] - c_top[0]) * ratio)
        g = int(c_top[1] + (c_bot[1] - c_top[1]) * ratio)
        b = int(c_top[2] + (c_bot[2] - c_top[2]) * ratio)
        draw.line([(0, y), (size, y)], fill=(r, g, b, 255))

    # Optionales Referenzbild als klar erkennbares, kinoreifes Hintergrundmotiv
    if reference_bytes:
        try:
            ref = load_image(reference_bytes)
            ref = ImageOps.fit(ref, (size, size), method=Image.Resampling.LANCZOS)
            ref = ref.filter(ImageFilter.GaussianBlur(radius=max(1, size // 260)))
            canvas = Image.alpha_composite(canvas, ref)
            overlay = Image.new("RGBA", (size, size), (c_top[0], c_top[1], c_top[2], 78))
            canvas = Image.alpha_composite(canvas, overlay)
        except Exception:  # noqa: BLE001
            pass
    else:
        # Weicher Licht-Glow + dezente Vinyl-/Klangwellen-Ringe für starke Thumbnail-Wirkung
        glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        cx, cy = int(size * 0.5), int(size * 0.56)
        for radius, alpha in ((int(size * 0.42), 55), (int(size * 0.28), 75), (int(size * 0.16), 95)):
            gd.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=(*c_acc, alpha))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=max(16, size // 14)))
        canvas = Image.alpha_composite(canvas, glow)

        ring_layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        rd = ImageDraw.Draw(ring_layer)
        for frac in (0.18, 0.27, 0.36):
            rad = int(size * frac)
            rd.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(255, 255, 255, 42), width=max(2, size // 320))
        canvas = Image.alpha_composite(canvas, ring_layer)

    # Unterer Verlauf für Genre/Untertitel
    bot_h = max(24, int(size * 0.22))
    bot_scrim = Image.new("RGBA", (size, bot_h), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bot_scrim)
    for y in range(bot_h):
        alpha = int(165 * ((y / max(1, bot_h - 1)) ** 1.5))
        bd.line([(0, y), (size, y)], fill=(8, 10, 18, alpha))
    canvas.alpha_composite(bot_scrim, (0, size - bot_h))

    draw = ImageDraw.Draw(canvas)
    pad = max(18, size // 28)
    draw.rectangle([pad, pad, size - pad, size - pad], outline=(255, 255, 255, 55), width=max(2, size // 320))

    if subtitle:
        font_file = find_title_font()
        sub_size = max(14, size // 32)
        sub_font = ImageFont.truetype(font_file, sub_size) if font_file else ImageFont.load_default(size=sub_size)
        draw.text(
            (size / 2, size - pad * 1.65),
            subtitle[:44].upper(),
            font=sub_font,
            anchor="mb",
            fill=(*c_acc, 235),
        )

    if title:
        draw_title(canvas, title)

    output = BytesIO()
    canvas.save(output, "PNG")
    return output.getvalue()


def compose(
    background: bytes,
    title: str,
    artist_logo: Image.Image | None,
    label_logo: Image.Image | None,
    artist: str = "",
    subtitle: str = "",
    style_key: str = "overlay_neon_script",
    text_color: str = "",
    accent_color: str = "",
    text_position: str = "bottom",
) -> bytes:
    cover = load_image(background, ("PNG",))
    if title:
        draw_title(
            cover,
            title,
            artist=artist,
            subtitle=subtitle,
            style_key=style_key,
            text_color=text_color,
            accent_color=accent_color,
            text_position=text_position,
        )
    margin = max(1, round(cover.width * 0.045))
    for logo, align_right in ((artist_logo, False), (label_logo, True)):
        if logo is None:
            continue
        logo.thumbnail((max(1, round(cover.width * 0.21)), max(1, round(cover.height * 0.13))))
        x = cover.width - margin - logo.width if align_right else margin
        cover.alpha_composite(logo, (x, cover.height - margin - logo.height))
    output = BytesIO()
    cover.save(output, "PNG")
    return output.getvalue()
