"""Pitch book (cualquier mes): redibuja la torta 30/30/40 de la slide 7 y agrega el logo de MFS a la slide 11.

Uso: python scripts/cierre_reportes/patch_pb_slide7_torta_y_mfs.py "<ruta al pitch book .pptx>" "<ruta al factsheet .pptx del mismo mes>"

- Slide 7: la torta eran 3 PNG pegados (ids 17/18/19) dibujados ~25/25/50. Se reemplazan por 3 freeforms
  con los angulos reales: Alternativos 30% (0-108 grados, sentido horario desde las 12), Renta Fija 40% (108-252),
  Renta Variable 30% (252-360). Centro (4.596M, 2.600M) EMU, radio 1.315M. Separadores = linea del color del fondo.
  Los conectores y los textos de las etiquetas se dejan donde estaban (siguen tocando su gajo).
- Slide 11: logo de MFS (de la slide 2 del factsheet, shape 35, sin el fondo blanco) y re-espaciado parejo
  de los logos (iShares, MFS, Janus, Neuberger Berman, Thornburg) hasta el logo de Pampa.
Idempotente: si la slide 7 ya no tiene los PNG (ids 17-19) o la 11 ya tiene 'MFS', no hace nada en esa parte.
"""
import io, math, sys
from lxml import etree
from PIL import Image
import numpy as np
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Pt, Emu

PB, FS = sys.argv[1], sys.argv[2]
CX, CY, R = 4596000, 2600000, 1315000
COL = {"alts": RGBColor(0x47, 0x57, 0x64), "rf": RGBColor(0x01, 0x14, 0x28), "rv": RGBColor(0x6F, 0x63, 0x62)}
GAP = RGBColor(0xF3, 0xEF, 0xE5)
# (clave, %, id de la etiqueta de texto) en sentido horario desde las 12
WEDGES = [("alts", 30, 21), ("rf", 40, 20), ("rv", 30, 22)]

def pt(a):
    a = math.radians(a)
    return CX + R * math.sin(a), CY - R * math.cos(a)

prs = Presentation(PB)
s7 = prs.slides[6]
by = {sh.shape_id: sh for sh in s7.shapes}
if 17 in by and by[17].shape_type == 13:
    tree = s7.shapes._spTree
    pos = list(tree).index(by[17]._element)
    for i in (17, 18, 19):
        tree.remove(by[i]._element)
    cum = 0.0
    new_els = []
    for key, pct, lid in WEDGES:
        a0, a1 = cum * 3.6, (cum + pct) * 3.6
        cum += pct
        n = max(2, int((a1 - a0) / 0.5) + 1)
        pts = [(CX, CY)] + [pt(a0 + (a1 - a0) * k / n) for k in range(n + 1)]
        fb = s7.shapes.build_freeform(int(pts[0][0]), int(pts[0][1]), scale=1.0)
        fb.add_line_segments([(int(x), int(y)) for x, y in pts[1:]], close=True)
        shp = fb.convert_to_shape()
        shp.name = f"Torta {key} {pct}%"
        shp.fill.solid(); shp.fill.fore_color.rgb = COL[key]
        shp.line.color.rgb = GAP; shp.line.width = Pt(3.8)
        st = shp._element.find('{http://schemas.openxmlformats.org/presentationml/2006/main}style')
        if st is not None: shp._element.remove(st)          # sin sombra/efectos del tema
        tree.remove(shp._element); new_els.append(shp._element)
        # etiqueta (texto "30%"/"40%") al centro del gajo
        mid = math.radians((a0 + a1) / 2)
        lab = by[lid]
        lab.left = int(CX + 0.62 * R * math.sin(mid) - lab.width / 2)
        lab.top = int(CY - 0.62 * R * math.cos(mid) - lab.height / 2)
    for k, el in enumerate(new_els):
        tree.insert(pos + k, el)
    print("slide 7: torta redibujada 30/40/30")
else:
    print("slide 7: sin PNG de gajos (ya redibujada?) -> sin cambios")

# ---------- slide 11: MFS ----------
s11 = prs.slides[10]
if any("MFS" in sh.name for sh in s11.shapes):
    print("slide 11: ya tiene MFS")
else:
    fs = Presentation(FS)
    src = [sh for sh in fs.slides[1].shapes if sh.shape_id == 35][0]
    img = Image.open(io.BytesIO(src.image.blob)).convert("RGB")
    arr = np.asarray(img).astype(float)
    alpha = np.clip((250 - arr.min(axis=2)) / (250 - 215), 0, 1)
    rgba = np.dstack([arr, alpha * 255]).astype("uint8")
    buf = io.BytesIO(); Image.fromarray(rgba, "RGBA").save(buf, "PNG"); buf.seek(0)
    H = 330000; W = int(H * img.size[0] / img.size[1])
    mfs = s11.shapes.add_picture(buf, 0, 0, width=W, height=H)
    mfs.name = "Logo MFS"
    mfs.top = int(4480000 - H / 2)
    pics = {sh.shape_id: sh for sh in s11.shapes if sh.shape_type == 13}
    order = [pics[16], mfs, pics[17], pics[20], pics[19]]        # iShares, MFS, Janus, NB, Thornburg
    pampa_left = min(sh.left for sh in s11.shapes if sh.shape_type == 13 and sh.left > 7000000 and sh.top > 4000000)
    x0 = order[0].left
    gap = (pampa_left - x0 - sum(sh.width for sh in order)) / len(order)
    x = x0
    for sh in order:
        sh.left = int(x); x += sh.width + gap
    print(f"slide 11: MFS agregado ({W}x{H} EMU), gap entre logos {int(gap)} EMU")
prs.save(PB)
