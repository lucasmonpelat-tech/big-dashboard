# -*- coding: utf-8 -*-
"""
regional_rollforward.py
=======================
Estimacion SEMANAL del regional del Equity sleeve (widget "Distribucion Regional" y cuadro
"BIG vs Modelo Mikla Core Equities vs ACWI" del tab Equity).

POR QUE EXISTE (2026-11-17, pedido de Lucas: "una vez por semana, los lunes")
------------------------------------------------------------------------------
El regional OFICIAL sale del deck de Maximus y se carga una vez por mes, al cierre
(data/equity_breakdown_latest.json, a mano). Entre cierres queda viejo: el 13-Nov se
vendio 4BRZ (Brasil) y se compro EMXC, y el widget siguio mostrando LatAm 10,1%.

COMO SE CALCULA (roll-forward, NO un calculo nuevo por fondo)
-------------------------------------------------------------
PASIVOS (CSPX, DYNF, MAGS, HEWJ, ILF, ARGT, EMXC; ~51% del sleeve): regional EXACTO = peso del
canonical x pais de la ficha (data/funds/<TICKER>.json -> countries, del CSV de holdings de iShares).
ACTIVOS (NB, MFS, Thornburg, Janus; ~49%): publican poco (ingresos, top 5 de paises), asi que su
mezcla se DEDUCE del oficial de Maximus al cierre: Maximus menos lo que aportan los pasivos a esa
fecha. Esa mezcla se aplica al peso activo de hoy. No se inventa una geografia que no publicaron.
Los pesos de cada fondo son los del canonical (MV Pershing) a la fecha del cierre y al
ultimo canonical. Como ambos conjuntos de pesos suman 100%, el resultado suma 100%.

ACWI (2026-12-14, pedido de Lucas): EXACTO, posicion por posicion, del CSV de holdings del
iShares MSCI ACWI ETF (columna Location), con el mismo mapeo de regiones. Antes era el del
archivo base (Maximus, mensual) y quedaba viejo; ademas Maximus clasifica distinto "Otros".
Si iShares no responde o el archivo viene raro, se conserva el ACWI anterior y se avisa.
Cuando se carga un cierre nuevo de Maximus (asOf distinto), el front deja de usar la
estimacion de BIG y vuelve al dato oficial; el ACWI exacto se sigue usando igual.

Es una ESTIMACION: el front la rotula como tal. Salida: data/regional_estimado.json

Uso:
    python scripts/regional_rollforward.py            # escribe
    python scripts/regional_rollforward.py --dry-run
"""
from __future__ import annotations
import argparse, json
from datetime import datetime, timezone
from pathlib import Path

import sys
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))   # para importar fetch_passive_geo
DATA = ROOT / "data"
BASE = DATA / "equity_breakdown_latest.json"
OUT = DATA / "regional_estimado.json"

# Fondos con geografia exacta (ficha por pais). El resto se trata como activo.
PASIVOS = {"CSPX", "DYNF", "MAGS", "HEWJ", "EWJ", "ILF", "ARGT", "4BRZ", "EMXC"}
# Fondos ACTIVOS cuya geografia SI se conoce por factsheet (ficha con countries_de_factsheet).
# Se tratan como los pasivos: peso x pais de la ficha, en vez de la mezcla promedio.
# 2026-12-16 (pedido de Lucas, "el Janus sacalo"): Janus se vendio el 14-Dic. Con la mezcla
# promedio, al salir se le restaba 35% de Europa y 3% de Japon, cuando el fondo tenia 11% y
# 13%: el cuadro mostraba Japon 4,2% y lo real sin Janus era 3,6%.
ACTIVOS_CON_FICHA = {"JHGSC"}
GEO_CONOCIDA = PASIVOS | ACTIVOS_CON_FICHA
# Para estos, el pais "OTHER" de la ficha es de la misma region que el fondo (ILF: Panama, etc.).
OTHER_ES_LATAM = {"ILF", "ARGT", "4BRZ"}

NORTE_AMERICA = {"US", "CA"}
EUROPA_DEV = {"FR", "DE", "NL", "CH", "ES", "IT", "SE", "DK", "NO", "FI", "BE", "IE", "AT", "PT", "EU"}
LATAM = {"BR", "MX", "CL", "CO", "PE", "AR"}
ASIA_EM = {"CN", "TW", "KR", "IN", "TH", "MY", "ID", "PH"}


def region(code: str, tk: str) -> str:
    if code in NORTE_AMERICA:
        return "N. America"
    if code in EUROPA_DEV:
        return "Europe dev."
    if code in ("UK", "GB"):
        return "UK"
    if code == "JP":
        return "Japan"
    if code in LATAM or (code == "OTHER" and tk in OTHER_ES_LATAM):
        return "LatAm"
    if code in ASIA_EM:
        return "Asia EM"
    return "Otros"


# --- ACWI exacto (iShares) ----------------------------------------------------------------
ACWI_URL = "https://www.ishares.com/us/products/239600/ishares-msci-acwi-etf"
# Mismas regiones que region(), pero por el NOMBRE de pais que trae la columna Location.
LOC_NORTE_AMERICA = {"United States", "Canada"}
LOC_EUROPA_DEV = {"France", "Germany", "Netherlands", "Switzerland", "Spain", "Italy", "Sweden", "Denmark",
                  "Norway", "Finland", "Belgium", "Ireland", "Austria", "Portugal"}
LOC_LATAM = {"Brazil", "Mexico", "Chile", "Colombia", "Peru", "Argentina"}
LOC_ASIA_EM = {"China", "Taiwan", "Korea (South)", "India", "Thailand", "Malaysia", "Indonesia", "Philippines"}


def region_loc(loc: str) -> str:
    if loc in LOC_NORTE_AMERICA:
        return "N. America"
    if loc in LOC_EUROPA_DEV:
        return "Europe dev."
    if loc == "United Kingdom":
        return "UK"
    if loc == "Japan":
        return "Japan"
    if loc in LOC_LATAM:
        return "LatAm"
    if loc in LOC_ASIA_EM:
        return "Asia EM"
    return "Otros"


def acwi_exacto(regiones: list[str]):
    """({region: %}, fecha de holdings, n acciones) del iShares ACWI, o None si no se pudo.

    Controles antes de aceptarlo: mas de 1.500 acciones, N. America entre 55% y 78%, y que
    no aparezca una region que el cuadro no tiene. Si algo falla devuelve None y el que
    llama conserva el ACWI anterior: mejor un dato de la semana pasada que uno roto.
    """
    try:
        import fetch_passive_geo as F          # mismo directorio (scripts/)
        as_of, n, total, por_pais = F.bajar(ACWI_URL, "Weight (%)")
    except Exception as e:  # noqa: BLE001
        print(f"  AVISO ACWI: no pude bajar los holdings de iShares ({type(e).__name__}: {e})")
        return None
    out = {r: 0.0 for r in regiones}
    for loc, w in por_pais.items():
        r = region_loc(loc)
        if r not in out:
            print(f"  AVISO ACWI: region '{r}' no esta en el cuadro; no se usa")
            return None
        out[r] += w / total * 100
    if n < 1500 or not (55 <= out.get("N. America", 0) <= 78):
        print(f"  AVISO ACWI: archivo sospechoso ({n} acciones, N. America {out.get('N. America', 0):.1f}%); no se usa")
        return None
    out = {r: round(v, 2) for r, v in out.items()}
    mayor = max(out, key=out.get)
    out[mayor] = round(out[mayor] + (100 - sum(out.values())), 2)   # redondeo: que sume 100
    return out, as_of, n


# Fondos cuya region es la misma por DEFINICION del indice (no se mira el pais de cada posicion):
# ILF = S&P Latin America 40 (su CSV trae un "Sweden" suelto), ARGT, 4BRZ, HEWJ (= EWJ, el CSV dice
# "United States" porque el fondo tiene el ETF listado en NYSE), MAGS (Magnificent 7).
FORZAR_REGION = {"ILF": "LatAm", "ARGT": "LatAm", "4BRZ": "LatAm", "HEWJ": "Japan", "EWJ": "Japan", "MAGS": "N. America"}


def geografia(tk: str) -> dict[str, float]:
    """{region: % del fondo}: por definicion (FORZAR_REGION) o por el pais exacto de la ficha."""
    if tk in FORZAR_REGION:
        return {FORZAR_REGION[tk]: 100.0}
    f = json.loads((DATA / "funds" / f"{tk}.json").read_text(encoding="utf-8"))
    paises = f.get("countries") or {}
    tot = sum(paises.values()) or 100.0
    out: dict[str, float] = {}
    for code, v in paises.items():
        r = region(code, tk)
        out[r] = out.get(r, 0.0) + v / tot * 100
    return out


def pesos(canonical_dir: Path) -> dict[str, float]:
    """{ticker: % del sleeve Equity} del canonical (holdings OPEN con MV)."""
    doc = json.loads((canonical_dir / "holdings_returns.json").read_text(encoding="utf-8"))
    hs = [h for h in doc["sleeves"]["equity"]["holdings"] if (h.get("status") or "OPEN") == "OPEN" and h.get("mv_usd")]
    tot = sum(h["mv_usd"] for h in hs)
    return {h["ticker"]: h["mv_usd"] / tot * 100 for h in hs}


def canonical_hasta(fecha: str | None = None) -> Path:
    dirs = sorted(d for d in (DATA / "canonical").iterdir()
                  if d.is_dir() and (d / "holdings_returns.json").exists() and (fecha is None or d.name <= fecha))
    return dirs[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    bd = json.loads(BASE.read_text(encoding="utf-8"))
    as_of = bd.get("asOf") or bd.get("as_of")
    rows = bd["regional"]["rows"]
    base = {r["category"]: r["big"] for r in rows}
    mezcla_base = {k: v / sum(base.values()) for k, v in base.items()}

    c_base, c_hoy = canonical_hasta(as_of), canonical_hasta()
    w0, w1 = pesos(c_base), pesos(c_hoy)

    # --- Enfoque residual -------------------------------------------------------------------
    # PASIVOS: regional exacto = sum(peso x geografia del fondo), al cierre y hoy.
    # ACTIVOS: no publican su cartera; su mezcla se DEDUCE del oficial: lo que Maximus dice al cierre
    # menos lo que aportan los pasivos (exactos) a esa fecha. Hoy se aplica esa mezcla al peso activo.
    regiones = list(base)
    geo = {tk: geografia(tk) for tk in (set(w0) | set(w1)) if tk in GEO_CONOCIDA}
    def aporte(w):
        out = {r: 0.0 for r in regiones}
        for tk, wt in w.items():
            if tk in GEO_CONOCIDA:
                for r, v in geo[tk].items():
                    out[r] = out.get(r, 0.0) + wt * v / 100
        return out
    p0, p1 = aporte(w0), aporte(w1)
    peso_act0 = sum(v for tk, v in w0.items() if tk not in GEO_CONOCIDA)
    peso_act1 = sum(v for tk, v in w1.items() if tk not in GEO_CONOCIDA)
    a0 = {r: base[r] - p0.get(r, 0.0) for r in regiones}
    avisos = []
    for r, v in a0.items():
        if v < -0.3:
            avisos.append(f"{r}: el oficial de Maximus ({base[r]}) es MENOR que lo que aportan solo los pasivos ({p0[r]:.2f}); mezcla activa recortada a 0")
    a0 = {r: max(v, 0.0) for r, v in a0.items()}
    tot_a0 = sum(a0.values())
    mezcla_act = {r: v / tot_a0 for r, v in a0.items()}   # mezcla implicita de los fondos activos
    delta = {}
    mov = []
    for tk in sorted(set(w0) | set(w1)):
        d = w1.get(tk, 0.0) - w0.get(tk, 0.0)
        mov.append({"fondo": tk, "peso_cierre_pct": round(w0.get(tk, 0.0), 2), "peso_hoy_pct": round(w1.get(tk, 0.0), 2),
                    "cambio_pp": round(d, 2), "tratamiento": ("pasivo (pais exacto de la ficha)" if tk in PASIVOS else
                                    "activo con factsheet (paises de la ficha)" if tk in ACTIVOS_CON_FICHA else
                                    "activo (mezcla deducida de Maximus)")})
    hoy = {r: p1.get(r, 0.0) + peso_act1 * mezcla_act[r] for r in regiones}
    delta = {r: hoy[r] - base[r] for r in regiones}

    # ACWI exacto de iShares. Si falla: el de la corrida anterior (si era exacto) o el del base.
    acwi_nuevo = acwi_exacto(regiones)
    previo = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    if acwi_nuevo:
        acwi_reg, acwi_al, acwi_n = acwi_nuevo
        acwi_fuente = f"iShares MSCI ACWI ETF, {acwi_n} acciones por pais (Location), exacto"
    elif previo.get("acwi_al") and len(previo.get("rows", [])) == len(rows):
        acwi_reg = {x["category"]: x["acwi"] for x in previo["rows"]}
        acwi_al, acwi_fuente = previo["acwi_al"], previo.get("acwi_fuente", "") + " (corrida anterior: iShares no respondio)"
        avisos.append(f"ACWI: no se pudo actualizar, queda el de iShares al {acwi_al}")
    else:
        acwi_reg = {r["category"]: r["acwi"] for r in rows}
        acwi_al, acwi_fuente = None, "archivo base (Maximus): iShares no respondio"
        avisos.append("ACWI: no se pudo bajar de iShares, queda el del cierre de Maximus")

    nuevas = []
    for r in rows:
        big = round(r["big"] + delta.get(r["category"], 0.0), 2)
        nuevas.append({"category": r["category"], "big": big, "acwi": acwi_reg[r["category"]],
                       "big_cierre": r["big"], "cambio_pp": round(big - r["big"], 2)})
    if min(x["big"] for x in nuevas) < -0.05:
        raise SystemExit("ERROR: una region quedo negativa (" + str([(x['category'], x['big']) for x in nuevas]) + "). No se escribe.")
    # correccion de redondeo: que sume exactamente 100 (se ajusta la fila mas grande)
    ajuste = round(100 - sum(x["big"] for x in nuevas), 2)
    if abs(ajuste) > 0.1:
        raise SystemExit(f"ERROR: las regiones suman {100 - ajuste}, no 100. No se escribe.")
    max(nuevas, key=lambda x: x["big"])["big"] = round(max(nuevas, key=lambda x: x["big"])["big"] + ajuste, 2)

    out = {
        "generado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "estimado_al": c_hoy.name,
        "base_asOf": as_of,
        "base_fuente": "equity_breakdown_latest.json (Maximus, cierre de mes). Esta estimacion deja de usarse cuando asOf cambia.",
        "metodo": ("Pasivos (CSPX, DYNF, MAGS, HEWJ, ILF, ARGT, EMXC): regional EXACTO, peso del canonical x pais de la ficha "
                   "(CSV de holdings de iShares, scripts/fetch_passive_geo.py). Activos (NB, MFS, Thornburg): mezcla deducida del "
                   "oficial de Maximus al cierre (Maximus menos lo que aportan los pasivos) aplicada a su peso de hoy. "
                   "ACWI exacto de iShares (ver acwi_al). Es una ESTIMACION: lo unico no exacto es la geografia de los fondos activos."),
        "acwi_al": acwi_al,
        "acwi_fuente": acwi_fuente,
        "cobertura_exacta_pct": round(sum(v for tk, v in w1.items() if tk in PASIVOS), 2),
        "mezcla_activos_deducida": {r: round(v * 100, 2) for r, v in mezcla_act.items()},
        "avisos": avisos,
        "pesos_cierre_canonical": c_base.name,
        "rows": nuevas,
        "totals": {"big": round(sum(x["big"] for x in nuevas), 2), "acwi": round(sum(x["acwi"] for x in nuevas), 2)},
        "movimientos": [m for m in mov if abs(m["cambio_pp"]) >= 0.05],
    }
    print(f"Regional estimado al {c_hoy.name} (base Maximus {as_of}, pesos del {c_base.name}) | ACWI: {acwi_fuente}, al {acwi_al}")
    for x in nuevas:
        print(f"  {x['category']:12} cierre {x['big_cierre']:6.2f} -> hoy {x['big']:6.2f}  ({x['cambio_pp']:+.2f} pp)   ACWI {x['acwi']}")
    print("  suma:", out["totals"]["big"], f"| exacto (pasivos): {out['cobertura_exacta_pct']}% del sleeve | mezcla activos:", out["mezcla_activos_deducida"])
    for av in avisos:
        print("  AVISO:", av)
    for m in out["movimientos"]:
        print(f"    {m['fondo']:7} {m['peso_cierre_pct']:5.2f}% -> {m['peso_hoy_pct']:5.2f}%  {m['cambio_pp']:+.2f}  [{m['tratamiento']}]")
    if a.dry_run:
        print("--dry-run: no se escribio nada")
        return
    OUT.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Escrito:", OUT)


if __name__ == "__main__":
    main()
