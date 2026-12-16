# -*- coding: utf-8 -*-
"""
reparar_escala_bench.py
=======================
Repara una serie de benchmark de sleeve (ACWI / AGG) que quedo con puntos en dos
escalas distintas despues de un dividendo del ETF.

POR QUE EXISTE (2026-12-16)
---------------------------
yfinance devuelve cierres AJUSTADOS por dividendos. Cuando el ETF corta cupon, Yahoo
baja toda la historia anterior por un factor. bench_series.upsert_bench_series solo
reescribia el ultimo mes, asi que despues del dividendo de IUAG.L del 19-Nov-2026
(USD 1,84 = 2,05%) la serie de AGG quedo asi:
  - todo lo anterior al 21-Oct en la escala VIEJA (2,05% mas alto),
  - el ultimo mes en la escala nueva,
  - y puntos sueltos de lunes (el "punto de hoy" que repite el ultimo cierre) en la
    escala vieja, metidos en el tramo nuevo.
Efecto: el benchmark de Renta Fija mostraba YTD -2,22% cuando el retorno total real
era -0,21%, y el alpha de FI estaba inflado ~2 pp. Lo mismo en 3M, 6M, LTM y SI.

Desde el 16-Dic upsert_bench_series detecta el factor y re-escala sola. Este script
es para reparar lo que ya estaba roto, y para auditar: sin --escribir solo informa.

QUE HACE
--------
Compara cada punto guardado con el cierre ajustado de Yahoo (del mismo dia, del dia
anterior, o del ultimo dia habil previo). El cociente guardado/Yahoo tiene que ser el
mismo en toda la serie; los puntos que estan en otro cociente se llevan a la escala
actual. Los indices se recalculan contra el primer punto y los sinteticos se vuelven a
interpolar.

Uso:
    python scripts/reparar_escala_bench.py                 # audita ACWI y AGG
    python scripts/reparar_escala_bench.py --escribir      # repara
"""
from __future__ import annotations

import argparse
import json
import statistics
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SERIES = [
    ("equity_sleeve_real.json", "acwi_index_series", "ACWI"),
    ("fi_sleeve_real.json", "agg_index_series", "IUAG.L"),
]
TOL = 0.0015   # 0,15%: dos puntos estan en la misma escala si su cociente difiere menos


def cierres_ajustados(ticker: str) -> dict[date, float]:
    import yfinance as yf
    h = yf.Ticker(ticker).history(period="3y")
    hoy = date.today()
    return {i.date(): float(c) for i, c in h["Close"].items() if c == c and c > 0 and i.date() < hoy}


def cociente(p: dict, adj: dict[date, float], dias: list[date]):
    """Cociente guardado/Yahoo mas cercano a 1 entre las tres convenciones de fecha."""
    d = date.fromisoformat(p["date"])
    previos = [x for x in dias if x < d]
    cands = [adj.get(d), adj.get(d - timedelta(days=1)), adj[previos[-1]] if previos else None]
    cs = [p["price"] / a for a in cands if a]
    return min(cs, key=lambda c: abs(c - 1)) if cs else None


X_MAS_1_DESDE = "2026-06-15"   # desde aca la serie usa "cierre X etiquetado X+1"


def normalizar_repetidos(serie: list[dict], adj: dict[date, float], dias: list[date]) -> list[str]:
    """Puntos reales cuya etiqueta NO sigue a un dia de mercado (lunes, feriados): son el
    "punto de hoy" que repite el ultimo cierre. Nunca los vuelve a tocar el upsert diario,
    asi que despues de un dividendo quedan en la escala vieja. Su valor correcto es el
    cierre ajustado del ultimo dia habil anterior. Solo en el tramo X+1 de la serie."""
    tocados = []
    for p in serie:
        if p.get("interpolated") or not p.get("price") or p["date"] < X_MAS_1_DESDE:
            continue
        d = date.fromisoformat(p["date"])
        if (d - timedelta(days=1)) in adj:
            continue
        previos = [x for x in dias if x < d]
        if not previos:
            continue
        bueno = adj[previos[-1]]
        if abs(p["price"] / bueno - 1) > TOL:
            p["price"] = round(bueno, 4)
            tocados.append(p["date"])
    return tocados


def _reindexar_e_interpolar(serie: list[dict]) -> None:
    base = serie[0]["price"]
    for p in serie:
        if p.get("price"):
            p["index"] = round(p["price"] / base * 100, 4)
    rs = [p for p in serie if not p.get("interpolated")]
    for p in serie:
        if not p.get("interpolated"):
            continue
        a = [r for r in rs if r["date"] < p["date"]]
        b = [r for r in rs if r["date"] > p["date"]]
        if not a or not b:
            continue
        a, b = a[-1], b[0]
        span = (date.fromisoformat(b["date"]) - date.fromisoformat(a["date"])).days or 1
        t = (date.fromisoformat(p["date"]) - date.fromisoformat(a["date"])).days / span
        p["price"] = round(a["price"] + (b["price"] - a["price"]) * t, 4)
        p["index"] = round(a["index"] + (b["index"] - a["index"]) * t, 4)


def reparar(archivo: str, clave: str, ticker: str, escribir: bool) -> bool:
    path = DATA / archivo
    doc = json.loads(path.read_text(encoding="utf-8"))
    serie = doc[clave]
    adj = cierres_ajustados(ticker)
    dias = sorted(adj)
    reales = [p for p in serie if not p.get("interpolated") and p.get("price")]
    cs = {p["date"]: cociente(p, adj, dias) for p in reales}
    cs = {k: v for k, v in cs.items() if v}
    fuera = {k: v for k, v in cs.items() if abs(v - 1) > TOL}
    print(f"\n=== {ticker} ({archivo}) — {len(reales)} puntos reales, {len(fuera)} fuera de la escala actual de Yahoo")
    # Si lo unico raro son puntos repetidos (lunes/feriados), se arreglan y listo.
    solo_rep = normalizar_repetidos([dict(p) for p in serie], adj, dias)
    if fuera and set(fuera) <= set(solo_rep):
        tocados = normalizar_repetidos(serie, adj, dias)
        _reindexar_e_interpolar(serie)
        print(f"    {len(tocados)} puntos repetidos (lunes/feriado) llevados al ultimo cierre: {tocados[:8]}")
        if escribir:
            path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
            print("    ESCRITO.")
        else:
            print("    (auditoria: no se escribio; usar --escribir)")
        return True
    if not fuera:
        print("    OK: toda la serie esta en la misma escala.")
        return False

    factor = statistics.median(fuera.values())
    print(f"    factor viejo/nuevo: {factor:.4f} ({(factor - 1) * 100:+.2f}%) | primer punto fuera {min(fuera)} | ultimo {max(fuera)}")

    def ret(a, b, k="price"):
        m = {p["date"]: p for p in serie}
        ka = max(x for x in m if x <= a)
        return (m[b][k] / m[ka][k] - 1) * 100

    ult = serie[-1]["date"]
    anio = f"{int(ult[:4]) - 1}-12-31"
    antes = (ret(anio, ult), ret(serie[0]["date"], ult))

    # Empalme: primera fecha desde la cual la serie ya esta en la escala nueva (ese punto y
    # los 3 reales siguientes cierran contra Yahoo). TODO lo anterior se re-escala parejo,
    # sea real o sintetico: en la historia vieja hay puntos mensuales rellenados dia a dia
    # que no coinciden con ningun cierre, y si se dejaran afuera quedarian como picos.
    fechas = sorted(cs)
    empalme = None
    for i, k in enumerate(fechas):
        # 4 seguidos alcanza: una corrida mas larga la cortan los puntos sueltos de los lunes
        if all(abs(cs[x] - 1) <= TOL for x in fechas[i:i + 4]) and len(fechas[i:i + 4]) == 4:
            empalme = k
            break
    if empalme is None:
        print("    No encontre un tramo final en la escala nueva: no se toca nada.")
        return False
    sueltos = {k for k, v in cs.items() if k >= empalme and abs(v - factor) <= TOL}
    a_corregir = {p["date"] for p in serie if p.get("price") and p["date"] < empalme} | sueltos
    print(f"    empalme en {empalme}: se re-escala todo lo anterior + {len(sueltos)} puntos sueltos posteriores {sorted(sueltos)[:8]}")
    for p in serie:
        if p.get("price") and p["date"] in a_corregir:
            p["price"] = round(p["price"] / factor, 4)
    rep = normalizar_repetidos(serie, adj, dias)
    if rep:
        print(f"    + {len(rep)} puntos repetidos (lunes/feriado) llevados al ultimo cierre: {rep[:8]}")
    _reindexar_e_interpolar(serie)

    despues = (ret(anio, ult), ret(serie[0]["date"], ult))
    quedan = sum(1 for p in serie if not p.get("interpolated") and p.get("price") and p["date"] >= empalme
                 and (c := cociente(p, adj, dias)) and abs(c - 1) > TOL)
    print(f"    YTD del benchmark: {antes[0]:+.2f}% -> {despues[0]:+.2f}%   |   desde inicio: {antes[1]:+.2f}% -> {despues[1]:+.2f}%")
    print(f"    puntos fuera de escala despues del empalme, tras reparar: {quedan}")
    if escribir:
        doc["_escala_dividendo_note"] = (
            f"{date.today().isoformat()}: serie llevada a la escala ajustada actual de Yahoo ({ticker}); "
            f"{len(a_corregir)} puntos estaban en la escala previa a un dividendo (factor {factor:.4f}). "
            "Ver scripts/reparar_escala_bench.py.")
        path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        print("    ESCRITO.")
    else:
        print("    (auditoria: no se escribio; usar --escribir)")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--escribir", action="store_true")
    a = ap.parse_args()
    for archivo, clave, ticker in SERIES:
        reparar(archivo, clave, ticker, a.escribir)


if __name__ == "__main__":
    main()
