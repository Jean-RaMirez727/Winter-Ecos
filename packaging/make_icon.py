"""Genera el ícono de Winter Ecos: copo de nieve oscuro + nota musical sobre placa clara.

Uso:  python packaging/make_icon.py
Requiere: pip install cairocffi pillow

Cada tamaño se dibuja por separado (no se reduce el de 256 px): a 16-24 px el copo pierde
las ramas secundarias y los trazos engordan, para que siga siendo reconocible.
"""
import io
import math
from pathlib import Path

import cairocffi as cairo
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
PLATE = (0.902, 0.957, 0.984)          # #E6F4FB escarcha (placa clara)
OUTLINE = (0.220, 0.741, 0.973)        # #38BDF8 glaciar (contorno de contraste)
FLAKE = (0.039, 0.078, 0.125)          # #0A1420 noche polar (copo oscuro)
NOTE = (0.012, 0.412, 0.631)           # #0369A1 azul profundo (nota, contrasta con placa y copo)


def draw(size: int) -> Image.Image:
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)
    s = size
    small = size <= 24

    # ---- placa clara con esquinas apenas redondeadas (estilo recto y técnico) + contorno
    inset = max(0.5, s * 0.02)
    radius = s * (0.14 if small else 0.10)
    w = s - 2 * inset
    ctx.new_sub_path()
    for cx, cy, a0 in ((inset + w - radius, inset + radius, -90), (inset + w - radius, inset + w - radius, 0),
                       (inset + radius, inset + w - radius, 90), (inset + radius, inset + radius, 180)):
        ctx.arc(cx, cy, radius, math.radians(a0), math.radians(a0 + 90))
    ctx.close_path()
    ctx.set_source_rgb(*PLATE)
    ctx.fill_preserve()
    ctx.set_source_rgb(*OUTLINE)
    ctx.set_line_width(max(1.0, s * 0.022))
    ctx.stroke()

    # ---- copo de nieve: 6 brazos con ramas en "V"
    cx, cy = s * 0.41, s * 0.43               # algo arriba-izquierda: deja sitio a la nota
    arm = s * (0.29 if small else 0.30)
    ctx.set_source_rgb(*FLAKE)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    ctx.set_line_width(s * (0.085 if small else 0.052))
    branches = [(0.55, 0.34)] if small else [(0.42, 0.26), (0.70, 0.20)]   # (posición, largo)
    for k in range(6):
        ang = math.radians(90 + k * 60)
        dx, dy = math.cos(ang), -math.sin(ang)
        ctx.move_to(cx, cy)
        ctx.line_to(cx + dx * arm, cy + dy * arm)
        for pos, length in branches:
            bx, by = cx + dx * arm * pos, cy + dy * arm * pos
            for side in (-1, 1):
                b = ang + side * math.radians(45)
                ctx.move_to(bx, by)
                ctx.line_to(bx + math.cos(b) * arm * length, by - math.sin(b) * arm * length)
    ctx.stroke()
    if not small:                                # centro hexagonal hueco
        ctx.set_line_width(s * 0.03)
        hex_r = s * 0.06
        for k in range(7):
            a = math.radians(90 + k * 60)
            (ctx.move_to if k == 0 else ctx.line_to)(cx + math.cos(a) * hex_r, cy - math.sin(a) * hex_r)
        ctx.stroke()

    # ---- nota musical (corchea) abajo a la derecha, con halo del color de la placa
    def note_path():
        head_x, head_y = s * 0.67, s * 0.78
        rx, ry = (s * 0.13, s * 0.10) if small else (s * 0.105, s * 0.078)
        ctx.save()
        ctx.translate(head_x, head_y)
        ctx.rotate(math.radians(-22))
        ctx.scale(rx, ry)
        ctx.arc(0, 0, 1, 0, 2 * math.pi)
        ctx.restore()
        stem_x = head_x + rx * 0.86
        stem_top = s * 0.40
        stem_w = s * (0.075 if small else 0.052)
        ctx.rectangle(stem_x - stem_w, stem_top, stem_w, head_y - stem_top - ry * 0.2)
        # bandera de la corchea
        ctx.move_to(stem_x - stem_w * 0.5, stem_top)
        ctx.curve_to(stem_x + s * 0.02, stem_top + s * 0.08, stem_x + s * 0.17, stem_top + s * 0.10,
                     stem_x + s * 0.11, stem_top + s * 0.27)
        ctx.curve_to(stem_x + s * 0.12, stem_top + s * 0.16, stem_x + s * 0.03, stem_top + s * 0.14,
                     stem_x - stem_w * 0.5, stem_top + s * 0.12)
        ctx.close_path()

    note_path()                                  # halo: separa la nota del copo
    ctx.set_source_rgb(*PLATE)
    ctx.set_line_width(s * (0.10 if small else 0.075))
    ctx.stroke()
    note_path()
    ctx.set_source_rgb(*NOTE)
    ctx.fill()

    buffer = io.BytesIO()
    surface.write_to_png(buffer)
    return Image.open(io.BytesIO(buffer.getvalue())).convert("RGBA")


def main() -> None:
    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    images = {n: draw(n) for n in ico_sizes + [180, 192, 512]}
    assets = ROOT / "static" / "assets"
    # .ico multirresolución: el ejecutable y el instalador
    images[256].save(ROOT / "packaging" / "winter-ecos.ico", sizes=[(n, n) for n in ico_sizes],
                     append_images=[images[n] for n in ico_sizes[:-1]])
    # favicon de la web (.ico para navegadores antiguos + PNG) y artes para Media Session
    images[32].save(assets / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)],
                    append_images=[images[16], images[48]])
    images[32].save(assets / "favicon.png")
    images[180].save(assets / "apple-touch-icon.png")
    images[192].save(assets / "icon-192.png")
    images[512].save(assets / "icon-512.png")
    # hoja de muestra para revisar todos los tamaños de un vistazo
    sheet = Image.new("RGBA", (sum(ico_sizes) + 10 * len(ico_sizes) + 10, 276), (10, 20, 32, 255))
    x = 10
    for n in ico_sizes:
        sheet.alpha_composite(images[n], (x, 266 - n))
        x += n + 10
    sheet.save(ROOT / "packaging" / "icon-preview.png")
    print("Íconos generados:", ", ".join(f"{n}px" for n in ico_sizes))


if __name__ == "__main__":
    main()
