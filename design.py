"""Disegno per il laser: sagoma di taglio vettoriale + incisione, esportati in SVG (misure in mm).

Il file SVG si apre in LightBurn / xTool Creative Space / Inkscape:
  - linea ROSSA  = taglio (vettoriale)
  - linea BLU    = solo riferimento del pezzo grezzo (ardesia, metallo: NON tagliare)
  - immagine NERA = incisione raster, già in scala e in posizione
"""
import base64
import io
import math

from PIL import Image, ImageDraw, ImageOps

PX_PER_MM = 10  # 254 dpi per l'incisione
CUT_MATERIALS = {"betulla", "noce", "mdf", "pioppo", "pelle"}
SHAPES = {"rect", "circle", "hexagon", "arch"}
ASPECTS = {"1:1": 1, "4:3": 4 / 3, "3:4": 3 / 4, "3:2": 1.5, "2:3": 2 / 3, "16:9": 16 / 9, "9:16": 9 / 16,
           "5:4": 1.25, "4:5": 0.8, "21:9": 21 / 9}


def normalize(d, max_mm):
    """Rende il design coerente e producibile (misure, forma, foro)."""
    d = dict(d)
    d["shape"] = d.get("shape") if d.get("shape") in SHAPES else "rect"
    w = float(d.get("width_mm") or 60)
    h = float(d.get("height_mm") or w)
    w, h = min(max(w, 20), max_mm), min(max(h, 20), max_mm)
    if d["shape"] == "circle":
        h = w = min(w, h)
    if d["shape"] == "hexagon":  # esagono con lati piatti in alto/basso
        h = round(w * math.sqrt(3) / 2, 1)
    d["width_mm"], d["height_mm"] = round(w, 1), round(h, 1)
    d["corner_mm"] = min(float(d.get("corner_mm") or 0), min(w, h) / 2)
    d["hole_mm"] = float(d.get("hole_mm") or 0)
    if d["hole_mm"]:
        d["hole_mm"] = min(max(d["hole_mm"], 3), min(w, h) / 4)
    d["material"] = (d.get("material") or "betulla").lower()
    d["cut"] = d["material"] in CUT_MATERIALS
    d["thickness_mm"] = float(d.get("thickness_mm") or 3)
    d["engrave_text"] = (d.get("engrave_text") or "").strip()[:24]
    return d


# ---------------------------------------------------------------- geometria
def _outline_points(d):
    """Contorno come lista di punti (mm); None per rect/circle che hanno primitive SVG."""
    w, h = d["width_mm"], d["height_mm"]
    if d["shape"] == "hexagon":
        r = w / 2
        return [(w / 2 + r * math.cos(math.radians(a)), h / 2 + r * math.sin(math.radians(a)))
                for a in range(0, 360, 60)]
    if d["shape"] == "arch":  # rettangolo con la parte alta a semicerchio
        r = w / 2
        pts = [(0, h), (0, r)]
        pts += [(r - r * math.cos(math.radians(a)), r - r * math.sin(math.radians(a))) for a in range(0, 181, 5)]
        pts += [(w, h)]
        return pts
    return None


def _hole_center(d):
    w, h, hd = d["width_mm"], d["height_mm"], d["hole_mm"]
    if w > h * 1.4:  # pezzi orizzontali: foro a sinistra
        return (hd * 1.2 + hd / 2, h / 2)
    return (w / 2, hd * 1.2 + hd / 2)


def _art_box(d):
    """Area sicura per l'incisione (x, y, w, h in mm)."""
    w, h = d["width_mm"], d["height_mm"]
    m = min(w, h) * 0.1
    if d["shape"] == "circle":
        side = w * 0.68
        x, y, bw, bh = (w - side) / 2, (h - side) / 2, side, side
    elif d["shape"] == "hexagon":
        x, y, bw, bh = w * 0.2, h * 0.12, w * 0.6, h * 0.76
    elif d["shape"] == "arch":
        x, y, bw, bh = m, w * 0.25, w - 2 * m, h - w * 0.25 - m
    else:
        c = d["corner_mm"] * 0.3
        x, y, bw, bh = m + c, m + c, w - 2 * (m + c), h - 2 * (m + c)
    if d["hole_mm"]:
        hx, hy = _hole_center(d)
        clear = hd_end = 0
        if w > h * 1.4:
            hd_end = hx + d["hole_mm"] / 2 + m * 0.6
            bw, x = x + bw - max(x, hd_end), max(x, hd_end)
        else:
            clear = hy + d["hole_mm"] / 2 + m * 0.6
            bh, y = y + bh - max(y, clear), max(y, clear)
    return x, y, bw, bh


def _mask(d, scale):
    W, H = round(d["width_mm"] * scale), round(d["height_mm"] * scale)
    im = Image.new("L", (W, H), 0)
    dr = ImageDraw.Draw(im)
    pts = _outline_points(d)
    if pts:
        dr.polygon([(x * scale, y * scale) for x, y in pts], fill=255)
    elif d["shape"] == "circle":
        dr.ellipse((0, 0, W - 1, H - 1), fill=255)
    else:
        dr.rounded_rectangle((0, 0, W - 1, H - 1), radius=d["corner_mm"] * scale, fill=255)
    if d["hole_mm"]:
        hx, hy = _hole_center(d)
        r = d["hole_mm"] / 2 * scale
        dr.ellipse((hx * scale - r, hy * scale - r, hx * scale + r, hy * scale + r), fill=0)
    return im


# ---------------------------------------------------------------- incisione
def art_aspect(d):
    _, _, bw, bh = _art_box(d)
    return min(ASPECTS, key=lambda k: abs(math.log(ASPECTS[k] / (bw / bh))))


def art_prompt(d):
    txt = (f' The design includes the text "{d["engrave_text"]}" in clean bold lettering, spelled exactly like that.'
           if d["engrave_text"] else " The design contains no text or letters at all.")
    return ("Black and white laser engraving stencil artwork: " + d["motif"] + "." + txt +
            " Pure solid black shapes and bold lines on a pure white background. No gray, no shading, no gradients, "
            f"no hatching thinner than 0.5 mm at {d['width_mm']:.0f} mm wide, no border, no frame, no background "
            "pattern, nothing touching the edges. Flat vector-style graphic, centered, with generous white margin.")


def fit_art(d, raw):
    """Porta l'immagine dell'AI a bianco/nero puro, la ritaglia e la mette nell'area sicura."""
    g = ImageOps.grayscale(raw)
    bw = g.point(lambda v: 0 if v < 128 else 255, "L")
    bbox = ImageOps.invert(bw).getbbox()
    if bbox:
        bw = bw.crop(bbox)
    x, y, bwmm, bhmm = _art_box(d)
    s = PX_PER_MM
    k = min(bwmm * s / bw.width, bhmm * s / bw.height)
    bw = bw.resize((max(1, round(bw.width * k)), max(1, round(bw.height * k))), Image.LANCZOS)
    bw = bw.point(lambda v: 0 if v < 128 else 255, "L")
    canvas = Image.new("L", (round(d["width_mm"] * s), round(d["height_mm"] * s)), 255)
    canvas.paste(bw, (round(x * s + (bwmm * s - bw.width) / 2), round(y * s + (bhmm * s - bw.height) / 2)))
    # niente incisione fuori dal pezzo o nel foro
    canvas.paste(255, mask=ImageOps.invert(_mask(d, s)))
    return canvas.convert("1")


# ---------------------------------------------------------------- export
def svg(d, art):
    w, h = d["width_mm"], d["height_mm"]
    color = "#ff0000" if d["cut"] else "#0000ff"
    st = f'fill="none" stroke="{color}" stroke-width="0.1"'
    pts = _outline_points(d)
    if pts:
        path = "M" + " L".join(f"{x:.3f},{y:.3f}" for x, y in pts) + " Z"
        outline = f'<path d="{path}" {st}/>'
    elif d["shape"] == "circle":
        outline = f'<circle cx="{w / 2}" cy="{h / 2}" r="{w / 2}" {st}/>'
    else:
        outline = f'<rect x="0" y="0" width="{w}" height="{h}" rx="{d["corner_mm"]}" {st}/>'
    hole = ""
    if d["hole_mm"]:
        hx, hy = _hole_center(d)
        hole = f'<circle cx="{hx:.3f}" cy="{hy:.3f}" r="{d["hole_mm"] / 2:.3f}" {st}/>'
    buf = io.BytesIO()
    art.save(buf, "PNG", dpi=(PX_PER_MM * 25.4, PX_PER_MM * 25.4))
    b64 = base64.b64encode(buf.getvalue()).decode()
    note = "Taglio: linea rossa" if d["cut"] else "Pezzo grezzo (solo riferimento, NON tagliare): linea blu"
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<!-- BeamCut | {d.get("title", "")} | {d["material"]} {d["thickness_mm"]} mm | {w} x {h} mm | {note}; incisione: immagine nera -->
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
     width="{w}mm" height="{h}mm" viewBox="0 0 {w} {h}">
  <g id="incisione"><image x="0" y="0" width="{w}" height="{h}" preserveAspectRatio="none"
     xlink:href="data:image/png;base64,{b64}" href="data:image/png;base64,{b64}"/></g>
  <g id="{"taglio" if d["cut"] else "riferimento"}">{outline}{hole}</g>
</svg>
'''


def preview(d, art, scale=8):
    """Anteprima PNG del disegno: incisione nera, contorno rosso/blu."""
    pad = 20
    W, H = round(d["width_mm"] * scale), round(d["height_mm"] * scale)
    im = Image.new("RGB", (W + 2 * pad, H + 2 * pad), "white")
    a = art.convert("L").resize((W, H), Image.LANCZOS)
    im.paste((20, 20, 20), (pad, pad), mask=ImageOps.invert(a))
    edge = _mask(d, scale)
    from PIL import ImageFilter
    line = Image.eval(edge, lambda v: v).filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v > 40 else 0)
    line = line.filter(ImageFilter.MaxFilter(3))
    im.paste((220, 0, 0) if d["cut"] else (0, 60, 220), (pad, pad), mask=line)
    return im
