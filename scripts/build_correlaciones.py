# -*- coding: utf-8 -*-
"""
build_correlaciones.py
======================
Genera data/correlaciones.json para la pestana "Correlaciones" del dashboard (correlaciones.html).

POR QUE EXISTE (2026-12-03, pedido de Lucas: correlacion HISTORICA de Bitcoin contra S&P / oro /
bonos, "no la foto de hoy", y la matriz de la cartera)
  1) Bitcoin (BTC-USD, Yahoo) contra SPY / ACWI / GLD / AGG con retornos SEMANALES: toda la
     historia, desde 2020, 3 anios y 1 anio, cada uno con su intervalo de confianza 95%
     (bootstrap), mas la correlacion movil de 52 semanas. Se recalcula solo (workflow de los lunes).
  2) Matriz 20x20 entre los fondos de BIG que publica Maximus en el deck de estrategia (retornos
     mensuales, hasta 5 anios). NO se puede bajar sola: se carga a mano al cierre de mes con
         python scripts/build_correlaciones.py --deck "<carpeta Maximus>/11.strategy-16928.pptx"
     Sin --deck se conserva la matriz que ya esta en el JSON.

Control: S&P vs ACWI semanal tiene que dar 0,9-1,0 (si Yahoo trae datos rotos, aborta y no pisa).
Se descarta la semana en curso (incompleta).
"""
import argparse, html, json, os, re, zipfile
from pathlib import Path
import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "correlaciones.json"
TK = {"BTC-USD": "Bitcoin", "SPY": "S&P 500", "ACWI": "ACWI", "GLD": "Oro (GLD)", "AGG": "Bonos (AGG)"}
CAMPOS_MAXIMUS = ("deck", "nota_max", "labels", "matriz", "i_btc", "i_oro", "i_spx", "prom")
CORTO = {
    "PIMCO GIS Income I": "PIMCO Income", "Carlyle AlpInvest Private": "Carlyle (CALP)", "Man GLG Global Inv. Grade": "Man GLG IG",
    "iShares Core S&P 500 (CSPX LN)": "CSPX (S&P 500)", "Hamilton Lane Private (HLPIF)": "Hamilton Lane Infra",
    "Neuberger Berman Global": "NB Megatrends", "MFS Meridian Funds": "MFS Contrarian", "PIMCO GIS Low Duration Income": "PIMCO Low Dur.",
    "BlackRock U.S. Equity (DYNF)": "DYNF", "Thornburg Equity Income": "Thornburg", "SPDR Gold Shares (GLD)": "Oro (GLD)",
    "HPS Corporate Lending Fund (HLEND)": "HPS (HLEND)", "Tenac Global Fund (TGF)": "Tenac", "iShares Bitcoin Trust (IBIT)": "Bitcoin (IBIT)",
    "Franklin Lexington Private (FLPMF)": "Franklin Lex. (FLEX)", "Barings Private Credit (BPCC)": "Barings (BPCC)",
    "Schroder Cat Bond": "Schroder Cat Bond", "Morgan Stanley Emerging": "MS EM Debt", "GAM Star Cat Bond I": "GAM Cat Bond",
    "Janus Henderson Horizon": "Janus Henderson",
}


def ic95(sub, a, b, n=2000):
    """Intervalo de confianza 95% de la correlacion por bootstrap."""
    rng = np.random.default_rng(7)
    x = sub[[a, b]].to_numpy()
    v = []
    for _ in range(n):
        s = x[rng.integers(0, len(x), len(x))]
        v.append(np.corrcoef(s[:, 0], s[:, 1])[0, 1])
    return float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))


def bitcoin():
    px = yf.download(list(TK), start="2014-09-17", progress=False, auto_adjust=True)["Close"]
    px.index = pd.to_datetime(px.index)
    completo = px.dropna().index[-1]
    w = np.log(px.resample("W-FRI").last().dropna()).diff().dropna()
    w = w[w.index <= completo]                      # fuera la semana en curso
    if len(w) < 400:
        raise SystemExit(f"ERROR: solo {len(w)} semanas de datos. No se escribe.")
    ctrl = float(w["SPY"].corr(w["ACWI"]))
    if not 0.9 < ctrl < 1.0:
        raise SystemExit(f"ERROR: control S&P vs ACWI = {ctrl:.2f} (esperado 0,9-1,0). Datos sospechosos, no se escribe.")
    ultimo = w.index[-1]
    periodos = [("Toda la historia", w), ("Desde 2020", w[w.index >= "2020-01-01"]),
                ("Últimos 3 años", w[w.index >= ultimo - pd.DateOffset(years=3)]), ("Último año", w.iloc[-52:])]
    tabla = []
    for c in ["SPY", "ACWI", "GLD", "AGG"]:
        vals = []
        for nombre, sub in periodos:
            lo, hi = ic95(sub, "BTC-USD", c)
            vals.append({"p": nombre, "r": float(sub["BTC-USD"].corr(sub[c])), "lo": lo, "hi": hi, "n": len(sub)})
        tabla.append({"activo": TK[c], "vals": vals})
    roll, fechas = {}, []
    for c in ["SPY", "GLD", "AGG"]:
        s = w["BTC-USD"].rolling(52).corr(w[c]).dropna()
        roll[c] = [round(float(v), 3) for v in s]
        fechas = [d.strftime("%Y-%m-%d") for d in s.index]
    resumen = {c: {"min": min(v), "max": max(v), "prom": sum(v) / len(v), "hoy": v[-1]} for c, v in roll.items()}
    # mismo metodo que Maximus (mensual, 5 anios) para comparar manzanas con manzanas
    mm = np.log(px.resample("ME").last().dropna()).diff().dropna()
    mm = mm[mm.index <= completo]                   # solo meses cerrados
    mm = mm.iloc[-60:]
    men5 = {c: float(mm["BTC-USD"].corr(mm[c])) for c in ("SPY", "GLD")}
    return {"tabla": tabla, "fechas": fechas, "roll": roll, "resumen": resumen, "men5": men5, "ctrl": ctrl,
            "ultimo": ultimo.strftime("%Y-%m-%d"), "inicio": w.index[0].strftime("%Y-%m-%d"), "n": len(w)}


# Fondos que el deck de Maximus todavia trae pero que YA NO estan en la cartera. Se quitan de la
# matriz (fila y columna) para que la pestana muestre solo lo que tenemos. Cuando Maximus deje de
# incluirlos, la entrada sobra y no molesta.
#   Janus Henderson: vendido el 14-Dic-2026 (pedido de Lucas, 16-Dic).
VENDIDOS = {"Janus Henderson"}


def quitar_vendidos(mx: dict) -> dict:
    labels = mx.get("labels") or []
    fuera = [i for i, l in enumerate(labels) if l in VENDIDOS]
    if not fuera:
        return mx
    keep = [i for i in range(len(labels)) if i not in fuera]
    labels2 = [labels[i] for i in keep]
    matriz2 = [[mx["matriz"][i][j] for j in keep] for i in keep]
    n = len(labels2)
    idx = lambda clave: next((i for i, l in enumerate(labels2) if clave in l), None)
    prom = sorted([[labels2[i], (sum(matriz2[i]) - 1) / (n - 1)] for i in range(n)], key=lambda t: t[1])
    print("Maximus: fuera de la matriz por vendidos ->", [labels[i] for i in fuera])
    return {**mx, "labels": labels2, "matriz": matriz2, "i_btc": idx("Bitcoin"), "i_oro": idx("Oro"),
            "i_spx": idx("CSPX"), "prom": prom}


def leer_deck(deck):
    z = zipfile.ZipFile(deck)
    names, M, nota = {}, {}, ""
    for sl in [n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml", n)]:
        x = z.read(sl).decode("utf-8", "ignore")
        if "orrelaci" not in x:
            continue
        txt = re.sub(r"\s+", " ", " ".join(re.findall(r"<a:t>([^<]*)</a:t>", x)))
        m = re.search(r"retornos\s+(mensuales|semanales|diarios)\s*·\s*hasta\s+(\d+)\s+a", txt)
        if m:
            nota = f"retornos {m.group(1)} de hasta {m.group(2)} años"
        for tr in re.findall(r"<a:tr .*?</a:tr>", x, flags=re.S):
            cells = ["".join(re.findall(r"<a:t>([^<]*)</a:t>", tc)).strip() for tc in re.findall(r"<a:tc.*?</a:tc>", tr, flags=re.S)]
            m2 = re.match(r"(\d\d)\s+(.*)", cells[0]) if cells else None
            if m2 and len(cells) == 21:
                k = int(m2.group(1))
                names[k] = html.unescape(m2.group(2)).strip()
                M[k] = [float(v.replace(",", ".")) for v in cells[1:]]
    if len(M) != 20 or any(len(v) != 20 for v in M.values()):
        raise SystemExit(f"ERROR: no pude leer la matriz 20x20 del deck (filas: {len(M)}). ¿Cambio el formato de Maximus?")
    for i in range(1, 21):
        for j in range(1, 21):
            if abs(M[i][j - 1] - M[j][i - 1]) > 0.011:
                raise SystemExit(f"ERROR: la matriz no es simetrica en ({i},{j}). No se escribe.")
    labels = [CORTO.get(names[k], names[k]) for k in range(1, 21)]
    matriz = [M[i] for i in range(1, 21)]
    idx = lambda clave: next((i for i, l in enumerate(labels) if clave in l), None)
    prom = sorted([[labels[i], (sum(matriz[i]) - 1) / 19] for i in range(20)], key=lambda t: t[1])
    return {"deck": os.path.basename(deck), "nota_max": nota, "labels": labels, "matriz": matriz,
            "i_btc": idx("Bitcoin"), "i_oro": idx("Oro"), "i_spx": idx("CSPX"), "prom": prom}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deck", default=None, help="deck de estrategia de Maximus (.pptx) para refrescar la matriz")
    a = ap.parse_args()
    prev = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    if a.deck:
        mx = leer_deck(a.deck)
    else:
        mx = {k: prev.get(k) for k in CAMPOS_MAXIMUS}
        if not mx.get("matriz"):
            raise SystemExit("ERROR: no hay matriz de Maximus guardada; correr una vez con --deck")
    mx = quitar_vendidos(mx)
    data = {**bitcoin(), **mx, "generado": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")}
    print("Bitcoin:", [(f["activo"], [round(v["r"], 2) for v in f["vals"]]) for f in data["tabla"]], "|", data["n"], "semanas al", data["ultimo"])
    print("Maximus:", data["deck"], "|", data["nota_max"], "| IBIT-CSPX", data["matriz"][data["i_btc"]][data["i_spx"]],
          "| propio mensual 5a", round(data["men5"]["SPY"], 2))
    OUT.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    print("->", OUT)


if __name__ == "__main__":
    main()
