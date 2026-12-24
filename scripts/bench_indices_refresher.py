"""
bench_indices_refresher.py
==========================
Construye series base-100 de varios indices de referencia (S&P 500, MSCI ACWI,
Nasdaq 100, MSCI World) alineadas a la MISMA grilla de fechas y la MISMA fecha
base que el equity sleeve (equity_sleeve_real.json -> twr_series).

Sirve para el grafico "Normalized Performance" estilo Koyfin: BIG Equity Sleeve
vs indices seleccionables, todos rebaseados a 100 en la fecha de inception del
sleeve (primer punto de twr_series).

Logica:
  - lee las fechas de twr_series (month-ends + el punto "today")
  - baja de Yahoo el historico de cada indice cubriendo [base_date, today]
  - para cada fecha del grid toma el cierre on-or-before (asof)
  - rebasa cada serie a 100 en la primera fecha
  - mantiene exactamente las mismas fechas que el sleeve -> comparables 1:1

Inputs:
  data/equity_sleeve_real.json (grilla de fechas)
  Yahoo Finance (yfinance)

Output:
  data/equity_bench_indices.json

Usage:
    python bench_indices_refresher.py                # refresca y alarma si quedo stale
    python bench_indices_refresher.py --sin-alerta   # refresca en silencio

POR QUE EXISTE --sin-alerta (2026-09-23)
----------------------------------------
Yahoo devuelve seguido una respuesta SIN el ultimo cierre a la hora en que corre
el cron diario (09:30 ART). Paso el 18-Ago, 29-Ago, 31-Ago y 23-Sep: los tres
indices fallaron JUNTOS y devolviendo datos viejos, no un error -- cache del lado
de ellos. Las cuatro veces se arreglo corriendo esto a mano un rato despues.

O sea: que falle a la mañana no significa nada; lo que importa es si SIGUE stale
mas tarde. Entonces el cron de la mañana corre con --sin-alerta (el dato queda
protegido igual, porque el merge preserva la ultima serie buena) y el job de la
tarde -- .github/workflows/bench-indices-tarde.yml -- corre normal y es el que
alarma.

Asi se dejan de mandar cuatro falsas alarmas por mes sin perder la senal real.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).parent.parent
import sys as _sys_anio; _sys_anio.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'scripts'))
from anio import ANIO, ANCLA_YTD, CLAVE_ANCLAS, campo as _campo_ancla

SLEEVE_FILE = ROOT / "data" / "equity_sleeve_real.json"
OUTPUT_FILE = ROOT / "data" / "equity_bench_indices.json"

# Indices a graficar. ticker = simbolo Yahoo. ACWI ya esta en el sleeve file,
# pero lo incluimos aca tambien para que el grafico sea autocontenido y todas
# las series salgan de la misma fuente/fechas (consistencia 1:1).
INDICES = {
    "SP500":     {"ticker": "^GSPC", "name": "S&P 500",     "color": "#EF5350"},
    "ACWI":      {"ticker": "ACWI",  "name": "MSCI ACWI",   "color": "#64B5F6"},
    "NASDAQ100": {"ticker": "^NDX",  "name": "Nasdaq 100",  "color": "#BA68C8"},
    # MSCI World removido 2026-05-26: redundante con ACWI (la diferencia es ~11% EM
    # que el sleeve BIG sí toma — comparar contra MSCI World es castigarse en años EM+).
}


def load_grid():
    """Fechas (ISO) del equity sleeve, en orden. La primera es la base."""
    data = json.load(open(SLEEVE_FILE))
    dates = [p["date"] for p in data["twr_series"]]
    return dates


def fetch_history(ticker, start, end):
    """{date_iso: close} de Yahoo para [start, end]. {} si falla."""
    try:
        import yfinance as yf
        hist = yf.Ticker(ticker).history(start=start, end=end, auto_adjust=True)
        out = {}
        for ts, row in hist.iterrows():
            out[ts.strftime("%Y-%m-%d")] = float(row["Close"])
        return out
    except Exception as e:
        print(f"  {ticker:<8} ERROR: {str(e)[:70]}")
        return {}


def asof_close(closes, target_iso):
    """Ultimo cierre en o antes de target_iso. None si no hay."""
    candidates = [d for d in closes if d <= target_iso]
    if not candidates:
        return None
    return closes[max(candidates)]


def build_series(closes, grid):
    """Rebasea a 100 en grid[0] y devuelve [{date, index}] alineado al grid.
    Filtra NaN: yfinance devuelve puntualmente NaN a veces (rate limit / hiccup);
    si se serializa a JSON queda "NaN" literal y contamina los cálculos aguas abajo.
    """
    import math
    base = asof_close(closes, grid[0])
    if base is None or (isinstance(base, float) and (math.isnan(base) or math.isinf(base))):
        return None
    series = []
    for d in grid:
        px = asof_close(closes, d)
        if px is None:
            continue
        if isinstance(px, float) and (math.isnan(px) or math.isinf(px)):
            continue
        series.append({"date": d, "price": round(px, 4),
                       "index": round(px / base * 100, 4)})
    return series


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Refresca las series base-100 de los indices de referencia.")
    ap.add_argument("--sin-alerta", action="store_true",
                    help="No escribir la alerta si quedo stale (la decide el job de la tarde).")
    args = ap.parse_args()

    print(f"[{datetime.now().isoformat()}] Bench indices refresher...")
    grid = load_grid()
    base_date = grid[0]
    last_date = grid[-1]
    print(f"  Grid: {len(grid)} fechas, base {base_date} -> {last_date}")

    # bajamos historico con un colchon antes; politica T-1 close: NO incluir el dia actual
    # si todavia no cerro. yfinance trata `end` como exclusivo, asi que end=last_date
    # garantiza que solo bajamos cierres oficiales <= last_date - 1 dia.
    start = (datetime.fromisoformat(base_date) - timedelta(days=7)).strftime("%Y-%m-%d")
    # La grilla ya termina en T-1 (el sleeve se refresca con cierres T-1), asi que
    # end = last_date + 1 (exclusivo) incluye el cierre DE last_date sin tomar nada
    # del dia actual. (Antes: end=last_date dejaba la serie un dia habil atras.)
    end = (datetime.fromisoformat(last_date) + timedelta(days=1)).strftime("%Y-%m-%d")

    indices_out = {}
    for key, meta in INDICES.items():
        closes = fetch_history(meta["ticker"], start, end)
        if not closes:
            print(f"  {key:<10} sin datos — se omite")
            continue
        series = build_series(closes, grid)
        if not series:
            print(f"  {key:<10} no se pudo rebasear — se omite")
            continue
        indices_out[key] = {
            "name": meta["name"], "ticker": meta["ticker"],
            "color": meta["color"], "series": series,
        }
        ytd_anchor = next((p for p in series if p["date"] == ANCLA_YTD), None)
        last = series[-1]
        ytd = ((last["index"] / ytd_anchor["index"] - 1) * 100) if ytd_anchor else None
        ytd_s = f"{ytd:+.2f}%" if ytd is not None else "n/a"
        print(f"  {key:<10} {len(series)} pts  index {last['index']:.2f}  YTD {ytd_s}")

    # Merge: si un indice fallo este run, preservamos el ultimo bueno
    existing = {}
    if OUTPUT_FILE.exists():
        try:
            existing = json.load(open(OUTPUT_FILE)).get("indices", {})
        except Exception:
            pass
    merged = {**existing, **indices_out}

    # ALERTA (2026-07-27): el merge de arriba preserva series viejas en silencio.
    # Si un indice no trajo data fresca de Yahoo (o su serie preservada no llega al
    # final de la grilla), dejar constancia en data/_alerts/ — el Bench SI/YTD del
    # dashboard V2 se calcula de estas series y queda stale sin que nadie lo vea.
    stale = sorted(set(
        [k for k in INDICES if k not in indices_out] +
        [k for k, v in merged.items()
         if v.get("series") and v["series"][-1]["date"] < last_date]
    ))
    if stale and args.sin_alerta:
        # La corrida de la mañana no alarma: Yahoo suele estar atrasado a esa
        # hora y se acomoda solo. Si a la tarde sigue asi, el otro job avisa.
        print(f"  stale: {stale} — sin alerta (la decide el job de la tarde)")
    elif stale:
        detail = {k: (merged[k]["series"][-1]["date"]
                      if k in merged and merged[k].get("series") else "sin serie")
                  for k in stale}
        alerts_dir = ROOT / "data" / "_alerts"
        alerts_dir.mkdir(parents=True, exist_ok=True)
        alert_file = alerts_dir / f"bench_indices_stale_{datetime.now().date()}.json"
        with open(alert_file, "w", encoding="utf-8") as f:
            json.dump({
                "date": str(datetime.now().date()),
                "source": "bench_indices_refresher.py",
                "error": f"Yahoo no devolvio data fresca para: {', '.join(stale)}. "
                         "Se preservo la ultima serie buena; el Bench SI/YTD equity del dashboard V2 queda stale.",
                "accion": "Correr scripts/bench_indices_refresher.py manualmente y revisar yfinance / rate limit.",
                "indices_last_date": detail,
                "expected_last_date": last_date,
            }, f, indent=2, ensure_ascii=False)
        print(f"  ALERTA stale -> {alert_file.name}: {stale}")

    out = {
        "_description": "Series base-100 de indices de referencia alineadas a la grilla y fecha base del equity sleeve. Alimenta el grafico Normalized Performance.",
        "refreshedAt": datetime.now().isoformat(),
        "source": "Yahoo Finance via bench_indices_refresher.py",
        "base_date": base_date,
        "indices": merged,
    }
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(f"\nSaved: {OUTPUT_FILE}  ({len(merged)} indices)")


if __name__ == "__main__":
    main()
