"""
Transform: 4 sources -> data/canonical/YYYY-MM-DD/benchmark_comparison.json

Combina 3 comparisons con TODO ya alineado y con stats calculados:
  1. Total BIG vs 60/40 (Lynk NAV vs AOR ETF)
  2. Equity sleeve vs ACWI (equity_sleeve_real.json)
  3. FI sleeve vs AGG (fi_sleeve_real.json)

Cada comparison provee:
  - series: list de {date, portfolio, benchmark, alpha_bp} alineadas + rebased a 100
  - returns: {1M, 3M, 6M, YTD, LTM, SI} para portfolio y benchmark + alpha_bp
  - stats: tracking_error, info_ratio, sharpe, beta, correlation

Data alignment strategy:
  - Intersect fechas entre portfolio y benchmark
  - Rebase ambos a 100 en la primera fecha común
  - Forward-fill missing values del benchmark (weekends/holidays donde port tiene y bench no)

Fuentes (leídas del dashboard viejo, se mantienen):
  - data/lynk_nav_series.json  (BIG total NAV desde Lynk)
  - data/bmk_6040.json         (AOR ETF proxy 60/40)
  - data/equity_sleeve_real.json  (equity TWR + ACWI pareado)
  - data/fi_sleeve_real.json      (FI TWR + AGG pareado)
"""
from __future__ import annotations
import argparse
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

from dashboard_v2.canonical.schemas import SCHEMA_VERSION
from dashboard_v2.transform._common import ROOT, utc_now_iso, relpath_from_root

DATA_DIR = ROOT / "data"
CANONICAL_DIR = DATA_DIR / "canonical"

# Trading days per year para annualización
TRADING_DAYS = 252

# La serie de NAV de Lynk no se lee directo: se pide por scripts/lynk_series.py,
# que aplica las correcciones de data/lynk_puntos_malos.json.
#
# POR QUÉ (2026-09-17)
# --------------------
# Lynk reescribió el NAV del 12-Ago-2026 un mes después de publicarlo: pasó de
# 106.861 a 103.215 el 14-Sep. Eso mete un -3.41% y un +3.63% que nunca
# ocurrieron, y como las stats de acá salen de retornos DIARIOS, se propagaba a
# todo el tab Benchmark:
#
#     Vol Portfolio    6.72%  ->  4.95%
#     Tracking Error   8.55%  ->  7.30%
#     Sharpe           0.891  ->  1.193
#     Correlation      0.421  ->  0.565
#
# El valor correcto no es criterio nuestro: el CAV oficial de ProCapital dice
# 106.861 para esa fecha, con % Change 0.00%.
#
# La corrección vive en UN solo lugar porque siete scripts leen esta serie, uno
# de ellos el Excel que va al administrador. Un parche por consumidor garantiza
# que el próximo script nazca con el dato sucio.
from scripts.lynk_series import cargar_serie as _cargar_serie_lynk, describir


# ============================================================
# ALIGNMENT HELPERS
# ============================================================
def _series_to_date_map(series, value_key: str = "value") -> dict[str, float]:
    """Convierte lista de {date, X} a dict {date: X}."""
    out = {}
    for pt in series:
        d = pt.get("date")
        v = pt.get(value_key)
        if d and v is not None and not (isinstance(v, float) and math.isnan(v)):
            out[d] = float(v)
    return out


def _intersect_and_rebase(port_map: dict, bench_map: dict) -> tuple[list[str], list[float], list[float]]:
    """
    Alinea 2 series por fechas comunes, forward-fill si benchmark tiene gaps.
    Rebasa ambas a 100 en la primera fecha común.

    Retorna: (dates_ordenadas, port_rebased, bench_rebased).
    """
    port_dates = sorted(port_map.keys())
    if not port_dates:
        return [], [], []

    # Fechas del bench en orden
    bench_dates = sorted(bench_map.keys())
    bench_dates_set = set(bench_dates)

    # Forward-fill del bench: si port tiene fecha X pero bench no, usar el ultimo bench conocido
    aligned_dates = []
    port_vals = []
    bench_vals = []
    last_bench = None
    bench_idx = 0
    for d in port_dates:
        # Avanzar last_bench hasta el ultimo dia <= d
        while bench_idx < len(bench_dates) and bench_dates[bench_idx] <= d:
            last_bench = bench_map[bench_dates[bench_idx]]
            bench_idx += 1
        if last_bench is None:
            continue  # port empieza antes que bench
        aligned_dates.append(d)
        port_vals.append(port_map[d])
        bench_vals.append(last_bench)

    if not aligned_dates:
        return [], [], []

    # Rebase a 100 en la primera fecha comun
    port_base = port_vals[0]
    bench_base = bench_vals[0]
    if port_base == 0 or bench_base == 0:
        return [], [], []

    port_rebased = [v / port_base * 100 for v in port_vals]
    bench_rebased = [v / bench_base * 100 for v in bench_vals]

    return aligned_dates, port_rebased, bench_rebased


# ============================================================
# RETURN CALCULATIONS
# ============================================================
def _return_between(series_map: dict, d0: str, d1: str) -> float | None:
    """Return % entre d0 y d1. None si alguno falta."""
    v0 = series_map.get(d0)
    v1 = series_map.get(d1)
    if v0 is None or v1 is None or v0 == 0:
        return None
    return (v1 / v0 - 1) * 100


def _find_ref_date(series_map: dict, target: str) -> str | None:
    """Busca el ultimo dia <= target en series_map. Retorna la key o None."""
    dates = sorted(series_map.keys())
    prev = None
    for d in dates:
        if d > target:
            return prev
        prev = d
    return prev


def _returns_by_period(port_map: dict, bench_map: dict, as_of: str) -> dict:
    """Calcula returns 1M, 3M, 6M, YTD, LTM, SI para portfolio y benchmark."""
    if not port_map:
        return {}

    dates_sorted = sorted(port_map.keys())
    inception = dates_sorted[0]
    latest = dates_sorted[-1]

    # 2026-12-23 (Lucas: "YTD no veo actualizado BIG"). Cuando el benchmark queda atras del
    # portfolio -- Yahoo sin el ultimo cierre; el 22-Dic-2026 directamente no publico ese dia
    # para ningun ETF -- el retorno del PORTFOLIO se mide igual hasta su ultimo dato: es el NAV
    # oficial y no puede quedar frenado por un proveedor de precios (el 23-Dic la tabla mostraba
    # BIG YTD +0,15% cuando Lynk decia +0,33%). El benchmark se mide hasta su ultimo cierre
    # disponible y se informa esa fecha en "bench_hasta" para que el front lo aclare.
    # (El 16-Dic se habia resuelto midiendo los dos hasta la fecha comun: dejaba a BIG atrasado.)
    bench_hasta = _find_ref_date(bench_map, latest) if bench_map else None
    if bench_hasta and bench_hasta < latest:
        print(f"  AVISO: benchmark llega hasta {bench_hasta}, portfolio hasta {latest}; "
              f"el benchmark se muestra a su ultimo cierre")

    as_of_dt = datetime.strptime(latest, "%Y-%m-%d").date()

    periods = {
        "1M": (as_of_dt - timedelta(days=30)).isoformat(),
        "3M": (as_of_dt - timedelta(days=91)).isoformat(),
        "6M": (as_of_dt - timedelta(days=182)).isoformat(),
        # FIX 2026-09-25: la referencia del YTD es el ULTIMO punto del año
        # anterior (31-Dic), no el 1-Ene. Con "01-01" _find_ref_date caia en el
        # punto del 1-Ene, que en las series de sleeve es INTERPOLADO (feriado)
        # -- un valor inventado entre el 31-Dic y el 2-Ene. Por eso el KPI del
        # tab (Equity 7.77%) no coincidia con la atribucion (7.69%), que si
        # usa el 31-Dic.
        "YTD": date(as_of_dt.year - 1, 12, 31).isoformat(),
        "LTM": (as_of_dt - timedelta(days=365)).isoformat(),
        "SI": inception,
    }

    out = {}
    for period, ref_target in periods.items():
        ref_port = _find_ref_date(port_map, ref_target)
        ref_bench = _find_ref_date(bench_map, ref_target)
        p_ret = _return_between(port_map, ref_port, latest) if ref_port else None
        # el bench puede no tener punto exacto en `latest` (feriado): ultimo <= latest
        b_ret = _return_between(bench_map, ref_bench, bench_hasta) if (ref_bench and bench_hasta) else None
        alpha_bp = (
            (p_ret - b_ret) * 100 if (p_ret is not None and b_ret is not None) else None
        )
        out[period] = {
            "portfolio_pct": round(p_ret, 2) if p_ret is not None else None,
            "benchmark_pct": round(b_ret, 2) if b_ret is not None else None,
            "alpha_bp": round(alpha_bp, 1) if alpha_bp is not None else None,
            "ref_date": ref_port,
            "hasta": latest,
            "bench_hasta": bench_hasta,
        }
    return out


# ============================================================
# STATS: TE, IR, Sharpe, Beta, Correlation
# ============================================================
def _daily_returns(vals: list[float]) -> list[float]:
    """Retorna daily returns simples (v[i]/v[i-1] - 1)."""
    return [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals)) if vals[i - 1] > 0]


def _mean(x): return sum(x) / len(x) if x else 0.0
def _stdev(x, ddof=1):
    if len(x) <= ddof: return 0.0
    m = _mean(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - ddof))
def _cov(x, y, ddof=1):
    if len(x) != len(y) or len(x) <= ddof: return 0.0
    mx, my = _mean(x), _mean(y)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (len(x) - ddof)


def _inicio_datos_diarios(vals: list[float], min_corrida: int = 6, tol: float = 3e-5) -> int:
    """Indice desde el cual la serie es un dato diario REAL.

    Los TWR de los sleeves se reconstruyeron con statements mensuales: hasta
    jul-2026 hay un punto real por mes y los dias del medio son una recta. En una
    recta el retorno diario es (casi) constante, asi que se busca la ULTIMA
    corrida de >= min_corrida retornos consecutivos iguales y se arranca despues.
    Una serie diaria de verdad (el NAV de Lynk) no tiene corridas asi -> 0.

    tol = 0,3 bp: la recta no es perfecta (el indice esta redondeado a 4
    decimales y la interpolacion lineal hace derivar el retorno ~0,2 bp por dia;
    medido en jul/ago-2026). Un retorno real se mueve dos ordenes mas que eso.
    """
    r = [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals)) if vals[i - 1] > 0]
    ultimo, corrida = -1, 1
    for i in range(1, len(r)):
        if abs(r[i] - r[i - 1]) < tol:
            corrida += 1
            if corrida >= min_corrida:
                ultimo = i
        else:
            corrida = 1
    return ultimo + 2 if ultimo >= 0 else 0      # +1 por el offset de r, +1 para pasar la recta


def _ventana_stats(dates: list[str], port: list[float], bench: list[float],
                   solo_cierres_reales: bool) -> tuple[list[str], list[float], list[float]]:
    """Recorta las series al tramo donde las stats de riesgo significan algo.

    FIX 2026-12-14 (pedido de Lucas). Las stats se calculaban sobre toda la
    historia y salian absurdas para los sleeves: Equity con vol 4,6% contra 12%
    de ACWI, beta 0,12, Sharpe 1,35. Dos causas:
      (a) el primer anio del sleeve es mensual interpolado (vol intra-mes = 0);
      (b) las series tienen un punto por dia CALENDARIO y los de domingo/lunes
          son sinteticos (el del benchmark, interpolado hacia el cierre que
          todavia no ocurrio), pero se anualizaba con raiz de 252.
    Para los sleeves se usan solo las etiquetas martes a sabado, que por la
    convencion "cierre X etiquetado X+1" son los cierres de lunes a viernes: un
    retorno por dia de mercado, alineado entre sleeve y benchmark.
    """
    i0 = _inicio_datos_diarios(port)
    dates, port, bench = dates[i0:], port[i0:], bench[i0:]
    if solo_cierres_reales:
        from datetime import date as _d
        keep = [i for i, d in enumerate(dates) if _d.fromisoformat(d).weekday() in (1, 2, 3, 4, 5)]
        dates = [dates[i] for i in keep]
        port = [port[i] for i in keep]
        bench = [bench[i] for i in keep]
    return dates, port, bench


def _stats(port_rebased: list[float], bench_rebased: list[float]) -> dict:
    """Calcula stats anualizados. Asume 252 trading days/year."""
    if len(port_rebased) < 30:
        return {"insufficient_data": True, "n_days": len(port_rebased)}

    port_ret = _daily_returns(port_rebased)
    bench_ret = _daily_returns(bench_rebased)
    n = min(len(port_ret), len(bench_ret))
    port_ret = port_ret[:n]
    bench_ret = bench_ret[:n]

    # Excess (portfolio - benchmark), daily
    excess = [p - b for p, b in zip(port_ret, bench_ret)]

    # Tracking Error annualized (stdev of excess * sqrt(252))
    te_daily = _stdev(excess)
    te_ann = te_daily * math.sqrt(TRADING_DAYS)

    # Info Ratio = (mean excess * 252) / TE_ann
    mean_excess_ann = _mean(excess) * TRADING_DAYS
    info_ratio = mean_excess_ann / te_ann if te_ann > 0 else 0.0

    # Sharpe (asumiendo Rf=0 para simplicidad — cash yield ~4%, ajuste marginal)
    port_mean_ann = _mean(port_ret) * TRADING_DAYS
    port_vol_ann = _stdev(port_ret) * math.sqrt(TRADING_DAYS)
    sharpe_port = port_mean_ann / port_vol_ann if port_vol_ann > 0 else 0.0

    bench_mean_ann = _mean(bench_ret) * TRADING_DAYS
    bench_vol_ann = _stdev(bench_ret) * math.sqrt(TRADING_DAYS)
    sharpe_bench = bench_mean_ann / bench_vol_ann if bench_vol_ann > 0 else 0.0

    # Beta = cov(port, bench) / var(bench)
    var_bench = _stdev(bench_ret) ** 2
    beta = _cov(port_ret, bench_ret) / var_bench if var_bench > 0 else 0.0

    # Correlation = cov / (stdev_port * stdev_bench)
    denom = _stdev(port_ret) * _stdev(bench_ret)
    corr = _cov(port_ret, bench_ret) / denom if denom > 0 else 0.0

    return {
        "n_days": n,
        "tracking_error_pct_ann": round(te_ann * 100, 2),
        "info_ratio": round(info_ratio, 3),
        "sharpe_portfolio": round(sharpe_port, 3),
        "sharpe_benchmark": round(sharpe_bench, 3),
        "beta": round(beta, 3),
        "correlation": round(corr, 3),
        "volatility_portfolio_pct_ann": round(port_vol_ann * 100, 2),
        "volatility_benchmark_pct_ann": round(bench_vol_ann * 100, 2),
    }


# ============================================================
# BUILD COMPARISONS
# ============================================================
def _build_comparison(
    port_series: list,
    port_value_key: str,
    bench_series: list,
    bench_value_key: str,
    port_name: str,
    bench_name: str,
    port_source: str,
    bench_source: str,
    correcciones: list | None = None,
    solo_cierres_reales: bool = False,
) -> dict:
    port_map = _series_to_date_map(port_series, port_value_key)
    bench_map = _series_to_date_map(bench_series, bench_value_key)
    correcciones = correcciones or []

    dates, port_rebased, bench_rebased = _intersect_and_rebase(port_map, bench_map)

    # Series aligned & rebased para el chart
    series_out = [
        {
            "date": d,
            "portfolio": round(port_rebased[i], 4),
            "benchmark": round(bench_rebased[i], 4),
            "alpha_bp": round((port_rebased[i] - bench_rebased[i]) * 100, 2),
        }
        for i, d in enumerate(dates)
    ]

    # Returns por período (usando maps ORIGINALES no rebased para precision)
    returns = _returns_by_period(port_map, bench_map, dates[-1] if dates else "")

    # Stats: solo sobre el tramo con datos diarios reales (ver _ventana_stats).
    st_dates, st_port, st_bench = _ventana_stats(dates, port_rebased, bench_rebased, solo_cierres_reales)
    stats = _stats(st_port, st_bench)
    stats["desde"] = st_dates[0] if st_dates else None
    stats["hasta"] = st_dates[-1] if st_dates else None
    stats["historia_completa"] = bool(st_dates) and bool(dates) and st_dates[0] == dates[0]

    return {
        "portfolio_name": port_name,
        "benchmark_name": bench_name,
        "portfolio_source": port_source,
        "benchmark_source": bench_source,
        "inception": dates[0] if dates else None,
        "as_of": dates[-1] if dates else None,
        "n_observations": len(dates),
        # Que quede escrito en el dato, no sólo en el código: cualquiera que lea
        # este JSON tiene que poder ver qué días no son el dato crudo de Lynk.
        "correcciones_nav": correcciones,
        "series": series_out,
        "returns": returns,
        "stats": stats,
    }


def build(as_of: str | None = None) -> dict:
    if as_of is None:
        as_of = date.today().isoformat()

    # Load 4 fuentes. La de Lynk va por el helper, que aplica las correcciones.
    lynk_series, correcciones_nav = _cargar_serie_lynk()
    if correcciones_nav:
        print("  NAV de Lynk corregido antes de calcular:")
        print(describir(correcciones_nav))
    with open(DATA_DIR / "bmk_6040.json", encoding="utf-8") as f:
        bmk = json.load(f)
    # 2026-09-30: segundo benchmark del total, 40/60 (AOM). Opcional para que
    # una falla de Yahoo en AOM no tire todo el transform.
    bmk_4060 = None
    if (DATA_DIR / "bmk_4060.json").exists():
        with open(DATA_DIR / "bmk_4060.json", encoding="utf-8") as f:
            bmk_4060 = json.load(f)
    with open(DATA_DIR / "equity_sleeve_real.json", encoding="utf-8") as f:
        eq = json.load(f)
    with open(DATA_DIR / "fi_sleeve_real.json", encoding="utf-8") as f:
        fi = json.load(f)
    # 2026-10-16: el benchmark del sleeve Alternatives es el MISMO que el de
    # Equity (ACWI), decision de Lucas (misma regla que la atribucion: 30%
    # ACWI). La serie ACWI vive en equity_sleeve_real.json; el TWR de Alts en
    # alts_sleeve_real.json (reconstruido con statements, con dias
    # interpolados). Opcional: si falta el archivo, no tira el transform.
    alts = None
    if (DATA_DIR / "alts_sleeve_real.json").exists():
        with open(DATA_DIR / "alts_sleeve_real.json", encoding="utf-8") as f:
            alts = json.load(f)

    comparisons = {
        "total_vs_6040": _build_comparison(
            port_series=lynk_series,
            port_value_key="value",
            bench_series=bmk["series"],
            bench_value_key="value",
            port_name="BIG Total (Lynk NAV)",
            bench_name="60/40 Global (AOR ETF)",
            port_source="data/lynk_nav_series.json",
            bench_source="data/bmk_6040.json",
            correcciones=correcciones_nav,
        ),
        "total_vs_4060": _build_comparison(
            port_series=lynk_series,
            port_value_key="value",
            bench_series=bmk_4060["series"],
            bench_value_key="value",
            port_name="BIG Total (Lynk NAV)",
            bench_name="40/60 Global (AOM ETF)",
            port_source="data/lynk_nav_series.json",
            bench_source="data/bmk_4060.json",
            correcciones=correcciones_nav,
        ) if bmk_4060 else None,
        "equity_vs_acwi": _build_comparison(
            port_series=eq["twr_series"],
            port_value_key="index",
            bench_series=eq["acwi_index_series"],
            bench_value_key="index",
            port_name="Equity Sleeve TWR",
            bench_name="ACWI",
            port_source="data/equity_sleeve_real.json -> twr_series",
            bench_source="data/equity_sleeve_real.json -> acwi_index_series",
            solo_cierres_reales=True,
        ),
        "alts_vs_acwi": _build_comparison(
            port_series=alts["twr_series"],
            port_value_key="index",
            bench_series=eq["acwi_index_series"],
            bench_value_key="index",
            port_name="Alternatives Sleeve TWR",
            bench_name="ACWI",
            port_source="data/alts_sleeve_real.json -> twr_series",
            bench_source="data/equity_sleeve_real.json -> acwi_index_series",
            solo_cierres_reales=True,
        ) if alts else None,
        "fi_vs_agg": _build_comparison(
            port_series=fi["twr_series"],
            port_value_key="index",
            bench_series=fi["agg_index_series"],
            bench_value_key="index",
            port_name="FI Sleeve TWR",
            bench_name="AGG (Bloomberg Global Aggregate)",
            port_source="data/fi_sleeve_real.json -> twr_series",
            bench_source="data/fi_sleeve_real.json -> agg_index_series",
            solo_cierres_reales=True,
        ),
    }

    comparisons = {k: v for k, v in comparisons.items() if v is not None}

    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": as_of,
        "generated_at": utc_now_iso(),
        "note": "Comparaciones portfolio vs benchmark con fechas alineadas y rebased 100 en fecha comun. Fixes bug del dashboard viejo (arrays x separados sin intersect ni rebase).",
        "comparisons": comparisons,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="Snapshot date. Default: hoy.")
    args = ap.parse_args()

    target = args.date or date.today().isoformat()

    print(f"\n{'=' * 70}")
    print(f"  Build benchmark_comparison.json for {target}")
    print(f"{'=' * 70}\n")

    result = build(as_of=target)

    out_dir = CANONICAL_DIR / target
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "benchmark_comparison.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print(f"  Output: {out_path}")
    print(f"  Size: {out_path.stat().st_size:,} bytes\n")

    for key, comp in result["comparisons"].items():
        print(f"  === {key} ===")
        print(f"    portfolio: {comp['portfolio_name']}")
        print(f"    benchmark: {comp['benchmark_name']}")
        print(f"    inception: {comp['inception']} -> as_of: {comp['as_of']}")
        print(f"    n_days:    {comp['n_observations']}")
        r = comp["returns"]
        print(f"    Returns:")
        for period in ["1M", "3M", "YTD", "LTM", "SI"]:
            v = r.get(period, {})
            p = v.get("portfolio_pct")
            b = v.get("benchmark_pct")
            a = v.get("alpha_bp")
            def _fmt_pct(x): return f"{x:+.2f}%" if x is not None else "  N/A "
            def _fmt_bp(x):  return f"{x:+.1f} bp" if x is not None else "  N/A"
            print(f"      {period:4s}: port={_fmt_pct(p)}  bench={_fmt_pct(b)}  alpha={_fmt_bp(a)}")
        s = comp["stats"]
        print(f"    Stats:")
        print(f"      TE_ann={s.get('tracking_error_pct_ann')}%  IR={s.get('info_ratio')}  Sharpe port={s.get('sharpe_portfolio')} bench={s.get('sharpe_benchmark')}")
        print(f"      Beta={s.get('beta')}  Corr={s.get('correlation')}  Vol port={s.get('volatility_portfolio_pct_ann')}% bench={s.get('volatility_benchmark_pct_ann')}%")
        print()


if __name__ == "__main__":
    main()
