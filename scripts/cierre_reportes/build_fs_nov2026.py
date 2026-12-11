"""Factsheet BIG de Noviembre-2026: copia el de Octubre y reescribe por shape_id.
Fuentes: Maximus (11.factsheet-strategy-16928 / 11.strategy-16928, cierre 30-Nov) para rentabilidades,
riesgo, calidad crediticia, sectores y P/E; y nuestros datos (canonical 2026-12-01 = cierre 30-Nov) para
pesos, monedas y alternativos.  Correr desde big-dashboard/:  python scripts/cierre_reportes/build_fs_nov2026.py
Despues: redraw_pie_regional.py (torta regional) y verificar_reportes.bat Noviembre."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import *
from moneda_exposure import run_raw
from pptx import Presentation
from pptx.chart.data import CategoryChartData

ROOT = r"C:/Users/lmonp/OneDrive/Desktop/Code/big-dashboard/"
BASE = r"C:/Users/lmonp/Dropbox/Banca Privada (1)/AMC PAMPA CAPITAL/BIG Factsheets/2026/"
SRC = BASE + "Pampa Capital AM - Factsheet Octubre26.pptx"
OUT = BASE + "Pampa Capital AM - Factsheet Noviembre26.pptx"
MXS = r"C:/Users/lmonp/Dropbox/Maximus BIG/2026/PPT & Facsheets Maximus/11.strategy-16928.pptx"
FOLDER = "2026-12-01"          # el cierre del 30-Nov vive en la carpeta D+1 (precios del 30-Nov)

# ---------------- datos Maximus Noviembre (cierre 30-Nov) ----------------
RENT = {  # id de shape: (BIG, ACWI 40/60 AGG)   [1M, 3M, 6M, YTD, 1A, 3A, 5A, Inicio]
    7: (-1.80, -0.76), 9: (-3.51, -1.89), 17: (-1.50, -1.39), 19: (0.46, 3.77),
    21: (0.67, 4.05), 11: (9.24, 9.52), 13: (5.73, 4.52), 15: (8.17, 6.22)}
MES_NOV, ANIO_YTD = -1.80, 0.46
# riesgo [Ret3, Ret5, Vol3, Vol5, MaxDD3, MaxDD5] ; Sharpe [3a, 5a]
BIG = [9.24, 5.73, 5.48, 7.26, -3.51, -13.48]; BM = [9.52, 4.52, 6.45, 7.25, -6.53, -18.46]
SH_BIG = [0.90, 0.25]; SH_BM = [0.81, 0.08]
PE_BIG, PB_BIG, PS_BIG = 21.80, 3.47, 2.30
PE_BM, PB_BM, PS_BM = 24.04, 3.79, 2.41
CQ_BIG = {"AAA": 10.06, "AA": 33.37, "A": 4.78, "BBB": 21.54, "BB": 10.18, "B": 4.38, "CCC": 6.13, "NR": 9.55}
IG, HY = 79, 21        # IG incluye NR (convencion vigente): 79,30 / 20,69
FI_YTW, FI_DUR, FI_VENC = 8.00, 4.64, 8.04   # data/fi_breakdown_latest.json (YTW y venc. Maximus, duracion propia)
SEC = {"Tech": 24.28, "Ind": 14.18, "Fin": 13.24, "Util": 3.70, "Energy": 3.93, "CC": 12.59, "Health": 9.66,
       "Comm": 7.62, "BM": 4.43, "CD": 5.28, "RE": 1.10}
REG_PIE = [62.42, 11.86, 6.06, 6.03, 4.21, 9.42]   # N.Am, Europe dev, LatAm, UK, Japan, Otros (resto)

log = []
fs = Presentation(SRC); s1, s2, s3 = fs.slides[0], fs.slides[1], fs.slides[2]
for s in (s1, s2, s3):
    log.append(("Octubre->Noviembre", rep_slide(s, "Octubre 2026", "Noviembre 2026")))

# ---- slide 1: tabla de rentabilidades ----
for i, (a, b) in RENT.items():
    set_shape_pars(find(s1, i), [fmt(a, 1), fmt(b, 1)])
# ---- tabla mensual (fila 2026, col Nov = 11, col Año = 13) ----
t = find(s1, 24).table
row = t.rows[5]
nov, octc = row.cells[11], row.cells[10]
tc_n = nov._tc
new_tx = copy.deepcopy(t.rows[4].cells[11]._tc.find(q('txBody')))      # parrafo de la MISMA columna (2025)
tc_n.replace(tc_n.find(q('txBody')), new_tx)
new_pr = copy.deepcopy(octc._tc.find(q('tcPr')))                       # tcPr de la celda vecina de la MISMA fila
old = tc_n.find(q('tcPr'))
if old is not None: tc_n.replace(old, new_pr)
set_par_text(nov.text_frame._txBody.find(q('p')), fmt(MES_NOV, 1))
set_par_text(row.cells[13].text_frame._txBody.find(q('p')), fmt(ANIO_YTD, 1))

# ---- pesos (invertido, ex cash) ----
h = json.load(open(ROOT + f"data/canonical/{FOLDER}/holdings_returns.json", encoding="utf-8"))
sl = {k: sum(x['mv_usd'] for x in v['holdings'] if x.get('status') == 'OPEN') for k, v in h['sleeves'].items()}
tot = sum(sl.values())
pesos = lrm([sl['equity'] / tot * 100, sl['fixed_income'] / tot * 100, sl['alternatives'] / tot * 100], 1)
log.append(("pesos RV/RF/Alts", pesos))
for i, v in zip((39, 40, 41), pesos): set_shape_pars(find(s1, i), [fmt(v, 1, True), None])

# ---- grafico de riesgo (freeforms) ----
ZERO = 7716774; SC = 41301
def old_vals(shid, zero, scale):
    sh = find(s1, shid); off = sh._element.spPr.find(q('xfrm')).find(q('off')); oy = int(off.get('y')); out = []
    for path in sh._element.spPr.find(q('custGeom')).find(q('pathLst')):
        ys = [oy + int(pt.get('y')) for pt in path.iter(q('pt'))]
        top, bot = min(ys), max(ys)
        out.append((zero - top) / scale if bot == zero else -(bot - zero) / scale)
    return out
def old_ends(sh, vals):
    off = sh._element.spPr.find(q('xfrm')).find(q('off')); oy = int(off.get('y')); out = []
    for path, v in zip(sh._element.spPr.find(q('custGeom')).find(q('pathLst')), vals):
        ys = [int(pt.get('y')) for pt in path.iter(q('pt'))]
        out.append(oy + (min(ys) if v >= 0 else max(ys)))
    return out
def do_bars(shid, vals, ovals, labels, zero, scale, decfmt):
    sh = find(s1, shid); xs = read_bars(sh); oe = old_ends(sh, ovals)
    rects = rewrite_bars(sh, [(a, b, v) for (a, b), v in zip(xs, vals)], zero, scale)
    for (xl, xr, top, bot), v, o, lid in zip(rects, vals, oe, labels):
        new_end = top if v >= 0 else bot
        lab = find(s1, lid); lab.top = lab.top + (new_end - o)
        set_shape_pars(lab, [decfmt(v)])
ob = old_vals(49, ZERO, SC); om = old_vals(50, ZERO, SC)
log.append(("old risk BIG", [round(x, 2) for x in ob])); log.append(("old risk BM", [round(x, 2) for x in om]))
do_bars(49, BIG, ob, [53, 54, 55, 56, 57, 58], ZERO, SC, lambda v: fmt(v, 1, True, True))
do_bars(50, BM, om, [59, 60, 61, 62, 63, 64], ZERO, SC, lambda v: fmt(v, 1, True, True))
Z2 = 8651722; S2 = 1296030
def vfg(shid):
    sh = find(s1, shid); off = sh._element.spPr.find(q('xfrm')).find(q('off')); oy = int(off.get('y')); out = []
    for path in sh._element.spPr.find(q('custGeom')).find(q('pathLst')):
        ys = [oy + int(pt.get('y')) for pt in path.iter(q('pt'))]; out.append((Z2 - min(ys)) / S2)
    return out
sb = vfg(85); sm = vfg(86)
do_bars(85, SH_BIG, sb, [89, 90], Z2, S2, lambda v: fmt(v, 2))
do_bars(86, SH_BM, sm, [91, 92], Z2, S2, lambda v: fmt(v, 2))

# ---- imagen de crecimiento (Maximus strategy deck, slide 12, 'Crecimiento acumulado') ----
mx = Presentation(MXS)
pic = [sh for sh in mx.slides[11].shapes if sh.shape_id == 8][0]
dst = find(s1, 111)
rid = dst._element.blipFill.find(q('blip')).get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
part = s1.part.related_part(rid)
import io
from PIL import Image
buf = io.BytesIO(); Image.open(io.BytesIO(pic.image.blob)).convert("RGBA").save(buf, "PNG")   # el slot es PNG; Maximus manda JPEG
log.append(("imagen crecimiento", pic.image.content_type, "->", part.content_type, f"{len(buf.getvalue())//1024} KB"))
part._blob = buf.getvalue()
# el grafico nuevo de Maximus trae el eje Y pegado a la izquierda y pisa la etiqueta 'Renta Variable' del donut:
# se corre el borde izquierdo 0,2" a la derecha, manteniendo proporcion y el borde derecho/inferior
R_EDGE = dst.left + dst.width; BOT = dst.top + dst.height
new_left = dst.left + int(0.2 * 914400); new_w = R_EDGE - new_left; new_h = int(new_w / (pic.width / pic.height))
dst.left, dst.width, dst.height = new_left, new_w, new_h; dst.top = BOT - new_h

# ---- slide 2 ----
sh = find(s2, 43); rep_shape(sh, "8.1%", fmt(FI_YTW, 1, True)); rep_shape(sh, "4.8", fmt(FI_DUR, 1))
set_shape_pars(find(s2, 44), [fmt(FI_VENC, 1)])
set_shape_pars(find(s2, 45), [fmt(PE_BIG, 1)]); set_shape_pars(find(s2, 46), [fmt(PB_BIG, 1)]); set_shape_pars(find(s2, 47), [fmt(PS_BIG, 1)])
T24 = find(s2, 24).table; T21 = find(s2, 21).table; T25 = find(s2, 25).table
for r, k in zip((2, 3, 4, 5), ("AAA", "AA", "A", "BBB")): table_cell_set(T24.cell(r, 4), fmt(CQ_BIG[k], 1, True))
for r, k in zip((0, 1, 2), ("BB", "B", "CCC")): table_cell_set(T21.cell(r, 1), fmt(CQ_BIG[k], 1, True))
set_shape_pars(find(s2, 22), [f"Investment Grade: {IG}% | High Yield: {HY}%"])
for c, v in zip((1, 2, 3, 4), ("5.4%", "5.8", "8.2", "4.0%")): table_cell_set(T24.cell(0, c), v)  # iShares US Agg 30-Nov
for c, v in zip((7, 8, 9), (PE_BM, PB_BM, PS_BM)): table_cell_set(T24.cell(0, c), fmt(v, 1))
secn = ["Tech", "Ind", "Fin", "Others", "CC", "Health", "Comm", "BM", "CD", "RE"]
secv = lrm([SEC["Tech"], SEC["Ind"], SEC["Fin"], SEC["Util"] + SEC["Energy"], SEC["CC"], SEC["Health"], SEC["Comm"],
            SEC["BM"], SEC["CD"], SEC["RE"]], 1)
sec = dict(zip(secn, secv)); log.append(("sectores", sec))
for r, k in zip((2, 3, 4, 5), ("Tech", "Ind", "Fin", "Others")): table_cell_set(T24.cell(r, 9), fmt(sec[k], 1, True))
for r, k in zip((0, 1, 2), ("CC", "Health", "Comm")): table_cell_set(T25.cell(r, 1), fmt(sec[k], 1, True))
set_shape_pars(find(s2, 28), [fmt(sec["BM"], 1, True)]); set_shape_pars(find(s2, 30), [fmt(sec["CD"], 1, True)]); set_shape_pars(find(s2, 32), [fmt(sec["RE"], 1, True)])
# monedas
mon = run_raw(FOLDER); mv = lrm([mon[k] for k in ("USD", "EUR", "GBP", "ORO", "BTC", "Otros")], 1)
log.append(("monedas", dict(zip(("USD", "EUR", "GBP", "ORO", "BTC", "Otros"), mv))))
for i, v in zip((107, 109, 111, 113, 115, 117), mv): set_shape_pars(find(s2, i), [fmt(v, 1, True)])
# alternativos (chart + etiquetas): % del invertido
w = {x['ticker']: x['mv_usd'] for v in h['sleeves'].values() for x in v['holdings'] if x.get('status') == 'OPEN'}
g = lambda *ts: sum(w.get(t, 0) for t in ts) / tot * 100
alt = lrm([g('CALP', 'FLEX'), g('HLGPI'), g('HLEND', 'GCRED', 'BPCC'), g('IBIT'), g('GLD', 'CPER')], 1)
log.append(("alts PE/Infra/PC/BTC/Oro", alt))
ch = find(s2, 124).chart
cd = CategoryChartData(); cd.categories = ['Private Equity', 'Infraestructura', 'Private Credit', 'Bitcoin', 'Oro']
cd.add_series('Alts', alt); ch.replace_data(cd)
set_shape_pars(find(s2, 75), ["Private Equity " + fmt(alt[0], 1, True, True)]); set_shape_pars(find(s2, 76), ["Private Credit " + fmt(alt[2], 1, True, True)])
set_shape_pars(find(s2, 77), [f"Activos alternativos ({fmt(pesos[2], 1, False, True)}%)"])
set_shape_pars(find(s2, 201), ["Oro y cobre " + fmt(alt[4], 1, True, True)]); set_shape_pars(find(s2, 202), ["Bitcoin " + fmt(alt[3], 1, True, True)])
set_shape_pars(find(s2, 203), ["Infraestructura " + fmt(alt[1], 1, True, True)])
# torta regional: etiquetas (la geometria la redibuja redraw_pie_regional.py)
rv = lrm(REG_PIE, 1); log.append(("regional pie", rv))
sh96 = find(s2, 96)
for o, n in (("Japan 3,8%", f"Japan {fmt(rv[4], 1, True, True)}"), ("Others 4,7%", f"Others {fmt(rv[5], 1, True, True)}"),
             ("UK 5,9%", f"UK {fmt(rv[3], 1, True, True)}"), ("LatAm 10,1%", f"LatAm {fmt(rv[2], 1, True, True)}")):
    log.append((o, rep_shape(sh96, o, n)))
log.append(("NA", rep_shape(find(s2, 97), "63,8%", fmt(rv[0], 1, True, True))))
log.append(("EU", rep_shape(find(s2, 98), "11,7%", fmt(rv[1], 1, True, True))))
# pie 'Noviembre 2026': el mes es mas largo que 'Octubre' y se partia en dos lineas
for sl_, sid in ((s1, 110), (s2, 123), (s3, 11)):
    find(sl_, sid).text_frame.word_wrap = False
fs.save(OUT); print("saved", OUT)
for l in log: print(l)
