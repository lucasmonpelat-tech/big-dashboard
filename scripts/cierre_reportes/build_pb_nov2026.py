"""Pitch book BIG de Noviembre-2026: copia el de Octubre y reescribe por shape_id (slides 8, 10, 12 + fechas).
Maximus (11.strategy-16928, cierre 30-Nov) para riesgo, credito, sectores, regiones, estilo y P/E;
nuestros datos (canonical 2026-12-01 = cierre 30-Nov) para el sub-asset class de renta fija.
Las columnas de capturas de 5 anios se restauran copiando los shapes del deck de Septiembre (Octubre las habia sacado).
Correr desde big-dashboard/:  python scripts/cierre_reportes/build_pb_nov2026.py"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import *
from pptx import Presentation
from pptx.chart.data import CategoryChartData

ROOT = r"C:/Users/lmonp/OneDrive/Desktop/Code/big-dashboard/"
BASE = r"C:/Users/lmonp/Dropbox/Banca Privada (1)/AMC PAMPA CAPITAL/BIG Pitch book/"
SRC = BASE + "Pampa Capital AM - BIG Octubre 26.pptx"
SEP = BASE + "Pampa Capital AM - BIG Septiembre 26.pptx"      # solo para clonar las columnas de capturas 5A
OUT = BASE + "Pampa Capital AM - BIG Noviembre 26.pptx"
FOLDER = "2026-12-01"

# ---------------- Maximus Noviembre ----------------
RIESGO = [9.24, 9.52, 5.73, 4.52, 5.48, 6.45, 7.26, 7.25, -3.51, -6.53, -13.48, -18.46]   # (BIG, BM) x Ret3, Ret5, Vol3, Vol5, DD3, DD5
SHARPE = (0.90, 0.81, 0.25, 0.08)                                                          # 3a BIG, 3a BM, 5a BIG, 5a BM
CAPT = {"up3": "90.33", "up5": "87.48", "dn3": "79.33", "dn5": "72.10"}                    # BIG; Maximus Performance
PE_BIG, PB_BIG, PS_BIG = 21.80, 3.47, 2.30; PE_BM, PB_BM, PS_BM = 24.04, 3.79, 2.41
CQ = [("AAA", 10.06), ("AA", 33.37), ("A", 4.78), ("BBB", 21.54), ("BB", 10.18), ("B", 4.38), ("CCC", 6.13)]
IG, HY = 79, 21
FI_YTW, FI_DUR, FI_VENC = 8.00, 4.64, 8.04
STYLE_BIG = {"Value": 26.40, "Growth": 44.49, "Blend": 29.12}
SECT = ["Financial", "Industrials", "Technology", "Cons. Cyc.", "Health", "Utilities", "Basic Mat.", "Cons. Def.", "Comm. Serv.", "Other (RE + Energy)"]
SB = lrm([13.24, 14.18, 24.28, 12.59, 9.66, 3.70, 4.43, 5.28, 7.62, 1.10 + 3.93], 1)
SA = lrm([16.61, 10.25, 31.18, 8.57, 9.36, 2.43, 3.45, 5.10, 7.03, 1.53 + 4.49], 1)
REG = ["North Am.", "Latin Am.", "Europe dev.", "UK", "Japan", "China", "Africa/ME", "Otros"]
RB = lrm([62.42, 6.06, 11.86, 6.03, 4.21, 1.50, 1.39, 0.18 + 0.42 + 3.79 + 1.59 + 0.56], 1)
RA = lrm([67.71, 0.74, 10.48, 3.13, 5.08, 2.61, 1.13, 0.25 + 1.46 + 5.80 + 1.60 + 0.00], 1)

log = []
pb = Presentation(SRC); S = pb.slides

# --- sub-asset class BIG con pesos del cierre ---
h = json.load(open(ROOT + f"data/canonical/{FOLDER}/holdings_returns.json", encoding='utf8'))
lk = json.load(open(ROOT + "data/fi_subasset_lookup.json", encoding='utf8'))
fi = [x for x in h['sleeves']['fixed_income']['holdings'] if x.get('status') == 'OPEN']; tot = sum(x['mv_usd'] for x in fi)
cats = ["US Treasury", "Govt-related", "Govt Agency MBS", "Securitized Non-Agency", "Corporate IG", "Corporate HY", "EM Local + Hard", "Cat Bonds", "Bank Loans", "Other"]
acc = {c: 0.0 for c in cats}; missing = []
for x in fi:
    f = lk['funds'].get(x['isin'])
    if not f: missing.append((x['ticker'], x['isin'], round(x['mv_usd'] / tot * 100, 2))); continue
    for c, v in f['subasset'].items(): acc[c] = acc.get(c, 0) + x['mv_usd'] / tot * v
log.append(("FONDOS FI SIN LOOKUP (su peso queda fuera del grafico)", missing))
acc["Govt-related"] += acc.pop("US Treasury", 0)
order = ["Govt-related", "Govt Agency MBS", "Securitized Non-Agency", "Corporate IG", "Corporate HY", "EM Local + Hard", "Cat Bonds", "Bank Loans", "Other"]
vals = [acc[c] for c in order]; s = sum(vals); vals = [v / s * 100 for v in vals]
sub = dict(zip(order, lrm(vals, 1))); log.append(("sub-asset BIG", sub))

# --- slide 8 ---
s8 = S[7]
Z = 1862138; SC = 41910
def pair(ids, vv, labs):
    for sid, v, lid in zip(ids, vv, labs):
        r = find(s8, sid); lab = find(s8, lid)
        hh = int(round(abs(v) * SC))
        if v >= 0: newtop = Z - hh; d = newtop - r.top; r.top = newtop
        else: newbot = Z + hh; d = newbot - (r.top + r.height); r.top = Z
        r.height = hh; lab.top = lab.top + d
        set_shape_pars(lab, [fmt(v, 1, True, True)])
pair([17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28], RIESGO, [47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58])
ZB = 4548188; SS = 1397000
for sid, v, lid in zip((66, 67, 68, 69), SHARPE, (82, 83, 84, 85)):
    r = find(s8, sid); lab = find(s8, lid); hh = int(round(v * SS)); newtop = ZB - hh; d = newtop - r.top; r.top = newtop; r.height = hh; lab.top = lab.top + d
    set_shape_pars(lab, [fmt(v, 2)])
# capturas: restaurar las 4 columnas (3A y 5A) clonando los shapes del deck de Septiembre
sep = Presentation(SEP).slides[7]
tree = s8.shapes._spTree
sep_el = {sh._element.xpath('.//p:cNvPr/@id')[0]: sh._element for sh in sep.shapes}
REMOVE = ['88', '89', '92', '93', '97', '98', '101', '102']
ADD_ORDER = ['88', '89', '90', '91', '92', '93', '94', '95', '97', '98', '99', '100', '101', '102', '103', '104']
cur = {sh._element.xpath('.//p:cNvPr/@id')[0]: sh._element for sh in s8.shapes}
anchor = list(tree).index(cur['88'])
for i in REMOVE: tree.remove(cur[i])
for k, i in enumerate(ADD_ORDER): tree.insert(anchor + k, copy.deepcopy(sep_el[i]))
for sid, v in (("98", CAPT["up3"]), ("100", CAPT["up5"]), ("102", CAPT["dn3"]), ("104", CAPT["dn5"])):
    set_shape_pars(find(s8, int(sid)), [v])
rep_slide(s8, "60%/40%", "40%/60%")
log.append(("S8 texto 112 (verificar que siga siendo cierto)", find(s8, 112).text_frame.text.replace("\n", " | ")))

# --- slide 10 ---
s10 = S[9]
for sid, txt in ((27, fmt(FI_YTW, 1, True)), (29, fmt(FI_DUR, 1)), (31, fmt(FI_VENC, 1))): set_shape_pars(find(s10, sid), [txt])
rep_shape(find(s10, 8), "Investment Grade: 82% | High Yield: 18%", f"Investment Grade: {IG}% | High Yield: {HY}%")
def chart_by_id(sl, i):
    for sh in sl.shapes:
        if getattr(sh, 'has_chart', False) and sh.has_chart and sh.shape_id == i: return sh.chart
old_agg = {'AAA': 2.21, 'AA': 73.6, 'A': 11.85, 'BBB': 11.63, 'BB': 0.0, 'B': 0.0, 'CCC': 0.0}
for sid, txt in ((38, "5.4%"), (40, "5.8"), (42, "8.2"), (44, "4.0%")): set_shape_pars(find(s10, sid), [txt])  # iShares US Agg 30-Nov
c1 = chart_by_id(s10, 211)
cd = CategoryChartData(); cd.categories = [c for c, _ in CQ]; cd.add_series('BIG', [v for _, v in CQ]); cd.add_series('AGG', [old_agg[c] for c, _ in CQ]); c1.replace_data(cd)
agg_sub = {'Govt-related': 48.9, 'Govt Agency MBS': 23.4, 'Securitized Non-Agency': 1.4, 'Corporate IG': 24.7, 'Corporate HY': 0.0, 'EM Local + Hard': 0.0, 'Cat Bonds': 0.0, 'Bank Loans': 0.0, 'Other': 1.6}
c2 = chart_by_id(s10, 500)
cd = CategoryChartData(); cd.categories = order; cd.add_series('BIG', [sub[c] for c in order]); cd.add_series('AGG', [agg_sub[c] for c in order]); c2.replace_data(cd)

# --- slide 12 ---
s12 = S[11]
st = lrm([STYLE_BIG["Value"], STYLE_BIG["Growth"], STYLE_BIG["Blend"]], 0); log.append(("estilo BIG V/G/B", st))
for sid, txt in ((22, f"{int(st[0])}%"), (29, f"{int(st[1])}%"), (36, f"{int(st[2])}%"),
                 (53, fmt(PE_BIG, 1)), (55, fmt(PB_BIG, 1)), (57, fmt(PS_BIG, 1)),
                 (62, fmt(PE_BM, 1)), (64, fmt(PB_BM, 1)), (66, fmt(PS_BM, 1))):
    set_shape_pars(find(s12, sid), [txt])
c3 = chart_by_id(s12, 108); cd = CategoryChartData(); cd.categories = SECT; cd.add_series('BIG', SB); cd.add_series('ACWI', SA); c3.replace_data(cd)
c4 = chart_by_id(s12, 109); cd = CategoryChartData(); cd.categories = REG; cd.add_series('BIG', RB); cd.add_series('ACWI', RA); c4.replace_data(cd)

# S11: sacar Lazard (id 18) y re-espaciar logos
s11 = S[10]
find(s11, 18)._element.getparent().remove(find(s11, 18)._element)
for sid, l in ((17, 2216475), (20, 4174016), (19, 5992635)): find(s11, sid).left = l

# fechas
for sl in S: rep_slide(sl, "Octubre 2026", "Noviembre 2026")
pb.save(OUT); print("saved", OUT)
for l in log: print(l)
