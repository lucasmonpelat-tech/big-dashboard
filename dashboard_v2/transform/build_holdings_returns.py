"""
Transform: positions.json + pnl.json + bench indices + race -> canonical/holdings_returns.json

Metodología (Jul-2026, decidida por Lucas):
- **Holding SI return**: Pershing UGL (MWR: gl/cost). Match por CUSIP en pnl.json.
- **Holding YTD return**: PRICE return desde 31-Dic-2025 (source: equity_race.json /
  fi_race.json, ya calculado por scripts/equity_race_baha.py + fi_race_baha.py).
- **Bench SI return**: PRICE return simple desde primera compra del activo
  (price_today / price_at_first_buy - 1). NO dollar-weighted.
- **Bench YTD return**: PRICE return simple desde 31-Dic-2025 hasta hoy.
- **Alpha SI/YTD**: return_holding - return_bench.

Sources:
- data/canonical/YYYY-MM-DD/positions.json  (holdings actuales con ISIN + MV)
- data/canonical/YYYY-MM-DD/pnl.json         (taxlots UGL Pershing agrupables)
- data/holdings_returns_equity.json          (legacy — solo para buys_history histórico)
- data/holdings_returns_fixed_income.json    (idem)
- data/holdings_returns_alternatives.json    (idem)
- data/equity_bench_indices.json             (ACWI daily prices)
- data/fi_bench_indices.json                 (AGG daily prices)
- data/equity_race.json                      (holdings SI/YTD price-based via baha/yfinance)
- data/fi_race.json                          (idem)

Output:
- data/canonical/YYYY-MM-DD/holdings_returns.json — single file con equity + fi + alts,
  con MV/return correctos por holding + bench price-based por período.

Notas:
- Para holdings que no están en race (alts como CALP, HLEND, IBIT), fallback a método
  legacy dollar-weighted en Bench SI y YTD None (no anchor disponible).
"""
from __future__ import annotations
import argparse
import json
from datetime import date, datetime
from pathlib import Path

from dashboard_v2.canonical.schemas import SCHEMA_VERSION
from dashboard_v2.transform._common import ROOT, utc_now_iso, relpath_from_root

DATA_DIR = ROOT / "data"

# Anio en curso y su ancla (31-Dic del anio anterior): un solo lugar, scripts/anio.py.
import sys as _sys_anio
_sys_anio.path.insert(0, str(ROOT / "scripts"))
from anio import ANIO, ANCLA_YTD, CLAVE_ANCLAS, campo as _campo_ancla  # noqa: E402


def _cargar_isin_overrides() -> dict:
    """{ticker: isin} para los holdings que Pershing entrega sin ISIN.

    Mismo archivo que lee scripts/sync_positions_latest_from_canonical.py, para
    no tener dos mapas que puedan divergir. Ver data/isin_overrides.json.
    """
    try:
        doc = json.loads((DATA_DIR / "isin_overrides.json").read_text(encoding="utf-8"))
        return {tk: o["isin"] for tk, o in doc.get("overrides", {}).items()}
    except Exception as e:
        print(f"  WARN: no pude leer isin_overrides.json ({e}) — sigo sin overrides")
        return {}


def _cargar_pershing_ids() -> dict:
    """{ticker: numero con el que Pershing nombra la posicion}."""
    try:
        doc = json.loads((DATA_DIR / "isin_overrides.json").read_text(encoding="utf-8"))
        return {tk: o["pershing_id"] for tk, o in doc.get("overrides", {}).items()
                if o.get("pershing_id")}
    except Exception:
        return {}


_ISIN_OVERRIDES = _cargar_isin_overrides()
_PERSHING_ID = _cargar_pershing_ids()
CANONICAL_DIR = DATA_DIR / "canonical"

YTD_ANCHOR = "2026-01-01"


def _load_bench_prices(path: Path, ticker: str) -> dict[str, float]:
    """
    Retorna dict {YYYY-MM-DD: price} para el ticker del bench.
    equity_bench_indices.json: {indices: {ACWI: {series: [{date, price, index}]}}}
    fi_bench_indices.json:     idem con AGG.

    Filtra NaN — yfinance a veces devuelve NaN puntual (rate limit / data hiccup)
    y ese NaN se serializa literal en el JSON. Si dejamos el punto NaN, contamina
    el "último precio" y todos los Bench SI/YTD del widget quedan en NaN.
    """
    import math
    if not path.exists():
        return {}
    d = json.load(open(path, encoding='utf-8'))
    idx = d.get("indices", {}).get(ticker, {})
    series = idx.get("series", [])
    out = {}
    for pt in series:
        if not pt.get("date") or pt.get("price") is None:
            continue
        try:
            v = float(pt["price"])
            if math.isnan(v) or math.isinf(v):
                continue
            out[pt["date"]] = v
        except (TypeError, ValueError):
            continue
    return out


def _price_on_or_before(prices: dict, target_date: str) -> float | None:
    """Forward-fill: retorna el price en target_date o el último día hábil previo."""
    if not prices or not target_date:
        return None
    dates = sorted(prices.keys())
    prev = None
    for d in dates:
        if d > target_date:
            return prev
        prev = prices[d]
    return prev


def _agg_by_security(pnl_data: dict) -> dict:
    """Agrupa taxlots UGL por security_id. Separa pre-YTD y YTD para MWR YTD.
    Retorna dict{security_id: {
        qty, cost, mv, gl,          # totales
        buys,                       # todos los buys (para Bench DW SI)
        cost_pre_ytd, buys_ytd      # separados para MWR YTD:
                                    #   cost_pre_ytd = cost basis capital comprometido antes del 2026-01-01
                                    #   buys_ytd = list de {date, cost} de compras del año 2026
    }}
    """
    out = {}
    for t in pnl_data.get("unrealized", []):
        # Indexar por CUSIP (matchea entre positions y pnl). Fallback a security_id.
        key = t.get("cusip") or t.get("security_id")
        if not key:
            continue
        if key not in out:
            out[key] = {"qty": 0.0, "cost": 0.0, "mv": 0.0, "gl": 0.0,
                        "buys": [], "cost_pre_ytd": 0.0, "buys_ytd": []}
        out[key]["qty"] += t.get("quantity", 0) or 0
        out[key]["cost"] += t.get("current_total_cost", 0) or 0
        out[key]["mv"] += t.get("market_value", 0) or 0
        out[key]["gl"] += t.get("gain_loss", 0) or 0
        ed = t.get("entry_date")
        tc = t.get("current_total_cost")
        if ed and tc and tc > 0:
            out[key]["buys"].append({"date": ed, "cost": float(tc)})
            # Split pre-YTD / YTD
            if ed >= YTD_ANCHOR:
                out[key]["buys_ytd"].append({"date": ed, "cost": float(tc)})
            else:
                out[key]["cost_pre_ytd"] += float(tc)
    return out


def _find_position(positions_data: dict, ticker_or_name: str, isin: str = None) -> dict | None:
    """Buscar en positions.holdings por ISIN primero, después por description substring.
    Nota: usamos 30 chars para tolerar variantes menores del provider
    (ej: legacy "LAZARD GLOBAL LISTED INFRASTRUCTURE FD C" vs positions
     "LAZARD GLOBAL LISTED INFRASTRUCTURE FUND" — 30 chars coinciden).
    Con 30 chars aún evitamos false-match tipo NBPEA vs NBGMT (divergen char 24).
    """
    for h in positions_data.get("holdings", []):
        if isin and h.get("isin") == isin:
            return h
    if ticker_or_name:
        name_up = ticker_or_name.upper().strip()
        n = name_up[:30] if len(name_up) >= 30 else name_up
        for h in positions_data.get("holdings", []):
            if n in (h.get("description") or "").upper():
                return h
    return None


def _compute_bench_dw(buys: list[dict], bench_prices: dict, mv_today: float) -> tuple[float, float]:
    """
    Bench dollar-weighted return: si hubiera comprado el bench en las mismas fechas y USD
    que los buys, cuánto valdría hoy y cuál es el return.
    Returns (return_pct, bench_mv_today).
    """
    if not buys or not bench_prices:
        return None, None

    # Precio bench hoy = último precio disponible
    dates_sorted = sorted(bench_prices.keys())
    bench_today_price = bench_prices[dates_sorted[-1]]

    # Para cada buy: shares sintéticas = cost_usd / bench_price_on_date
    total_cost = 0
    total_shares_synthetic = 0
    for b in buys:
        d = b.get("date")
        cost = b.get("cost", 0) or 0
        if not d or cost <= 0:
            continue
        p = _price_on_or_before(bench_prices, d)
        if p is None or p <= 0:
            continue
        total_shares_synthetic += cost / p
        total_cost += cost

    if total_cost <= 0 or total_shares_synthetic <= 0:
        return None, None

    bench_mv_today = total_shares_synthetic * bench_today_price
    bench_return_pct = (bench_mv_today / total_cost - 1) * 100
    return round(bench_return_pct, 2), round(bench_mv_today, 2)


def _compute_bench_price_return(bench_prices: dict, anchor_date: str) -> float | None:
    """
    Price return simple: (price_today / price_at_anchor) - 1.
    Retorna % o None si falta data.
    Si anchor_date es previa al inicio de la serie (ej: activo comprado 2025-07-07
    pero ACWI series arranca 2025-07-31), usa la primera fecha disponible.
    """
    if not bench_prices or not anchor_date:
        return None
    dates_sorted = sorted(bench_prices.keys())
    if not dates_sorted:
        return None
    price_today = bench_prices[dates_sorted[-1]]
    price_anchor = _price_on_or_before(bench_prices, anchor_date)
    # Fallback: si anchor previa a la serie, usar primer precio disponible
    if price_anchor is None and anchor_date < dates_sorted[0]:
        price_anchor = bench_prices[dates_sorted[0]]
    if price_anchor is None or price_anchor <= 0 or price_today is None:
        return None
    return round((price_today / price_anchor - 1) * 100, 2)


def build_holding(h_legacy: dict, positions_data: dict, pnl_agg: dict,
                  bench_prices: dict, v0_by_isin: dict, bench_label: str,
                  race_by_isin: dict, px0_by_isin: dict | None = None) -> dict:
    """Calcula UN holding.
    - MV/cost/return_pct (SI): Pershing UGL (MWR gl/cost).
    - ytd_pct: price return desde 31-Dic-25 (source: race_by_isin[isin].ytd_return_pct).
    - bench_dw_pct (Bench SI): price return desde primera compra del activo.
    - bench_ytd_pct: price return desde 31-Dic-25 hasta hoy.
    Fallback a métodos legacy si el ISIN no está en race (alts).
    v0_by_isin: dict {isin: mv_2025_dec_31} para MWR YTD real cuando NO tenemos race YTD."""
    ticker = h_legacy.get("ticker") or ""
    name = (h_legacy.get("name") or "").strip()
    # NOTA: NO heredamos status del legacy — el script viejo tiene bugs
    # (ej: PIMCO-INC marcado CLOSED aunque tenga MV en positions).
    # Status lo derivamos abajo desde positions (fuente de verdad).
    buys = h_legacy.get("buys_history", []) or []

    # ISIN puede estar en el name (ISIN#XXX) o inferido del ticker
    isin = None
    name_upper = name.upper()
    if "ISIN#" in name_upper:
        idx = name_upper.find("ISIN#")
        isin_candidate = name_upper[idx + 5:idx + 17].strip()
        if len(isin_candidate) == 12 and isin_candidate[:2].isalpha():
            isin = isin_candidate

    # Match en positions (fuente de verdad para MV/cost + status)
    pos = _find_position(positions_data, name, isin)
    if pos is None:
        # NO esta en positions -> holding CLOSED de verdad, o legacy stale sin match
        mv = h_legacy.get("mv_usd")
        cost = h_legacy.get("cost_basis_usd")
        gl = h_legacy.get("unrealized_gl_usd")
        return_pct = h_legacy.get("return_pct")
        qty = h_legacy.get("qty")
        source_note = "legacy_fallback"
        # CLOSED de verdad (no lo tiene el portfolio)
        status = "CLOSED"
    else:
        # Match en pnl_agg por CUSIP (que sí matchea entre positions y pnl)
        # security_id de positions puede diferir del de pnl (ej: CSPX:GB vs CSTNL)
        cusip = pos.get("cusip")
        sid = pos.get("security_id")
        agg = pnl_agg.get(cusip, {}) if cusip else {}
        if not agg:
            agg = pnl_agg.get(sid, {})
        # FIX 2026-11-13: una fila de Positions con quantity == 0 es un fondo VENDIDO.
        # Pershing saca la posicion y acredita el cash el dia del trade, pero el UGL
        # (agg) la sigue listando hasta la liquidacion: 4BRZ se vendio el 13-Nov
        # (liquida el 17) y el `or` de abajo caia al UGL, dejandolo OPEN con $271.800
        # en la tabla de holdings, en el lookthrough y con su tarjeta de top 10.
        vendido = pos.get("quantity") is not None and float(pos.get("quantity") or 0) == 0.0
        mv = 0.0 if vendido else (pos.get("market_value_usd") or agg.get("mv") or h_legacy.get("mv_usd"))
        cost = agg.get("cost") or h_legacy.get("cost_basis_usd")
        gl = agg.get("gl") or (mv - cost if (mv and cost) else h_legacy.get("unrealized_gl_usd"))
        return_pct = round((gl / cost) * 100, 2) if (gl is not None and cost and cost > 0) else h_legacy.get("return_pct")
        qty = 0.0 if vendido else (pos.get("quantity") or agg.get("qty") or h_legacy.get("qty"))
        source_note = "vendido (Positions qty 0; el UGL lo lista hasta la liquidacion)" if vendido else "pershing_ugl"
        # SI aparece en positions con MV > 0 -> OPEN (ignora status del legacy que puede estar mal)
        status = "OPEN" if (mv or 0) > 0 else "CLOSED"
        # Si legacy no tiene buys_history (viene CLOSED sin history), reconstruir desde taxlots UGL
        if not buys and agg.get("buys"):
            buys = sorted(agg["buys"], key=lambda b: b["date"])
        # ISIN de positions es fuente de verdad (legacy puede tenerlo None)
        if pos.get("isin"):
            isin = pos.get("isin")

    # Ultimo recurso: los holdings que Pershing entrega SIN ISIN.
    #
    # GCRED y HLEND son feeders offshore de iCapital; el feed crudo los trae en
    # null y hasta el 2026-09-09 llegaban asi al canonical. Consecuencia: el
    # dashboard no podia cruzarlos por ISIN y caia a adivinar por el texto de la
    # descripcion, y cualquier consumidor que cruzara por ISIN los perdia sin
    # avisar.
    #
    # El identificador se declara en data/isin_overrides.json, que ademas dice
    # cual es real (HLEND) y cual es una etiqueta interna nuestra (GCRED).
    if not isin:
        isin = _ISIN_OVERRIDES.get(ticker)

    # ===== Bench SI (Jul-2026: PRICE return desde primera compra) =====
    # Nueva metodología (Lucas Jul-2026): NO dollar-weighted. Simple buy-and-hold del bench
    # desde el first_buy_date del activo.
    #   bench_si_pct = (price_today / price_at_first_buy) - 1
    # first_buy_date sale de buys_history legacy o del primer taxlot en pnl (fallback).
    first_buy_date = h_legacy.get("first_buy_date")
    if not first_buy_date and buys:
        first_buy_date = min((b["date"] for b in buys if b.get("date")), default=None)
    # 2026-12-01 (Lucas: "implementa la 2"): Bench SI vuelve a ser DOLLAR-WEIGHTED, sobre los
    # LOTES ABIERTOS. El Return SI es MV vs costo de los lotes que siguen en cartera (taxlots del
    # UGL), asi que el bench comparable es "los mismos USD, en las mismas fechas, en el benchmark".
    # La version Jul-2026 (precio del bench desde la PRIMERA compra) comparaba cosas distintas en
    # los fondos con compras repartidas o lotes viejos ya vendidos: CSPX mostraba +18,6% de bench
    # (ACWI desde Jul-2025) cuando su lote mas viejo abierto es del 31-Jul-2025 y el 40% del costo
    # entro en Abr-2026; Janus +18,6% con lotes de Feb/Abr-2026. Fallback (sin lotes): el metodo
    # anterior, precio del bench desde la primera compra.
    _lotes = []
    if pos is not None and status == "OPEN":
        _agg_b = pnl_agg.get(pos.get("cusip")) or pnl_agg.get(pos.get("security_id")) or {}
        _lotes = _agg_b.get("buys") or []
    bench_metodo = None
    bench_dw_pct = None
    if _lotes:
        bench_dw_pct, _ = _compute_bench_dw(_lotes, bench_prices, None)
        bench_metodo = "dollar-weighted sobre lotes abiertos (UGL)"
    if bench_dw_pct is None and buys and status == "OPEN":
        bench_dw_pct, _ = _compute_bench_dw(buys, bench_prices, None)
        bench_metodo = "dollar-weighted sobre buys_history"
    if bench_dw_pct is None:
        bench_dw_pct = _compute_bench_price_return(bench_prices, first_buy_date) if first_buy_date else None
        bench_metodo = "precio del bench desde la primera compra" if bench_dw_pct is not None else None
    alpha_real_pp = (
        round(return_pct - bench_dw_pct, 2)
        if (return_pct is not None and bench_dw_pct is not None)
        else None
    )

    # ===== Holding YTD (Jul-2026: PRICE return desde 31-Dic-25) =====
    # Source primaria: equity_race.json / fi_race.json (baha/yfinance price series).
    # Fallback: MWR YTD (Simple Dietz con V0 anchor) — solo si no está en race.
    ytd_pct = None
    bench_ytd_dw_pct = None
    alpha_ytd_pp = None

    ytd_metodo = None
    ytd_as_of = None
    ytd_fuente = None

    race_h = race_by_isin.get(isin) if isin else None
    px_anchor = px0_by_isin.get(isin) if isin else None
    px_hoy = (pos or {}).get("market_price_ccy")

    if px_anchor and px_hoy:
        # YTD de PRECIO contra el anchor del 31-Dic, con el MISMO precio de
        # Pershing que valua la fila (2026-10-06: antes el race iba primero, y
        # el race lee ucits_daily_nav, que podia ser un dia mas viejo que el MV
        # de la fila: el 05-Oct ILF mostraba 16% de YTD con el precio del
        # viernes y el MV del lunes, cuando el dia valia 26%). Es el retorno DEL
        # FONDO en el año, no el nuestro desde que lo compramos. Para los
        # ilíquidos el precio de Pershing es el NAV del gestor, y su price_date
        # dice a qué cierre corresponde: se guarda, porque un YTD "al 31-Ago" no
        # es al día de hoy y mostrarlo sin la fecha sería mentir.
        ytd_pct = round((float(px_hoy) / px_anchor - 1) * 100, 2)
        ytd_metodo = "precio vs anchor 31-Dic"
        # FIX 2026-10-22: la fecha es la del ULTIMO CAMBIO de precio, no la
        # price_date de hoy. Para BPCC (ETN marcado mensual) Pershing avanza la
        # price_date todos los dias con el mismo precio: decia "al 21-Oct" con
        # la marca del 30-Sep. Para un ETF liquido da la misma fecha de siempre.
        ytd_as_of = (_fecha_ultimo_cambio_precio((pos or {}).get("security_id"), px_hoy)
                     or (pos or {}).get("price_date")
                     or _dia_habil_anterior((positions_data or {}).get("as_of")))
    elif race_h is not None and race_h.get("ytd_return_pct") is not None:
        # Sin anchor propio: lo que calculo el race (misma formula, precio de
        # ucits_daily_nav / live_prices).
        ytd_pct = round(float(race_h["ytd_return_pct"]), 2)
        ytd_metodo = "precio (race)"
    elif px_hoy is None and mv is not None and _anchor_valor_31dic(isin):
        # Fondos que Pershing valua SIN precio ni fecha (HLEND, GCRED: la
        # "cantidad" es el valor en dolares) pero que SI re-marca cada tanto.
        # YTD = valor en Pershing / valor REAL al 31-Dic (statement del gestor,
        # en year_start_anchors.mv_2025_dec_31) - 1, descontando compras del
        # año. La fecha es el dia en que Pershing cambio el valor por ultima
        # vez (2026-09-25). Antes se mostraba el YTD del statement de Marzo
        # aunque Pershing ya tuviera una marca mas nueva: HLEND +0.62% (Mar)
        # cuando el valor de Pershing implicaba +1.40%, GCRED -1.92% vs ~0%.
        ent = _anchor_valor_31dic(isin)
        v0 = float(ent[_campo_ancla("mv")])
        buys_ytd_total = sum(b["cost"] for b in (agg or {}).get("buys_ytd", [])) if agg else 0.0
        if v0 + buys_ytd_total > 0:
            ytd_pct = round((mv - v0 - buys_ytd_total) / (v0 + buys_ytd_total) * 100, 2)
            ytd_metodo = "valor Pershing vs valor 31-Dic (statement)"
            ytd_as_of = _ultimo_remarcado((pos or {}).get("security_id"), mv)
            ytd_fuente = f"Pershing re-marco el valor el {ytd_as_of} · 31-Dic segun {ent.get('ytd_source')}"
    elif _statement_ytd(isin, ticker):
        # YTD declarado en el statement del gestor (GCRED, HLEND): Pershing no
        # publica precio ni fecha de valuacion para ellos, asi que no hay anchor
        # posible. Antes esto lo aplicaba el FRONT encima del canonical, y el
        # canonical, alts_race y la atribucion seguian con el MV-vs-costo de
        # abajo. Ahora vive aca: una sola fuente para todos (2026-09-24).
        ov = _statement_ytd(isin, ticker)
        ytd_pct = round(float(ov["ytd_pct"]), 2)
        ytd_metodo = "statement del gestor"
        ytd_as_of = ov.get("as_of")
        ytd_fuente = ov.get("source")
    elif h_legacy.get("ytd_pct") is not None:
        # FIX 2026-07-28: alts (CALP, HLEND, GCRED, IBIT, GLD, FLEX, HLGPI...)
        # no tienen race_by_isin (siempre {} para el sleeve alternativo, ver
        # build() mas abajo), asi que ANTES caian directo al MWR Simple Dietz
        # de abajo -- que da None para cualquier holding sin anchor en
        # year_start_anchors.json (ej HLEND/GCRED, comprados en 2025 pero sin
        # anchor cargado). El legacy holdings_returns_alternatives.json YA
        # tiene el YTD correcto (Pershing UGL via sync_alts_ugl.py / refresh_
        # holdings_returns_daily.py), simplemente nunca se leia aca. Usarlo
        # como fuente antes de recalcular con MWR.
        ytd_pct = round(float(h_legacy["ytd_pct"]), 2)
        ytd_metodo = "Pershing UGL (MV vs costo, NO es YTD de calendario)"
    elif pos and agg:
        cost_pre_ytd = agg.get("cost_pre_ytd", 0) or 0
        buys_ytd_list = agg.get("buys_ytd", [])
        buys_ytd_total = sum(b["cost"] for b in buys_ytd_list)
        has_pre_ytd_position = cost_pre_ytd > 0
        has_anchor = isin in v0_by_isin if isin else False
        if has_pre_ytd_position and not has_anchor:
            v0_real = None
            capital_ytd = 0
        elif not has_pre_ytd_position and not has_anchor:
            # Comprado en 2026 y sin NAV al 31-Dic: lo unico calculable es el
            # retorno desde la compra, que NO es el YTD del fondo. Antes se
            # mostraba igual (GAM: 0.36% "YTD" a las 2 semanas de comprarlo).
            # Mejor vacio hasta cargar el anchor (2026-09-25).
            v0_real = None
            capital_ytd = 0
            ytd_metodo = "sin anchor 31-Dic (comprado en 2026): falta el NAV del fondo al 31-Dic-25"
        else:
            v0_real = v0_by_isin.get(isin, 0) if isin else 0
            capital_ytd = v0_real + buys_ytd_total
        if capital_ytd > 0 and mv is not None:
            ytd_pct = round((mv - v0_real - buys_ytd_total) / capital_ytd * 100, 2)
            ytd_metodo = "MWR Simple Dietz (anchor de MV)"

    # ===== Bench YTD (Jul-2026: PRICE return desde 31-Dic-25) =====
    bench_ytd_dw_pct = _compute_bench_price_return(bench_prices, ANCLA_YTD)

    if ytd_pct is not None and bench_ytd_dw_pct is not None:
        alpha_ytd_pp = round(ytd_pct - bench_ytd_dw_pct, 2)

    return {
        "ticker": ticker,
        "name": name,
        "isin": isin,
        # El identificador con el que Pershing nombra la posicion. Se agrega el
        # 2026-09-09 porque para GCRED y HLEND es lo UNICO que los dos lados
        # comparten: el ISIN que les pusimos vive en nuestros archivos, pero el
        # feed crudo de posiciones los trae en null, asi que cruzar por ISIN no
        # los encuentra. Con esto el cruce es exacto contra el numero de
        # Pershing, en vez de adivinar por el texto de la descripcion.
        "pershing_id": (pos or {}).get("security_id") or _PERSHING_ID.get(ticker),
        "status": status,
        "qty": qty,
        "mv_usd": round(mv, 2) if mv is not None else None,
        "cost_basis_usd": round(cost, 2) if cost is not None else None,
        "unrealized_gl_usd": round(gl, 2) if gl is not None else None,
        "return_pct": return_pct,
        "bench_label": bench_label,
        "bench_dw_pct": bench_dw_pct,
        "bench_si_metodo": bench_metodo,
        "alpha_real_pp": alpha_real_pp,
        "ytd_pct": ytd_pct,
        # De donde salio el YTD y a que cierre corresponde. Sin esto, un YTD de
        # un iliquido parece "de hoy" cuando en realidad es del ultimo NAV que
        # publico el gestor.
        "ytd_metodo": ytd_metodo,
        "ytd_as_of": ytd_as_of,
        "ytd_fuente": ytd_fuente,
        "bench_ytd_pct": bench_ytd_dw_pct,
        "alpha_ytd_pp": alpha_ytd_pp,
        "first_buy_date": h_legacy.get("first_buy_date"),
        "n_trades": h_legacy.get("n_trades"),
        "buys_history": buys,
        "_mv_source": source_note,
    }


_ANCHOR_VALOR_CACHE = None


def _anchor_valor_31dic(isin: str | None) -> dict | None:
    """Entrada de year_start_anchors con VALOR (no precio) real al 31-Dic, para
    los fondos que Pershing valua sin precio. Solo si esta trabada."""
    global _ANCHOR_VALOR_CACHE
    if _ANCHOR_VALOR_CACHE is None:
        _ANCHOR_VALOR_CACHE = {}
        p = DATA_DIR / "year_start_anchors.json"
        if p.exists():
            for k, v in (json.load(open(p, encoding="utf-8")).get(CLAVE_ANCLAS) or {}).items():
                if v.get("anchor_locked") and not v.get(_campo_ancla("price")) and (v.get(_campo_ancla("mv")) or 0) > 0:
                    _ANCHOR_VALOR_CACHE[k] = v
    return _ANCHOR_VALOR_CACHE.get(isin or "")


def _dia_habil_anterior(iso: str | None) -> str | None:
    """Fallback de fecha: el export de Pershing es T-1 (cierre del dia habil
    anterior a la corrida). Pershing a veces no trae price_date (CSPX el
    2026-10-22, dia de una venta)."""
    if not iso:
        return None
    from datetime import date as _d, timedelta as _td
    d = _d.fromisoformat(iso) - _td(days=1)
    while d.weekday() >= 5:
        d -= _td(days=1)
    return d.isoformat()


def _fecha_ultimo_cambio_precio(security_id: str | None, px_hoy) -> str | None:
    """price_date (de Pershing) del snapshot canonical mas viejo que ya traia el
    precio de hoy, recorriendo hacia atras hasta que el precio cambia. Es la
    fecha real de la ultima marca para los iliquidos que Pershing re-precia
    mensualmente pero cuya price_date avanza a diario (BPCC)."""
    if not security_id or px_hoy is None:
        return None
    try:
        px_hoy = float(px_hoy)
    except (TypeError, ValueError):
        return None
    dirs = sorted(p.name for p in CANONICAL_DIR.iterdir() if p.is_dir())
    fecha = None
    for d in reversed(dirs):
        f = CANONICAL_DIR / d / "positions.json"
        if not f.exists():
            continue
        try:
            hs = json.load(open(f, encoding="utf-8")).get("holdings", [])
        except Exception:
            continue
        h = next((x for x in hs if (x.get("security_id") or x.get("cusip")) == security_id), None)
        if h is None or h.get("market_price_ccy") is None:
            continue
        if abs(float(h["market_price_ccy"]) - px_hoy) > 1e-6:
            break
        fecha = h.get("price_date") or fecha
    return fecha


def _ultimo_remarcado(security_id: str | None, mv_hoy: float) -> str | None:
    """Fecha del snapshot canonical en que Pershing paso a mostrar el valor
    actual de esta posicion (= ultimo re-marcado visible). Recorre los
    snapshots hacia atras hasta encontrar un valor distinto."""
    if not security_id or mv_hoy is None:
        return None
    dirs = sorted(p.name for p in CANONICAL_DIR.iterdir() if p.is_dir())
    fecha = None
    for d in reversed(dirs):
        f = CANONICAL_DIR / d / "positions.json"
        if not f.exists():
            continue
        try:
            hs = json.load(open(f, encoding="utf-8")).get("holdings", [])
        except Exception:
            continue
        h = next((x for x in hs if (x.get("security_id") or x.get("cusip")) == security_id), None)
        if h is None:
            continue
        if abs((h.get("market_value_usd") or 0) - mv_hoy) > 0.01:
            break
        fecha = d
    return fecha


_STATEMENT_YTD_CACHE = None


def _statement_ytd(isin: str | None, ticker: str | None) -> dict | None:
    """YTD declarado en el statement del gestor (data/alts_factsheet_ytd.json).

    Se busca por ISIN y, si no, por ticker: GCRED viene del feed con isin null y
    su clave en el archivo es "GCRED-I". Los que tienen anchor (HLGPI, FLEX) no
    llegan aca: el anchor se calcula antes y le gana al override, que queda de
    respaldo."""
    global _STATEMENT_YTD_CACHE
    if _STATEMENT_YTD_CACHE is None:
        _STATEMENT_YTD_CACHE = {}
        p = DATA_DIR / "alts_factsheet_ytd.json"
        if p.exists():
            for key, ov in (json.load(open(p, encoding="utf-8")).get("overrides") or {}).items():
                if ov.get("ytd_pct") is None:
                    continue
                _STATEMENT_YTD_CACHE[key] = ov
                if ov.get("ticker"):
                    _STATEMENT_YTD_CACHE.setdefault(ov["ticker"], ov)
    return _STATEMENT_YTD_CACHE.get(isin or "") or _STATEMENT_YTD_CACHE.get(ticker or "")


def _load_year_start_prices() -> dict:
    """{isin: price_2025_dec_31} — para YTD de PRECIO (TWR del fondo).

    POR QUE (2026-09-23)
    --------------------
    Los alternativos ilíquidos no tenían YTD de calendario. Caían al `ytd_pct`
    del legacy, que sale de Pershing UGL y es MV contra COSTO: para HLGPI daba
    3.76%, que es lo que rindió DESDE QUE LO COMPRAMOS (Jun-2026), no en el año.
    El dashboard lo tapaba con un override manual de `alts_factsheet_ytd.json`
    que había que cargar a mano de cada factsheet — el de HLGPI tenía 5 meses y
    decía 5.33% cuando el real al cierre de Agosto era 11.65%.

    Ahora: si el fondo tiene `price_2025_dec_31` en year_start_anchors.json, el
    YTD se calcula precio de Pershing / ese anchor. Pershing marca al NAV oficial
    del gestor — verificado con FLEX: Franklin reporta 31.25 al 31-May y Pershing
    tiene 31.25 exacto — y publica el re-marcado apenas sale, así que el número
    se actualiza solo.

    Para fondos comprados a mitad de año Pershing NO tiene precio al 31-Dic (no
    había posición), así que el anchor se carga a mano: se despeja del factsheet
    (NAV a una fecha / (1 + YTD a esa fecha)). Va con `anchor_locked` para que el
    cron no lo pise, como el resto.
    """
    p = DATA_DIR / "year_start_anchors.json"
    if not p.exists():
        return {}
    ya = json.load(open(p, encoding='utf-8'))
    out = {}
    for isin, v in (ya.get(CLAVE_ANCLAS) or {}).items():
        px = v.get(_campo_ancla('price'))
        if px:
            out[isin] = float(px)
    return out


def _load_year_start_anchors() -> dict:
    """Retorna dict {isin: mv_2025_dec_31} para MWR YTD real cuando anchor está disponible."""
    p = DATA_DIR / "year_start_anchors.json"
    if not p.exists():
        return {}
    ya = json.load(open(p, encoding='utf-8'))
    anchors = ya.get(CLAVE_ANCLAS, {})
    out = {}
    for isin, v in anchors.items():
        mv = v.get(_campo_ancla('mv'))
        if mv is not None:
            out[isin] = float(mv)
    return out


# ============================================================
# DIVIDENDOS COBRADOS (solo ETFs: los fondos son de acumulacion)
# ============================================================
LIBRO_DIVIDENDOS = DATA_DIR / "dividendos_cobrados.json"
_TIPOS_INGRESO = ("CASH DIVIDEND", "DIVIDEND RECEIVED", "CAPITAL GAIN", "NON-RESIDENT ALIEN TAX",
                  "FOREIGN TAX", "RETURN OF CAPITAL", "SUBSTITUTE PAYMENT")


def _actualizar_libro_dividendos() -> list[dict]:
    """Mantiene data/dividendos_cobrados.json: un renglon por cada dividendo, distribucion o
    retencion que Pershing asento, con su ticker. Devuelve la lista completa.

    POR QUE (2026-12-21, Lucas: "los dividendos tienen que estar contemplados para el retorno;
    los fondos son acumulativos, es para los ETFs"). El Return por holding es valor de mercado
    contra costo (UGL de Pershing): cuando un ETF paga, el precio baja y el cobro no aparecia.
    El export de transacciones trae solo el ultimo mes, asi que cada corrida agrega lo nuevo a
    este libro y nada se pierde. Los cobros ANTERIORES al primer export (17-Jul-2026) no estan:
    se pueden cargar a mano desde el statement con "fuente": "statement" (no se pisan).
    """
    import sys as _s
    _s.path.insert(0, str(ROOT / "scripts"))
    from compute_holdings_returns import PERSHING_TO_MY as M
    por_ticker = {}
    for _k, (tk, _sl) in M.items():
        por_ticker.setdefault(tk, tk)
    try:
        libro = json.loads(LIBRO_DIVIDENDOS.read_text(encoding="utf-8"))
    except Exception:
        libro = {"_doc": "Dividendos, distribuciones y retenciones cobrados por la cuenta del fondo (Pershing). "
                         "neto_usd > 0 = cobro; < 0 = retencion (Non-Resident Alien Tax, 15%). "
                         "Lo arma build_holdings_returns en cada corrida; las filas con fuente 'statement' son manuales.",
                 "asientos": []}
    clave = lambda a: (a["fecha"], a["tipo"], round(a["neto_usd"], 2), a.get("referencia"))
    vistos = {clave(a) for a in libro["asientos"]}
    for f in sorted(CANONICAL_DIR.glob("*/transactions.json")):
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for t in doc.get("transactions", []):
            if t.get("is_trade"):
                continue
            tt = " ".join(str(t.get("transaction_type") or "").upper().split())
            net, fecha = t.get("net_amount_base_ccy"), t.get("process_date") or t.get("settlement_date")
            if not net or not fecha or not any(k in tt for k in _TIPOS_INGRESO):
                continue
            sym = t.get("symbol") or t.get("security_id") or t.get("cusip")
            tk = M[sym][0] if sym in M else por_ticker.get(sym)
            a = {"fecha": fecha, "ticker": tk, "simbolo": sym, "tipo": tt, "neto_usd": round(net, 2),
                 "referencia": t.get("reference"),
                 "nombre": " ".join(str(t.get("description") or "").split()), "fuente": "pershing"}
            if clave(a) in vistos:
                continue
            vistos.add(clave(a))
            libro["asientos"].append(a)
    libro["asientos"].sort(key=lambda a: (a["fecha"], a.get("ticker") or "", a["tipo"]))
    libro["actualizado"] = utc_now_iso()
    LIBRO_DIVIDENDOS.write_text(json.dumps(libro, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return libro["asientos"]


def _sumar_dividendos(h: dict, asientos: list[dict], anio: str) -> None:
    """Suma al holding los dividendos NETOS de retencion cobrados desde su primera compra.

    Return SI: (ganancia no realizada + dividendos netos) / costo.
    YTD: si es "precio vs ancla 31-Dic", se le suma dividendos del anio / valor de la tenencia
    actual a precio de ancla (aproximacion: usa la cantidad de hoy). Si el YTD es valor contra
    costo (comprado este anio), queda igual al Return.
    Guarda el retorno de solo precio para que se pueda ver la diferencia.
    """
    tk, desde = h.get("ticker"), h.get("first_buy_date") or ""
    mios = [a for a in asientos if a.get("ticker") == tk and a["fecha"] >= desde]
    if not mios:
        return
    neto = round(sum(a["neto_usd"] for a in mios), 2)
    neto_anio = round(sum(a["neto_usd"] for a in mios if a["fecha"][:4] == anio), 2)
    costo = h.get("cost_basis_usd")
    h["dividendos_netos_usd"] = neto
    h["dividendos_desde"] = min(a["fecha"] for a in mios)
    if costo and h.get("return_pct") is not None:
        h["return_precio_pct"] = h["return_pct"]
        h["return_pct"] = round(((h.get("unrealized_gl_usd") or 0) + neto) / costo * 100, 2)
        if h.get("bench_dw_pct") is not None:
            h["alpha_real_pp"] = round(h["return_pct"] - h["bench_dw_pct"], 2)
    if h.get("ytd_pct") is not None and neto_anio:
        h["ytd_precio_pct"] = h["ytd_pct"]
        if "anchor" in str(h.get("ytd_metodo") or "").lower() and h.get("mv_usd"):
            base = h["mv_usd"] / (1 + h["ytd_pct"] / 100)
            h["ytd_pct"] = round(h["ytd_pct"] + neto_anio / base * 100, 2)
        elif costo:
            h["ytd_pct"] = round(((h.get("unrealized_gl_usd") or 0) + neto_anio) / costo * 100, 2)
        if h.get("bench_ytd_pct") is not None:
            h["alpha_ytd_pp"] = round(h["ytd_pct"] - h["bench_ytd_pct"], 2)


# Posiciones sin mapear vistas en esta corrida (las llena el "positions sweep"). Ver
# _avisar_sin_mapear().
_SIN_MAPEAR: list[dict] = []


def _esta_mapeado(pos: dict) -> bool:
    """True si la posicion esta en el mapa de altas (PERSHING_TO_MY) por ISIN, ID o CUSIP."""
    try:
        import sys as _s
        _s.path.insert(0, str(ROOT / "scripts"))
        from compute_holdings_returns import PERSHING_TO_MY as M
    except Exception:
        return False
    return any(pos.get(k) in M for k in ("isin", "security_id", "cusip", "symbol") if pos.get(k))


def _avisar_sin_mapear(fecha: str) -> None:
    """Deja data/_alerts/fondo_sin_mapear_<fecha>.json si entro algo que nadie clasifico.
    El mail diario de alertas se lo manda a Lucas y Claude lo levanta al abrir la sesion:
    hay que PREGUNTARLE a Lucas en que sleeve va y darlo de alta (PERSHING_TO_MY en
    scripts/compute_holdings_returns.py + checklist de alta). No decidirlo solo."""
    alerta = DATA_DIR / "_alerts" / f"fondo_sin_mapear_{fecha}.json"
    vistos, unicos = set(), []
    for x in _SIN_MAPEAR:
        k = x.get("isin") or x.get("id_pershing") or x.get("nombre")
        if k not in vistos:
            vistos.add(k)
            unicos.append(x)
    if not unicos:
        # El transform corre dos veces por dia: si la primera pasada dejo una alerta que ya no
        # corresponde, se borra para que no salga el mail.
        if alerta.exists():
            alerta.unlink()
            print(f"  [alerta] {alerta.name} ya no aplica: borrada")
        return
    nombres = {"equity": "Equity", "fixed_income": "Renta Fija", "alternatives": "Alternativos"}
    alerta.parent.mkdir(parents=True, exist_ok=True)
    alerta.write_text(json.dumps({
        "date": fecha,
        "tipo": "fondo_sin_mapear",
        "issues": [
            f"ACTIVO NUEVO SIN CLASIFICAR: {x['nombre']} (USD {x['mv_usd']:,.0f}). "
            f"El sistema lo puso PROVISORIAMENTE en {nombres.get(x['sleeve_provisional'], x['sleeve_provisional'])} "
            f"adivinando por el nombre. Lucas tiene que decir en que sleeve va."
            for x in unicos
        ],
        "accion": "Preguntarle a Lucas el sleeve y darlo de alta (PERSHING_TO_MY + checklist). No decidirlo solo.",
        "detalle": unicos,
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"  [ALERTA] {len(unicos)} activo(s) sin mapear -> {alerta.name}")


def _classify_sleeve(pos: dict, equity_race: dict, fi_race: dict) -> str:
    """Retorna el sleeve del holding: 'equity', 'fixed_income', 'alternatives' o 'cash'.
    Orden de prioridad:
      1. Cash
      2. ISIN match en race JSONs (equity/fi)
      3. Alt keywords en description (BARINGS/CARLYLE/etc) — ANTES de security_type
         porque Pershing marca BPCC (private credit ETN) como "Corporate Bonds".
      4. security_type (Corporate Bonds → FI, Limited Partnerships → Alts)
      5. Fallback keywords FI (BOND/CREDIT/etc)
      6. Default: equity
    """
    if pos.get("security_type") == "Cash":
        return "cash"
    isin = pos.get("isin")
    if isin:
        if isin in equity_race: return "equity"
        if isin in fi_race:     return "fixed_income"
    desc = (pos.get("description") or "").upper()
    # Alt keywords PRIMERO — BPCC (BARINGS) es "Corporate Bonds" en Pershing pero es alt
    if any(k in desc for k in ("CARLYLE","HAMILTON LANE","GOLUB","HPS","BARINGS",
                                "FRANKLIN LEXINGTON","BLACKROCK PRIVATE","LEXINGTON",
                                "K-PEC","BXPE","CAPM","FLEX","BITCOIN","GOLD SHS",
                                "COPPER","COMMODITY","COMMODITIES",   # NB Commodities (2026-12-03)
                                "ABSOLUTE RETURN","MARKET NEUTRAL","LONG/SHORT","LONG SHORT",
                                "HEDGE FUND")):   # Jupiter GEAR (2026-12-18): por "EQUITY" caia en Equity
               #   # CPER (2026-10-05): sin esto caia en Equity
        return "alternatives"
    stype = pos.get("security_type") or ""
    if stype == "Corporate Bonds": return "fixed_income"
    if stype == "Limited Partnerships": return "alternatives"
    if any(k in desc for k in ("BOND","CREDIT","CAT BOND","LOW DURATION","EMERGING LOCAL","CLO INCOME",
                                "TENAC","TGF","MEDIUM TERM NOTE","INVESTMENT GRADE","AGG","FIXED",
               "DEBT OPPORTUNITIES")):   # MS EM Debt Opp. (2026-11-17): sin esto caia en Equity
        return "fixed_income"
    return "equity"


def _make_synthetic_legacy(pos: dict, pnl_agg: dict) -> dict:
    """Crea un dict h_legacy sintético para holdings que están en positions.json
    pero NO en el legacy holdings_returns_*.json (compras recientes).
    build_holding() consume este dict como si viniera del legacy — sacando MV/cost/GL
    de positions + reconstruyendo buys_history desde pnl taxlots.
    """
    desc = (pos.get("description") or "").strip()
    ticker = pos.get("security_id") or ""
    if ":" in ticker: ticker = ticker.split(":")[0]
    cusip = pos.get("cusip")
    sid = pos.get("security_id")
    agg = pnl_agg.get(cusip) or pnl_agg.get(sid) or {}
    buys = sorted(agg.get("buys", []), key=lambda b: b.get("date") or "") if agg else []
    first_buy = buys[0]["date"] if buys else None
    return {
        "ticker": ticker,
        "name": desc,
        "isin": pos.get("isin"),
        "status": "OPEN",
        "buys_history": buys,
        "first_buy_date": first_buy,
        "n_trades": len(buys),
        "mv_usd": pos.get("market_value_usd"),
        "cost_basis_usd": agg.get("cost") if agg else None,
        "unrealized_gl_usd": agg.get("gl") if agg else None,
        "return_pct": None,
        "qty": pos.get("quantity"),
    }


def _load_race_by_isin(path: Path) -> dict:
    """Retorna dict {isin: {si_return_pct, ytd_return_pct, first_buy_date, source}}
    desde equity_race.json / fi_race.json (source: baha/yfinance price series)."""
    if not path.exists():
        return {}
    try:
        d = json.load(open(path, encoding='utf-8'))
    except Exception:
        return {}
    out = {}
    for h in d.get("holdings", []) or []:
        isin = h.get("isin")
        if not isin:
            continue
        out[isin] = {
            "si_return_pct": h.get("si_return_pct"),
            "ytd_return_pct": h.get("ytd_return_pct"),
            "first_buy_date": h.get("first_buy_date"),
            "source": h.get("source"),
        }
    return out


def build(as_of: str) -> dict:
    _SIN_MAPEAR.clear()
    try:
        _asientos_div = [a for a in _actualizar_libro_dividendos() if a["fecha"] <= as_of]
    except Exception as _e:  # noqa: BLE001 -- sin libro los retornos quedan como antes, no se rompe
        print(f"  WARN: no pude armar el libro de dividendos ({_e}); retornos sin dividendos")
        _asientos_div = []
    # Load canonical v2
    with open(CANONICAL_DIR / as_of / "positions.json", encoding='utf-8') as f:
        positions = json.load(f)
    with open(CANONICAL_DIR / as_of / "pnl.json", encoding='utf-8') as f:
        pnl = json.load(f)
    pnl_agg = _agg_by_security(pnl)
    v0_by_isin = _load_year_start_anchors()
    px0_by_isin = _load_year_start_prices()

    # Race JSONs (SI/YTD price-based por ISIN) — Jul-2026 nueva metodología
    equity_race = _load_race_by_isin(DATA_DIR / "equity_race.json")
    fi_race = _load_race_by_isin(DATA_DIR / "fi_race.json")

    # Load legacy (solo para buys_history histórico — TODO: migrar)
    # 4to elemento: race dict por sleeve (alts no tiene race, dict vacío)
    hr_files = {
        "equity":       (DATA_DIR / "holdings_returns_equity.json", "ACWI",
                         DATA_DIR / "equity_bench_indices.json", equity_race),
        "fixed_income": (DATA_DIR / "holdings_returns_fixed_income.json", "AGG",
                         DATA_DIR / "fi_bench_indices.json", fi_race),
        "alternatives": (DATA_DIR / "holdings_returns_alternatives.json", "ACWI",
                         DATA_DIR / "equity_bench_indices.json", {}),
    }

    out = {
        "schema_version": SCHEMA_VERSION,
        "as_of": as_of,
        "generated_at": utc_now_iso(),
        "note": "Holdings con MV/return DIRECTO de Pershing UGL (canonical v2 pnl.json). Bench DW calculado desde buys_history + bench indices. Fixes bug de precio staleado del compute_holdings_returns.py viejo.",
        "sources": {
            "positions": relpath_from_root(CANONICAL_DIR / as_of / "positions.json"),
            "pnl":       relpath_from_root(CANONICAL_DIR / as_of / "pnl.json"),
        },
        "sleeves": {},
    }

    for sleeve_key, (hr_path, bench_label, bench_path, race_by_isin) in hr_files.items():
        bench_prices = _load_bench_prices(bench_path, bench_label)

        # Legacy (opcional — puede estar stale, no incluye compras recientes)
        hr = json.load(open(hr_path, encoding='utf-8')) if hr_path.exists() else {"holdings": []}

        holdings_out = []
        legacy_isins_seen = set()
        legacy_descs_seen = set()  # match por description substring para holdings sin ISIN en legacy
        legacy_tickers_seen = set()  # evita duplicar cuando un ticker tiene fila OPEN + fila CLOSED

        for h_legacy in hr.get("holdings", []):
            # Un mismo ticker puede tener una fila OPEN (posicion actual) y una fila
            # CLOSED (lote parcial vendido) en el legacy -- ambas matchean a la MISMA
            # posicion viva via _find_position(), generando un duplicado. Procesamos
            # cada ticker una sola vez (status real lo determina build_holding via
            # positions, no el status legacy que puede estar mal, ej PIMCO-INC).
            tk = h_legacy.get("ticker")
            if tk and tk in legacy_tickers_seen:
                continue
            if tk:
                legacy_tickers_seen.add(tk)
            hr_out = build_holding(h_legacy, positions, pnl_agg,
                                   bench_prices, v0_by_isin, bench_label,
                                   race_by_isin, px0_by_isin)
            # Solo incluimos OPEN (los CLOSED reales quedan fuera del widget)
            if hr_out.get("status") == "OPEN":
                holdings_out.append(hr_out)
                if hr_out.get("isin"): legacy_isins_seen.add(hr_out["isin"])
                nm = (hr_out.get("name") or "").upper().strip()
                if nm: legacy_descs_seen.add(nm[:40])

        # POSITIONS SWEEP — agregar holdings del positions.json que el legacy no tiene
        # (compras recientes: MAGS, HEWJ, etc). Clasificar cada holding al sleeve correcto
        # y crear un h_legacy sintético para pasarlo al mismo build_holding().
        for pos in positions.get("holdings", []):
            if (pos.get("market_value_usd") or 0) <= 0:
                continue
            sleeve = _classify_sleeve(pos, equity_race, fi_race)
            if sleeve != sleeve_key:
                continue
            isin = pos.get("isin")
            desc_key = (pos.get("description") or "").upper().strip()[:40]
            # Skip si ya lo procesamos vía legacy
            if isin and isin in legacy_isins_seen:
                continue
            if desc_key and desc_key in legacy_descs_seen:
                continue
            h_synth = _make_synthetic_legacy(pos, pnl_agg)
            # REGLA (Lucas, 2026-12-18): "cada vez que entra algo nuevo y no sabes donde va, me
            # escribis y yo te digo donde tiene que ir". Una posicion que llega hasta aca NO esta
            # mapeada: su sleeve sale de adivinar por el nombre (4 veces cayo mal: CPER, MS EM
            # Debt, NB Commodities, Jupiter GEAR). Se muestra igual, pero se avisa.
            # FIX 2026-12-22: falsa alarma con MS EM Debt. Pershing le cambio el nombre
            # ("...STANLEY INVST EMERGING...") y el fondo, que esta dado de alta desde el
            # 17-Nov, entro por este camino porque el cruce con el legacy es por nombre.
            # "Sin mapear" es SOLO lo que no esta en PERSHING_TO_MY (ni ISIN, ni ID, ni CUSIP).
            if _esta_mapeado(pos):
                pass
            else:
              _SIN_MAPEAR.append({
                "nombre": (pos.get("description") or "").strip(),
                "isin": pos.get("isin"), "id_pershing": pos.get("security_id"),
                "mv_usd": pos.get("market_value_usd"), "sleeve_provisional": sleeve_key,
              })
            hr_out = build_holding(h_synth, positions, pnl_agg,
                                   bench_prices, v0_by_isin, bench_label,
                                   race_by_isin, px0_by_isin)
            if hr_out.get("status") == "OPEN":
                hr_out["_mv_source"] = hr_out.get("_mv_source") or "positions_sweep"
                holdings_out.append(hr_out)
                if hr_out.get("isin"): legacy_isins_seen.add(hr_out["isin"])

        # Merge EXTERNAL holdings (data manual desde statements — no en Pershing UGL)
        # Ejemplo: CALP (Carlyle) viene con statement directo del manager.
        ext_path = DATA_DIR / "alts_external.json"
        if ext_path.exists():
            ext = json.load(open(ext_path, encoding='utf-8'))
            for eh in ext.get("holdings", []):
                if eh.get("sleeve") != sleeve_key:
                    continue
                # Ya está en holdings_out? Skip (Pershing UGL tiene prioridad si aparece)
                if any(h.get("isin") == eh.get("isin") for h in holdings_out if h.get("isin")):
                    continue
                # Calcular Bench SI (price return desde first_buy) + Bench YTD (desde 31-Dic-25)
                buys = eh.get("buys_history") or []
                first_buy_date = eh.get("first_buy_date")
                if not first_buy_date and buys:
                    first_buy_date = min((b["date"] for b in buys if b.get("date")), default=None)
                # 2026-12-01: dollar-weighted sobre las compras (igual que el resto); fallback precio desde 1a compra
                bench_dw_pct = _compute_bench_dw(buys, bench_prices, None)[0] if buys else None
                if bench_dw_pct is None:
                    bench_dw_pct = _compute_bench_price_return(bench_prices, first_buy_date) if first_buy_date else None
                alpha_real_pp = None
                if eh.get("return_pct") is not None and bench_dw_pct is not None:
                    alpha_real_pp = round(eh["return_pct"] - bench_dw_pct, 2)
                bench_ytd_pct = _compute_bench_price_return(bench_prices, ANCLA_YTD)
                alpha_ytd_pp = None
                if eh.get("ytd_pct") is not None and bench_ytd_pct is not None:
                    alpha_ytd_pp = round(eh["ytd_pct"] - bench_ytd_pct, 2)
                holdings_out.append({
                    "ticker": eh.get("ticker"),
                    "name": eh.get("name"),
                    "isin": eh.get("isin"),
                    "status": "OPEN",
                    "qty": eh.get("qty"),
                    "mv_usd": eh.get("mv_usd"),
                    "cost_basis_usd": eh.get("cost_basis_usd"),
                    "unrealized_gl_usd": eh.get("unrealized_gl_usd"),
                    "return_pct": eh.get("return_pct"),
                    "bench_label": bench_label,
                    "bench_dw_pct": bench_dw_pct,
                    "alpha_real_pp": alpha_real_pp,
                    "ytd_pct": eh.get("ytd_pct"),
                    "ytd_metodo": "statement del gestor" if eh.get("ytd_pct") is not None else None,
                    "ytd_as_of": eh.get("as_of"),
                    "ytd_fuente": eh.get("source"),
                    "bench_ytd_pct": bench_ytd_pct,
                    "alpha_ytd_pp": alpha_ytd_pp,
                    "first_buy_date": first_buy_date,
                    "buys_history": buys,
                    "_mv_source": "external_statement",
                    "_source_note": eh.get("source"),
                    "_as_of": eh.get("as_of"),
                })

        # Dividendos cobrados (ETFs): se suman al retorno del holding. Ver _sumar_dividendos.
        for _h in holdings_out:
            if (_h.get("status") or "OPEN") == "OPEN":
                _sumar_dividendos(_h, _asientos_div, as_of[:4])

        # Sort by MV desc
        holdings_out.sort(key=lambda h: h.get("mv_usd") or 0, reverse=True)

        out["sleeves"][sleeve_key] = {
            "bench_label": bench_label,
            "n_open": len(holdings_out),
            "holdings": holdings_out,
        }

    _avisar_sin_mapear(as_of)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="Snapshot date YYYY-MM-DD. Default: hoy.")
    args = ap.parse_args()

    target = args.date or date.today().isoformat()

    print(f"\n{'=' * 70}")
    print(f"  Build holdings_returns.json for {target}")
    print(f"{'=' * 70}\n")

    result = build(target)
    out_dir = CANONICAL_DIR / target
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "holdings_returns.json"
    with open(out_path, "w", encoding='utf-8') as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print(f"Output: {out_path} ({out_path.stat().st_size:,} bytes)\n")

    for skey, sdata in result["sleeves"].items():
        print(f"=== {skey} ({sdata.get('bench_label', '')}) — {sdata.get('n_open', 0)} holdings ===")
        for h in (sdata.get("holdings") or [])[:5]:
            ret = h.get("return_pct")
            bdw = h.get("bench_dw_pct")
            alpha = h.get("alpha_real_pp")
            def _fmt(v, suf="%"): return f"{v:+.2f}{suf}" if v is not None else "N/A"
            def _fmt_bp(v): return f"{v*100:+.0f} bp" if v is not None else "N/A"
            print(f"  {h['ticker']:10s} MV=${h['mv_usd']:>12,.0f}  ret={_fmt(ret):>8s}  bench_dw={_fmt(bdw):>8s}  alpha={_fmt_bp(alpha):>10s}  src={h.get('_mv_source')}")
        print()


if __name__ == "__main__":
    main()
