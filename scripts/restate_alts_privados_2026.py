# -*- coding: utf-8 -*-
"""
restate_alts_privados_2026.py  (correccion puntual, 2026-12-24)
==============================================================
Re-expresa el TWR del sleeve Alternatives desde julio-2026 con el valor que Pershing
le daba cada dia a HLEND, GCRED y BPCC.

POR QUE: desde julio el sleeve valuaba esos tres fondos con el ultimo statement cargado a
mano (HLEND 759.172,36 y GCRED 495.475,43 al 30-Abr; BPCC 599.247,40 al 30-Jun) y nunca
tomo las re-marcas de Pershing. La diferencia crecio de 0 (17-Jul) a USD 62.300 (24-Dic,
0,74% del sleeve). refresh_alts_daily.py ya quedo corregido hacia adelante; este script
corrige la historia para que la ganancia quede en el mes en que ocurrio y no toda junta
el dia del arreglo.

COMO: para cada punto de la serie, delta = (valor Pershing de los 3 fondos ese dia) -
(valor viejo). El punto se recalcula contra su ancla de fin de mes con la misma formula
Modified Dietz: r' = (N + delta - delta_ancla) / (D + delta_ancla), donde N y D son el
numerador y el denominador originales (D se despeja del retorno guardado). Los flujos no
cambian. Idempotente: guarda `_restate_privados_2026` en el archivo y no corre dos veces.

Uso:  python scripts/restate_alts_privados_2026.py [--escribir]
"""
import argparse, calendar, glob, json
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
F = ROOT / "data" / "alts_sleeve_real.json"
VIEJO = {"HLEND": 759172.36, "GCRED": 495475.43, "BPCC": 599247.40}
IDS = {"449LP0055": "HLEND", "379LP0083": "GCRED"}
DESDE = "2026-07-17"


def fin_de_mes(d):
    y, m, dd = map(int, d.split("-"))
    return dd == calendar.monthrange(y, m)[1]


def deltas():
    out = {}
    for f in sorted(glob.glob(str(ROOT / "data" / "canonical" / "*" / "positions.json"))):
        d = Path(f).parent.name
        per = {}
        for h in json.load(open(f, encoding="utf-8")).get("holdings", []):
            if h.get("security_id") in IDS:
                per[IDS[h["security_id"]]] = h.get("market_value_usd")
            if "BARINGS" in (h.get("description") or "").upper():
                per["BPCC"] = h.get("market_value_usd")
        if len(per) == 3 and all(per.values()):
            out[d] = round(sum(per[k] - VIEJO[k] for k in VIEJO), 2)
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--escribir", action="store_true"); a = ap.parse_args()
    doc = json.load(open(F, encoding="utf-8"))
    if doc.get("_restate_privados_2026"):
        print("Ya aplicado:", doc["_restate_privados_2026"][:90]); return
    twr = doc["twr_series"]
    dl = deltas(); fechas = sorted(dl)
    def delta(d):
        if d < DESDE: return 0.0
        prev = [x for x in fechas if x <= d]
        return dl[prev[-1]] if prev else 0.0
    viejo = {p["date"]: dict(p) for p in twr}
    nuevo_idx = {}
    ancla = None          # ultimo fin de mes real (fecha)
    cambios = []
    for p in twr:
        d = p["date"]
        if ancla is None or d < "2026-07-01":
            nuevo_idx[d] = p["index"]
        else:
            A, io = viejo[ancla], viejo[d]
            dA, dd = delta(ancla), delta(d)
            if io.get("mv_usd") is None or io.get("interpolated"):
                nuevo_idx[d] = round(io["index"] * nuevo_idx[ancla] / A["index"], 4)   # se re-escala con su ancla
            else:
                r_old = io["index"] / A["index"] - 1
                N = io["mv_usd"] - A["mv_usd"] - (io.get("flow_in") or 0)
                D = N / r_old if abs(r_old) > 1e-7 else A["mv_usd"] + 0.5 * (io.get("flow_in") or 0)
                r_new = (N + dd - dA) / (D + dA)
                nuevo_idx[d] = round(nuevo_idx[ancla] * (1 + r_new), 4)
                p["mv_usd"] = round(io["mv_usd"] + dd, 2)
                p["twr"] = r_new
            if abs(nuevo_idx[d] - io["index"]) > 1e-9:
                cambios.append(d)
            p["index"] = nuevo_idx[d]
        if fin_de_mes(d) and viejo[d].get("mv_usd") is not None and not viejo[d].get("interpolated"):
            ancla = d
    m_old = {d: v["index"] for d, v in viejo.items()}
    print(f"puntos cambiados: {len(cambios)} ({cambios[0]} -> {cambios[-1]})" if cambios else "sin cambios")
    print("fin de mes      indice viejo -> nuevo     ret mes viejo -> nuevo   delta USD")
    prev = "2026-06-30"
    for d in [x["date"] for x in twr if x["date"] >= "2026-07-31" and (fin_de_mes(x["date"]) or x is twr[-1])]:
        print(f"  {d}   {m_old[d]:9.4f} -> {nuevo_idx[d]:9.4f}    {(m_old[d]/m_old[prev]-1)*100:+6.2f}% -> {(nuevo_idx[d]/nuevo_idx[prev]-1)*100:+6.2f}%   {delta(d):>9,.0f}")
        prev = d
    a31 = m_old["2025-12-31"]; u = twr[-1]["date"]
    print(f"YTD: {(m_old[u]/a31-1)*100:+.2f}% -> {(nuevo_idx[u]/a31-1)*100:+.2f}%   |  desde inicio: {(m_old[u]/twr[0]['index']-1)*100:+.2f}% -> {(nuevo_idx[u]/twr[0]['index']-1)*100:+.2f}%")
    print(f"MV hoy: {viejo[u]['mv_usd']:,.0f} -> {twr[-1]['mv_usd']:,.0f}")
    if a.escribir:
        doc["_restate_privados_2026"] = (
            f"{date.today().isoformat()}: serie re-expresada desde {DESDE} con el valor de Pershing de HLEND, GCRED y BPCC "
            "(antes: statements del 30-Abr / 30-Jun). Delta al final: USD %.0f. Ver scripts/restate_alts_privados_2026.py." % delta(u))
        json.dump(doc, open(F, "w", encoding="utf-8"), indent=2)
        print("ESCRITO.")
    else:
        print("(prueba: no se escribio)")


if __name__ == "__main__":
    main()
