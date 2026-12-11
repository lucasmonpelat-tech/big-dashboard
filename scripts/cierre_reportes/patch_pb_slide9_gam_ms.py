"""Pitch book (cualquier mes): agrega los logos de GAM y Morgan Stanley a la slide 9 (Renta fija) y re-espacia todos.

Uso: python scripts/cierre_reportes/patch_pb_slide9_gam_ms.py "<ruta al pitch book .pptx>"
Pedido de Fer (Nov-2026): "Slide de Renta fija, agregar los fondos nuevos (GAM, Morgan Stanley EM)".
Logos en scripts/cierre_reportes/assets/ (PNG con fondo transparente, sacados de los factsheets de esos fondos en Research Fondos).
Los 6 logos (Man, Tenac, Schroders, PIMCO, GAM, Morgan Stanley) quedan a la misma altura central, con el mismo espacio entre ellos
y hasta el logo de Pampa (que no se mueve). Idempotente: si ya existe 'Logo GAM' no hace nada.
"""
import sys, os
from PIL import Image
from pptx import Presentation
from pptx.util import Emu

PB = sys.argv[1]
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
prs = Presentation(PB)
s = prs.slides[8]
if any(sh.name == "Logo GAM" for sh in s.shapes):
    print("slide 9: ya tiene GAM/Morgan Stanley"); sys.exit(0)
pics = [sh for sh in s.shapes if sh.shape_type == 13]
existing = [sh for sh in pics if sh.shape_id in (16, 17, 18, 19)]           # Man, Tenac, Schroders, PIMCO
pampa_left = min(sh.left for sh in pics if sh.left > 6900000 and sh.top > 4300000)
cy = sum(sh.top + sh.height / 2 for sh in existing) / len(existing)

def add(png, name, height):
    w, h = Image.open(png).size
    return s.shapes.add_picture(png, 0, 0, width=int(height * w / h), height=int(height)), name

gam, _ = add(os.path.join(ASSETS, "logo_gam.png"), "Logo GAM", 460000); gam.name = "Logo GAM"
ms, _ = add(os.path.join(ASSETS, "logo_morgan_stanley.png"), "Logo Morgan Stanley", 300000); ms.name = "Logo Morgan Stanley"
order = existing + [gam, ms]
x0 = existing[0].left
GAP_MIN = 200000
sc = (pampa_left - x0 - len(order) * GAP_MIN) / sum(sh.width for sh in order)
sc = min(sc, 1.0)
for sh in order:
    sh.width, sh.height = int(sh.width * sc), int(sh.height * sc)
gap = (pampa_left - x0 - sum(sh.width for sh in order)) / len(order)
x = x0
for sh in order:
    sh.left = int(x); sh.top = int(cy - sh.height / 2); x += sh.width + gap
prs.save(PB)
print(f"slide 9: GAM y Morgan Stanley agregados; escala {sc:.2f}, espacio {int(gap)} EMU")
