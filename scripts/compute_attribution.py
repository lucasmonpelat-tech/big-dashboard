"""
compute_attribution.py
======================
Computa la atribucion YTD del fondo BIG: peso x retorno por sleeve.

Output: data/attribution_ytd.json

Logica:
- Equity YTD: equity_sleeve_real.json twr_series (last index / Dec-31 index - 1)
- FI YTD:     fi_sleeve_real.json idem
- Alts YTD:   alts_sleeve_real.json twr_series idem (FIX 2026-08-18: antes
              era sum(peso_hoy * ytd_holding_propio) via alts_race.json --
              mismo bug de peso congelado/dollar-weighted que FI. Ver
              memoria bug_fi_race_frozen_weights / comentario en el codigo.)
- Cash YTD:   SOFR proxy ~5.3%/yr pro-rated por days_ytd
- Weights:    positions_latest.json (sleeve_value / total_aum)
- Gross:      sum(w * r)
- Net:        Gross - mgmt_fee_1.8%_pro_rated
- Lynk YTD:   lynk_data.json (oficial)
- Residual:   Net - Lynk YTD

Si residuo > 50bp en magnitud, hay algo mal con los inputs.

Cron: corre despues de refresh_equity/fi/alts_daily.

Usage:
    python compute_attribution.py
"""
import json
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent
import sys as _sys_anio; _sys_anio.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'scripts'))
from anio import ANIO, ANCLA_YTD, CLAVE_ANCLAS, campo as _campo_ancla

OUTPUT = ROOT / "data" / "attribution_ytd.json"

YTD_ANCHOR = ANCLA_YTD
SOFR_RATE_ANNUAL = 0.0        # 2026-10-09: el cash en Pershing NO rinde (interes real $14-17/mes, ver transacciones 'INTEREST ON FREE CREDIT BALANCES'). Antes 5.3 (SOFR) sumaba +0.03pp ficticios.
MGMT_FEE_ANNUAL = 1.8         # Lynk management fee (Lucas confirmed)

# Pesos FIJOS del mandato BIG (target 30/40/30), usados para la contribucion del
# BENCH en la tabla Alpha Attribution (pedido de Lucas, 2026-10-01). Antes el
# bench usaba 60% ACWI + 40% AGG (el 60/40 puro), que ponia 60% de peso en
# Equity y 0 en Alts: el alpha de Equity salia castigado y el de Alts inflado.
# Con los pesos del mandato cada sleeve se compara contra lo que el bench "haria"
# con el mismo peso que BIG tiene como objetivo. Son constantes a proposito: no
# se leen de las posiciones de hoy.
#   Equity       30% x ACWI YTD
#   Fixed Income 40% x AGG YTD
#   Alternatives 30% x ACWI YTD  -- mismo bench que Equity (decision de Lucas,
#                                   2026-10-01: Alts se compara contra ACWI)
#   Cash          0%
BENCH_W_EQUITY = 0.30
BENCH_W_FI = 0.40
BENCH_W_ALTS = 0.30
# 2026-12-01 (Lucas: "Alpha Attribution solo vs 40/60, sacar el 60/40"): el benchmark del cuadro
# pasa a ser el ETF AOM (40/60) en el TOTAL. Las filas (decision de Lucas, mismo dia: "alts contra
# equity, pero el final lo que marca el ETF AOM"): Equity 30% x ACWI, Fixed Income 40% x AGG,
# Alternatives 30% x ACWI. Las filas NO suman el AOM (suman 60% ACWI + 40% AGG): la diferencia
# queda en el Residual, a proposito.
BENCH_ALTS_ACWI = 1.0
BENCH_ALTS_AGG = 0.0


def load_json(path):
    return json.load(open(path, encoding="utf-8"))


def get_index(series, dt):
    for p in series:
        if p["date"] == dt:
            return p["index"]
    return None


def main():
    today = date.today()
    today_iso = today.isoformat()
    ytd_anchor_dt = date.fromisoformat(YTD_ANCHOR)
    days_ytd = (today - ytd_anchor_dt).days

    # ============ Equity YTD ============
    eq = load_json(ROOT / "data" / "equity_sleeve_real.json")["twr_series"]
    eq_anchor = get_index(eq, YTD_ANCHOR)
    eq_ytd = (eq[-1]["index"] / eq_anchor - 1) * 100 if eq_anchor else None

    # ============ FI YTD ============
    fi = load_json(ROOT / "data" / "fi_sleeve_real.json")["twr_series"]
    fi_anchor = get_index(fi, YTD_ANCHOR)
    fi_ytd = (fi[-1]["index"] / fi_anchor - 1) * 100 if fi_anchor else None

    # ============ Alts YTD ============
    # FIX 2026-08-18: antes se calculaba como sum(peso_hoy * ytd_holding_propio)
    # -- igual que el bug que arreglamos en el pie/tabla de FI (fi_race.json
    # congelado). Ponderar por el peso de HOY sobre-representa a holdings que
    # entraron tarde con buena performance (ver alts_detail mas abajo: HLGPI/
    # FLEX no existian en enero). Ahora usa la cadena TWR de alts_sleeve_real.json,
    # igual que Equity/FI -- verificado a mano contra statements reales de
    # Pershing/Carlyle (dic-25 exacto al centavo, abr/may-26 dentro de 0.1%,
    # jun-26 contra precios reales de Yahoo IBIT/GLD dentro de 0.04pp). Da
    # -4.67% YTD (vs +0.01% del metodo viejo) -- la caida real de IBIT+GLD en
    # jun-jul-2026 quedaba diluida por el peso de hoy de CALP/HLGPI, que
    # entraron despues.
    alts = load_json(ROOT / "data" / "alts_sleeve_real.json")["twr_series"]
    alts_anchor = get_index(alts, YTD_ANCHOR)
    alts_real = [p for p in alts if not p.get("interpolated")]
    alts_ytd = (alts_real[-1]["index"] / alts_anchor - 1) * 100 if alts_anchor else None

    # ============ Alts detail por holding (informativo, weighted por MV de hoy) ============
    # OJO: esto sigue siendo dollar-weighted por peso ACTUAL, NO es la fuente
    # de alts_ytd (arriba) desde el fix. Se deja solo para ver que holding
    # pesa cuanto y como le fue desde su propia compra -- no sumar
    # contribution_pp esperando que de alts_ytd, son 2 metodologias distintas
    # a proposito.
    ar = load_json(ROOT / "data" / "alts_race.json")
    holdings = [h for h in ar["holdings"] if h.get("status") != "sold"]
    total_alts_mv = sum(h["value_usd"] for h in holdings)

    alts_detail = []
    for h in sorted(holdings, key=lambda x: -x["value_usd"]):
        w = h["value_usd"] / total_alts_mv * 100
        ytd = h.get("ytd_return_pct") or 0
        contrib_pp = w * ytd / 100
        alts_detail.append({
            "ticker": h["ticker"],
            "name": h.get("name", h["ticker"]),
            "value_usd": h["value_usd"],
            "weight_pct": round(w, 2),
            "ytd_pct": round(ytd, 2) if ytd is not None else None,
            "contribution_pp": round(contrib_pp, 3),
            "source": h.get("source", "")[:60],
            "valuation_date": h.get("valuation_date", ""),
        })

    # ============ Cash YTD ============
    cash_ytd = SOFR_RATE_ANNUAL * days_ytd / 365

    # ============ Weights — positions_latest ============
    # FIX 2026-07-30: positions_latest.json viene de Pershing/NetX360 puro
    # (sync_positions_latest_from_canonical.py) -- NUNCA incluye CALP (external,
    # statement Carlyle, no esta en Pershing UGL) ni Cash (excluido a proposito
    # en el sync). Usarlo como total_aum/sleeve_mv de Alternativas subestimaba
    # ese sleeve en ~$2.77M (CALP) y hacia que Equity/FI/Alts pesaran de mas
    # sobre un AUM incompleto -- distorsionaba el residual vs Lynk. Alternatives
    # ya se computa bien mas arriba (total_alts_mv incluye CALP via alts_race.json);
    # Cash se toma del canonical positions.json (unica fuente con el cash real).
    pl = load_json(ROOT / "data" / "positions_latest.json")
    sleeve_mv = {}
    for s in ["Equity", "Fixed Income"]:
        sleeve_mv[s] = sum(
            p["value"] for p in pl["positions"]
            if p["sleeve"] == s and p.get("status") != "sold"
        )
    sleeve_mv["Alternatives"] = total_alts_mv

    canonical_dir = ROOT / "data" / "canonical"
    cash_mv = 0.0
    if canonical_dir.exists():
        snapshot_dates = sorted(p.name for p in canonical_dir.iterdir() if p.is_dir())
        for snap_date in reversed(snapshot_dates):
            pos_file = canonical_dir / snap_date / "positions.json"
            if pos_file.exists():
                canon_pos = load_json(pos_file)
                cash_mv = sum(
                    h.get("market_value_usd") or 0
                    for h in canon_pos.get("holdings", [])
                    if h.get("security_type") == "Cash"
                )
                break
    sleeve_mv["Cash"] = cash_mv

    total_aum = sleeve_mv["Equity"] + sleeve_mv["Fixed Income"] + sleeve_mv["Alternatives"] + sleeve_mv["Cash"]

    sleeves = []
    sleeve_specs = [
        ("Equity", eq_ytd),
        ("Fixed Income", fi_ytd),
        ("Alternatives", alts_ytd),
        ("Cash", cash_ytd),
    ]
    for name, ytd_pct in sleeve_specs:
        w_pct = sleeve_mv[name] / total_aum * 100
        contrib = w_pct * ytd_pct / 100
        sleeves.append({
            "name": name,
            "value_usd": round(sleeve_mv[name], 2),
            "weight_pct": round(w_pct, 2),
            "ytd_pct": round(ytd_pct, 2),
            "contribution_pp": round(contrib, 3),
        })

    gross_ytd = sum(s["contribution_pp"] for s in sleeves)
    mgmt_fee = MGMT_FEE_ANNUAL * days_ytd / 365
    net_reconstructed = gross_ytd - mgmt_fee

    # ============ Lynk YTD oficial ============
    ly = load_json(ROOT / "data" / "lynk_data.json")
    lynk_ytd = ly.get("returnYTD")
    lynk_refreshed = ly.get("refreshedAt", "")

    residual = (net_reconstructed - lynk_ytd) if lynk_ytd is not None else None

    # ============ ALPHA ATTRIBUTION vs Bench 60/40 ============
    # Decomposicion del alpha YTD por asset class:
    # - Equity: BIG_eq_contrib - 30% * ACWI_YTD
    # - FI:     BIG_fi_contrib - 40% * AGG_YTD
    # - Alts:   BIG_alts_contrib - 30% * ACWI_YTD (mismo bench que Equity)
    # - Cash:   BIG_cash_contrib (el mandato no tiene cash)
    # - Fee:    -mgmt_fee
    # - Residual: tracking error AOR + adjustments
    alpha_attribution = None
    try:
        # Cargar ACWI/AGG YTD para construir bench teorico 60/40
        bench_eq = load_json(ROOT / "data" / "equity_bench_indices.json")
        acwi_series = bench_eq["indices"]["ACWI"]["series"]
        acwi_anchor = get_index(acwi_series, YTD_ANCHOR)
        acwi_ytd = (acwi_series[-1]["index"] / acwi_anchor - 1) * 100 if acwi_anchor else None

        fi_bench = load_json(ROOT / "data" / "fi_sleeve_real.json")["agg_index_series"]
        agg_anchor = get_index(fi_bench, YTD_ANCHOR)
        agg_ytd = (fi_bench[-1]["index"] / agg_anchor - 1) * 100 if agg_anchor else None

        # Bench actual (AOR)
        bmk = load_json(ROOT / "data" / "bmk_4060.json")   # AOM (40/60), antes bmk_6040 (AOR)
        bmk_ytd = bmk["periods"]["returns"]["YTD"]

        # Helper para acceder a sleeves por nombre
        eq_dict = next(s for s in sleeves if s["name"] == "Equity")
        fi_dict = next(s for s in sleeves if s["name"] == "Fixed Income")
        alts_dict = next(s for s in sleeves if s["name"] == "Alternatives")
        cash_dict = next(s for s in sleeves if s["name"] == "Cash")

        # Contribucion del bench por componente, con los pesos FIJOS del mandato
        bench_eq_contrib = BENCH_W_EQUITY * acwi_ytd if acwi_ytd is not None else 0
        bench_fi_contrib = BENCH_W_FI * agg_ytd if agg_ytd is not None else 0
        bench_alts_ytd = (BENCH_ALTS_ACWI * acwi_ytd + BENCH_ALTS_AGG * agg_ytd) if (acwi_ytd is not None and agg_ytd is not None) else None
        bench_alts_contrib = BENCH_W_ALTS * bench_alts_ytd if bench_alts_ytd is not None else 0

        # Alpha por sleeve = BIG contrib - Bench contrib equivalente
        equity_alpha = eq_dict["contribution_pp"] - bench_eq_contrib
        fi_alpha = fi_dict["contribution_pp"] - bench_fi_contrib
        alts_alpha = alts_dict["contribution_pp"] - bench_alts_contrib
        cash_alpha = cash_dict["contribution_pp"]  # idem
        fee_alpha = -mgmt_fee  # el bench no tiene fee, somos los unicos pagando
        sum_attribution = equity_alpha + fi_alpha + alts_alpha + cash_alpha + fee_alpha
        # Residual = alpha real - sum (tracking error AOR vs 60ACWI+40AGG teorico, smoothing, etc)
        actual_alpha = (lynk_ytd - bmk_ytd) if (lynk_ytd is not None and bmk_ytd is not None) else None
        alpha_residual = (actual_alpha - sum_attribution) if actual_alpha is not None else None

        alpha_attribution = {
            "_description": "Decomposicion del alpha YTD por asset class. Benchmark 40/60 (40% ACWI / 60% AGG, ETF AOM). Contribucion del bench con pesos fijos del mandato: 30% ACWI (Equity) + 40% AGG (FI) + 30% ACWI (Alts). El TOTAL es el ETF AOM; la diferencia entre la suma de las filas y el AOM va al Residual.",
            "bench_label": "40/60 (AOM)",
            "bench_weights": {"Equity": BENCH_W_EQUITY, "Fixed Income": BENCH_W_FI, "Alternatives": BENCH_W_ALTS, "Cash": 0.0},
            "bench_ytd_aor_etf": bmk_ytd,
            "acwi_ytd": round(acwi_ytd, 3) if acwi_ytd is not None else None,
            "agg_ytd": round(agg_ytd, 3) if agg_ytd is not None else None,
            "bench_eq_contrib_pp": round(bench_eq_contrib, 3),
            "bench_fi_contrib_pp": round(bench_fi_contrib, 3),
            "bench_alts_contrib_pp": round(bench_alts_contrib, 3),
            "big_ytd": lynk_ytd,
            "alpha_ytd_total_pp": round(actual_alpha, 3) if actual_alpha is not None else None,
            "components": [
                {
                    "name": "Equity",
                    "big_contrib_pp": eq_dict["contribution_pp"],
                    "bench_contrib_pp": round(bench_eq_contrib, 3),
                    "alpha_pp": round(equity_alpha, 3),
                    "comment": f"BIG {eq_dict['weight_pct']:.1f}% @ {eq_dict['ytd_pct']:+.2f}% vs {BENCH_W_EQUITY*100:.0f}% ACWI @ {acwi_ytd:+.2f}%"
                },
                {
                    "name": "Fixed Income",
                    "big_contrib_pp": fi_dict["contribution_pp"],
                    "bench_contrib_pp": round(bench_fi_contrib, 3),
                    "alpha_pp": round(fi_alpha, 3),
                    "comment": f"BIG {fi_dict['weight_pct']:.1f}% @ {fi_dict['ytd_pct']:+.2f}% vs {BENCH_W_FI*100:.0f}% AGG @ {agg_ytd:+.2f}%"
                },
                {
                    "name": "Alternatives",
                    "big_contrib_pp": alts_dict["contribution_pp"],
                    "bench_contrib_pp": round(bench_alts_contrib, 3),
                    "alpha_pp": round(alts_alpha, 3),
                    "comment": f"BIG {alts_dict['weight_pct']:.1f}% @ {alts_dict['ytd_pct']:+.2f}% vs {BENCH_W_ALTS*100:.0f}% ACWI @ {bench_alts_ytd:+.2f}%"
                },
                {
                    "name": "Cash",
                    "big_contrib_pp": cash_dict["contribution_pp"],
                    "bench_contrib_pp": 0,
                    "alpha_pp": round(cash_alpha, 3),
                    "comment": f"BIG {cash_dict['weight_pct']:.1f}% @ {cash_dict['ytd_pct']:+.2f}% (el mandato no tiene Cash)"
                },
                {
                    "name": "Mgmt Fee",
                    "big_contrib_pp": round(-mgmt_fee, 3),
                    "bench_contrib_pp": 0,
                    "alpha_pp": round(fee_alpha, 3),
                    "comment": f"Lynk mgmt fee {MGMT_FEE_ANNUAL}%/yr (bench AOM fee 0.15% no incluido)"
                },
                {
                    "name": "Nuestro Cálculo (NET)",
                    "big_contrib_pp": round(net_reconstructed, 3),
                    "bench_contrib_pp": None,
                    "alpha_pp": None,
                    "is_subtotal": True,
                    "comment": f"Suma Equity+FI+Alts+Cash+Fee = reconstruccion bottom-up (vs Lynk oficial {lynk_ytd:+.2f}%)"
                },
                {
                    "name": "Residual",
                    "big_contrib_pp": round(residual, 3) if residual is not None else None,
                    "bench_contrib_pp": None,
                    "alpha_pp": round(alpha_residual, 3) if alpha_residual is not None else None,
                    "comment": f"Nuestro calculo ({net_reconstructed:+.2f}%) - Lynk oficial ({lynk_ytd:+.2f}%), mas la diferencia entre el bench por pesos del mandato ({bench_eq_contrib + bench_fi_contrib + bench_alts_contrib:+.2f}%) y el AOM 40/60 ({bmk_ytd:+.2f}%). Explicado por: timing corte NAV, aprox yield cash, alts statement lag."
                }
            ]
        }
        print()
        print(f"=== ALPHA ATTRIBUTION YTD ===")
        print(f"  BIG YTD:        {lynk_ytd:+.2f}%")
        print(f"  Bench AOM (40/60) YTD:  {bmk_ytd:+.2f}%")
        print(f"  ALPHA TOTAL:    {actual_alpha:+.2f}pp")
        print()
        for c in alpha_attribution["components"]:
            alpha_str = f"{c['alpha_pp']:>+7.3f}pp" if c['alpha_pp'] is not None else "    N/A "
            print(f"  {c['name']:<22} alpha={alpha_str}  ({c['comment'][:70]})")
    except Exception as e:
        print(f"  WARN: alpha_attribution skipped ({e})")

    # ============ Output ============
    out = {
        "_description": "Atribucion YTD del fondo BIG: peso x retorno por sleeve. Compara contra Lynk oficial. Residuo = inputs imperfectos (otros fees Lynk, alts data lag, cash approx).",
        "refreshedAt": datetime.now().isoformat(),
        "as_of_date": today_iso,
        "ytd_anchor": YTD_ANCHOR,
        "days_ytd": days_ytd,
        "sleeves": sleeves,
        "gross_reconstructed_pct": round(gross_ytd, 3),
        "mgmt_fee_pp": round(-mgmt_fee, 3),
        "mgmt_fee_rate_annual_pct": MGMT_FEE_ANNUAL,
        "net_reconstructed_pct": round(net_reconstructed, 3),
        "lynk_ytd_pct": lynk_ytd,
        "lynk_refreshed_at": lynk_refreshed,
        "residual_pp": round(residual, 3) if residual is not None else None,
        "alts_detail": alts_detail,
        "total_aum": total_aum,
        "alpha_attribution": alpha_attribution,
    }
    OUTPUT.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")

    # Log
    print(f"[{datetime.now().isoformat()}] compute_attribution -> {OUTPUT.name}")
    print(f"  days_ytd: {days_ytd}")
    for s in sleeves:
        print(f"  {s['name']:<13} w={s['weight_pct']:>6.2f}%  ytd={s['ytd_pct']:>+7.2f}%  contrib={s['contribution_pp']:>+7.3f}pp")
    print(f"  GROSS:  {gross_ytd:>+7.3f}%")
    print(f"  - fee:  {-mgmt_fee:>+7.3f}%")
    print(f"  NET:    {net_reconstructed:>+7.3f}%")
    print(f"  Lynk:   {lynk_ytd:>+7.3f}%")
    print(f"  RESIDUAL: {residual:>+7.3f}pp" if residual is not None else "  RESIDUAL: n/a")


if __name__ == "__main__":
    main()
