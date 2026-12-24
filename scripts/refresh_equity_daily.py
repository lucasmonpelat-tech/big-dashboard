"""
refresh_equity_daily.py
=======================
Recalcula SOLO el punto "today" del equity sleeve (equity_sleeve_real.json)
con precios del cierre anterior. Para el cron diario.

NO re-reconstruye desde transacciones (eso es mensual via portfolio_reconstructor
+ Excel Pershing). Solo actualiza el ultimo punto:
  - MV = qty (positions_latest, Pershing) x precio_cierre_anterior
        UCITS/4BRZ -> ucits_daily_nav.json (baha)
        ETFs       -> live_prices.json (Stooq)
  - TWR del tramo = MV_today / MV_ultimo_monthend - 1 (flow=0, sin trades intra-mes)
  - ACWI -> precio cierre anterior de Yahoo, rebaseado al primer punto

Inputs (todos en el repo o se bajan):
  data/equity_sleeve_real.json, data/ucits_daily_nav.json,
  data/live_prices.json, data/positions_latest.json, Yahoo (ACWI)

Usage:
    python refresh_equity_daily.py
"""

import json
import math
from datetime import date, datetime
from pathlib import Path
import sys as _sys
_sys.path.insert(0, str(Path(__file__).parent))
from bench_series import fetch_closes, upsert_bench_series

ROOT = Path(__file__).parent.parent
import sys as _sys_anio; _sys_anio.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'scripts'))
from anio import ANIO, ANCLA_YTD, CLAVE_ANCLAS, campo as _campo_ancla

SLEEVE_FILE = ROOT / "data" / "equity_sleeve_real.json"


def _is_valid_price(value) -> bool:
    """True si value es un numero real positivo (no None, no NaN, no Inf, no <=0).

    Guard critico: rec.get('price') puede retornar float('nan') que es TRUTHY
    en Python (`if nan:` -> True). Sin este check, NaN propaga downstream y
    rompe equity_sleeve, alts_race, attribution. Bug recurrente 2026-06-16.
    """
    if value is None:
        return False
    try:
        v = float(value)
        if math.isnan(v) or math.isinf(v) or v <= 0:
            return False
        return True
    except (TypeError, ValueError):
        return False


def _find_last_real_month_end(twr_series):
    """Busca hacia ATRAS por FECHA (no por posicion) el ultimo punto que sea
    fin de mes calendario real con mv_usd valido.

    Fix 2026-08-06: la version anterior usaba `twr[-2]` (posicion fija en el
    array), asumiendo que la serie SIEMPRE tiene exactamente "ultimo mes
    cerrado + un dia en curso". Eso se rompe en cuanto otro script
    (interpolate_equity_series.py, que corre TODOS los dias dentro de
    dashboard_v2.transform.run_all) inserta o saca puntos intermedios -- el
    ancla empieza a apuntar a un dia sintetico/interpolado en vez del ultimo
    mes real, y el error se compone dia a dia sin que nadie lo note (mismo
    patron que el bug de julio-2026, ver memoria
    bug_twr_anchor_gap_modified_dietz.md). Buscar por fecha en vez de por
    posicion es inmune a cuantos puntos haya en el medio.
    """
    for pt in reversed(twr_series):
        if _is_month_end(pt["date"]) and pt.get("mv_usd") is not None and not pt.get("interpolated"):
            return pt
    return twr_series[0] if twr_series else None


def _is_month_end(date_str):
    """True solo si date_str es el ULTIMO dia real del mes calendario.

    Bug previo (pre-2026-06-26): consideraba CUALQUIER dia -28/-29/-30/-31
    como month-end. Para meses de 31 dias (Mar/May/Jul/etc), el -28 disparaba
    un reset prematuro del anchor TWR → flow_in y twr quedaban en 0 los
    ultimos 3-4 dias del mes → audit TWR mensual rompia (721 bps en May-26).
    """
    import calendar
    y, m, d = map(int, date_str.split("-"))
    return d == calendar.monthrange(y, m)[1]


def load_daily_prices():
    """{ticker: precio_cierre_anterior} de baha (UCITS) + Stooq (ETFs)."""
    px = {}
    try:
        ud = json.load(open(ROOT / "data" / "ucits_daily_nav.json", encoding="utf-8"))
        for rec in ud.get("navs", {}).values():
            ticker = rec.get("ticker")
            nav = rec.get("nav")
            if ticker and _is_valid_price(nav):
                px[ticker] = nav
    except Exception as e:
        print(f"  ucits_daily_nav skipped: {e}")
    try:
        lp = json.load(open(ROOT / "data" / "live_prices.json", encoding="utf-8"))
        prices = lp.get("prices", lp)
        for tk, rec in prices.items():
            if isinstance(rec, dict) and _is_valid_price(rec.get("price")):
                px.setdefault(tk, rec["price"])  # baha gana sobre live_prices (ej 4BRZ)
    except Exception as e:
        print(f"  live_prices skipped: {e}")
    return px


def fetch_acwi_close():
    """Ultimo cierre VALIDO de ACWI (Yahoo). Devuelve (price, None) o (None, error).

    Guard NaN (2026-06-19): yfinance ocasionalmente retorna NaN para el ultimo
    close cuando el mercado esta abierto o hay delay. Iteramos hacia atras
    buscando el ultimo close valido (no None/NaN/<=0).
    """
    try:
        import yfinance as yf
        hist = yf.Ticker("ACWI").history(period="10d")
        if not len(hist):
            return None, "sin datos"
        # Iterar de mas reciente a mas viejo buscando un close valido
        for i in range(len(hist) - 1, -1, -1):
            close = hist["Close"].iloc[i]
            if _is_valid_price(close):
                return float(close), None
        return None, "todos los closes invalidos (NaN)"
    except Exception as e:
        return None, str(e)[:60]


def _sleeve_lookup():
    """(mapa pershing->(<ticker>,<sleeve>), mapa ticker->sleeve)."""
    import sys as _s
    _s.path.insert(0, str(ROOT / "scripts"))
    from compute_holdings_returns import PERSHING_TO_MY as M
    by_ticker = {}
    for _k, (tk, sl) in M.items():
        by_ticker.setdefault(tk, sl)
    return M, by_ticker


_QTY_CACHE = {}


def _qty_por_snapshot():
    """{fecha_snapshot: {id: qty}} de todos los canonical positions.json, con
    cada posicion indexada por security_id Y por cusip (las transacciones de
    los fondos de Luxemburgo traen el CUSIP; las posiciones, el ISIN)."""
    if _QTY_CACHE:
        return _QTY_CACHE
    for f in sorted((ROOT / "data" / "canonical").glob("*/positions.json")):
        try:
            hs = json.load(open(f, encoding="utf-8")).get("holdings", [])
        except Exception:
            continue
        m = {}
        for h in hs:
            q = h.get("quantity") or 0.0
            for k in (h.get("security_id"), h.get("cusip"), h.get("isin")):
                if k:
                    m[k] = q
        _QTY_CACHE[f.parent.name] = m
    return _QTY_CACHE


def _fecha_movimiento(t, fecha_default):
    """Primer snapshot canonical en que la cantidad de la posicion cambio por
    la cantidad del trade (tolerancia 1%). None si no se encuentra."""
    from datetime import timedelta
    sec, q = t.get("security_id"), t.get("quantity")
    if not sec or not q:
        return None
    fechas = [d for d in (t.get("trade_date"), t.get("settlement_date"), t.get("process_date")) if d]
    if not fechas:
        return None
    try:
        ini = (date.fromisoformat(min(fechas)) - timedelta(days=1)).isoformat()
        fin = (date.fromisoformat(max(fechas)) + timedelta(days=12)).isoformat()
    except ValueError:
        return None
    snaps = _qty_por_snapshot()
    dias = sorted(d for d in snaps if ini <= d <= fin)
    prev = None
    # cantidad justo antes de la ventana
    antes = [d for d in sorted(snaps) if d < ini]
    if antes:
        prev = snaps[antes[-1]].get(sec, 0.0)
    tol = max(abs(q) * 0.01, 0.01)
    for d in dias:
        cur = snaps[d].get(sec, 0.0)
        if prev is not None and abs((cur - prev) - q) <= tol:
            return d
        prev = cur
    return None


def _load_net_flows_since(anchor_date, sleeve="Equity"):
    """Flujo NETO del sleeve desde anchor_date, leido de las transacciones.

    BUGFIX 2026-08-28: antes esto era _load_buys_since(), que leia SOLO
    buys_history y no descontaba las ventas. En un rebalanceo (vender un fondo
    para comprar otro) el flujo quedaba inflado por el monto entero de la
    compra: el sistema veia plata nueva que nunca entro, el MV no crecia, y el
    TWR se desplomaba. El 2026-08-27 (venta LGLI -> compra MAGS/THOR) el indice
    de Equity mostro -10.19% en un dia y el YTD paso de +8.12% a -2.89%.

    Ahora se suma el net_amount_base_ccy de las transacciones del sleeve, con
    el signo invertido: una compra sale con net<0 (sale cash) y es flujo que
    ENTRA al sleeve; una venta sale con net>0 y es flujo que SALE. Sumar con
    signo netea todo solo, incluidos los pares "Cancel Buy".

    Se cuenta por SETTLEMENT DATE, no por trade date. Verificado con el caso
    GLD (compra 169 shares, -$65,772.64): en el trade date (05-ago) no se movio
    nada -- ni el cash ni la posicion; en el settlement (06-ago) se descontaron
    los $65,772.64 exactos Y entraron las 169 shares. Cash y posicion se mueven
    JUNTOS en el settlement, asi que no hace falta llevar registro de plata en
    transito. Los trades sin liquidar (fechas en "-") se saltean hasta que
    liquiden. Excepcion (2026-09-25): si Pershing asienta un trade con el
    settlement retro-fechado (fondos privados), manda el process_date -- ver
    el comentario en el loop.

    Returns: list de {ticker, date, cost} -- cost NEGATIVO en las ventas.
    """
    snaps = sorted((ROOT / "data" / "canonical").glob("*/transactions.json"))
    if not snaps:
        print("  WARN: no hay transactions.json canonical -- flujo = 0")
        return []
    try:
        doc = json.load(open(snaps[-1], encoding="utf-8"))
        M, by_ticker = _sleeve_lookup()
    except Exception as e:
        print(f"  WARN: no pude leer transacciones ({e}) -- flujo = 0")
        return []

    txns = doc.get("transactions", [])
    trades = [t for t in txns if t.get("is_trade")]
    if txns and not trades:
        # Pasa mientras el canonical siga generado por el parser viejo (que
        # leia columnas inexistentes y devolvia todo None). Devolver flujo 0
        # seria peor que el comportamiento anterior, asi que se cae al metodo
        # viejo -- solo compras, sin netear ventas -- avisando fuerte. En
        # cuanto el cron regenere transactions.json con el parser nuevo, entra
        # solo por el camino bueno.
        print(f"  WARN: {len(txns)} transacciones y NINGUNA reconocida como "
              f"operacion ({snaps[-1].parent.name}). Fallback al metodo viejo "
              f"(solo compras): el flujo va a quedar inflado si hubo ventas.")
        return _load_buys_since(ROOT / "data" / "holdings_returns_equity.json",
                                anchor_date)

    # FIX 2026-11-10: "Correct Buy/Sell of <CUSIP> at <px>" es la RE-REGISTRACION de
    # un trade que Pershing anula con una fila "Cancel Buy/Sell" (is_trade=True,
    # is_cancel=True, qty negativa). La fila "Correct" viene con is_trade=False y
    # sin security_id/quantity (estan en el texto), asi que antes solo se contaba
    # la anulacion: el 06-Nov-2026 la correccion de la compra de HLGPI de agosto
    # ($300,000.02 anulados, $299,999.88 re-registrados, posicion sin cambios)
    # entro al sleeve Alts como un retiro de $300k y el TWR del mes salto +3.4pp.
    # Se reconstruye cada "Correct" como un trade con el security_id y la
    # cantidad parseados del texto, para que netee contra su anulacion.
    import re as _re
    correcciones = []
    for t in txns:
        tt = str(t.get("transaction_type") or "")
        m = _re.match(r"Correct (Buy|Sell)\s+(-?[\d.]+)\s+of\s+(\S+)\s+at\s+([\d.]+)", tt)
        if t.get("is_trade") or not m:
            continue
        q = float(m.group(2))
        correcciones.append({**t, "is_trade": True, "security_id": m.group(3),
                             "quantity": q if m.group(1) == "Buy" else -abs(q),
                             "buy_sell": m.group(1).upper(), "_correccion": True})
    trades = trades + correcciones
    flows, sin_mapear = [], []
    for t in trades:
        sd = t.get("settlement_date")
        if not sd:
            continue          # no liquidado todavia
        # FIX 2026-09-25: la fecha del flujo es la fecha en que la posicion se
        # movio de verdad, que es la MAYOR entre settlement y process_date.
        # Para ETFs/UCITS son el mismo dia (verificado con GLD arriba). Pero
        # los fondos privados via Pershing (FLEX, HLGPI) se asientan semanas
        # despues con el settlement RETRO-FECHADO al dia del pedido: el 2do
        # tramo de FLEX ($130k) entro a la posicion el 08-Sep con settlement
        # "04-Ago". Filtrando por settlement caia antes del anchor del 31-Ago
        # y no se contaba en ningun mes -- y el 31-Ago tampoco, porque ese
        # dia el asiento aun no existia. Los $130k quedaron como "retorno" y
        # el YTD de Alts se inflo 1.6pp (6.44% vs 4.85%).
        pd_ = t.get("process_date") or ""
        sd = max(sd, pd_) if pd_ else sd
        # FIX 2026-09-25 (2da vuelta): ni settlement ni process_date son la
        # fecha en que la posicion cambia. Verificado contra los snapshots:
        # GLD entro el dia de settlement, FLEX y GAM el de process_date, MANEM
        # UN DIA DESPUES del process_date (compra 03-Sep, process 08, settle
        # 10, la cantidad aparecio el 09). Con cualquier fecha fija queda un
        # dia con el MV movido y el flujo no (o al reves): un pico falso del
        # tamaño del trade. La verdad esta en las posiciones: se busca el
        # primer snapshot en que la cantidad cambio por la del trade. Si no se
        # encuentra (trades sin cantidad, dos lotes el mismo dia), queda la
        # regla de arriba.
        # Las filas "Correct" son una re-registracion contable, no un movimiento de
        # posicion: _fecha_movimiento las ubicaba en la fecha del trade ORIGINAL
        # (HLGPI: 24-Ago, antes del anchor) mientras su anulacion cae el dia del
        # asiento (06-Nov) y el par dejaba un flujo de $300k huerfano. Van
        # siempre a la fecha del asiento, la misma que su "Cancel".
        if not t.get("_correccion"):
            sd = _fecha_movimiento(t, sd) or sd
        if sd <= anchor_date:
            continue          # anterior al anchor
        sec = t.get("security_id")
        tk, sl = (M.get(sec) if sec in M else (sec, by_ticker.get(sec)) if sec in by_ticker else (None, None))
        if sl != sleeve:
            if sl is None and sec:
                sin_mapear.append(f"{sec} ({str(t.get('description'))[:24]})")
            continue
        net = t.get("net_amount_base_ccy") or 0.0
        flows.append({"ticker": tk, "date": sd, "cost": -net})

    if sin_mapear:
        print(f"  WARN: {len(sin_mapear)} operacion(es) sin sleeve asignado, "
              f"NO cuentan en el flujo: {sin_mapear[:4]}")

    # --- DIVIDENDOS Y DISTRIBUCIONES (2026-12-21, pedido de Lucas: "los dividendos tienen que
    # estar contemplados para el retorno") ----------------------------------------------------
    # El retorno del sleeve es (MV_fin - MV_inicio - flujo) / base, y el flujo salia SOLO de
    # las operaciones. Cuando un ETF paga dividendo su precio baja por ese monto y la plata
    # entra a la cuenta como efectivo, FUERA del sleeve: el retorno perdia el dividendo entero.
    # En Dic-2026 fueron USD 29.098 cobrados y USD 3.290 retenidos (HEWJ, EMXC, ILF, DYNF, EWJ)
    # = 0,30% del sleeve Equity que no figuraba.
    # Se cuenta lo NETO que recibio el fondo: dividendo/distribucion menos la retencion a no
    # residentes (NRA tax, 15% por el tratado Irlanda-EEUU). Contablemente es plata que SALE del
    # sleeve hacia el cash, o sea un flujo negativo; al restarlo, el retorno sube por ese monto.
    # El activo puede ya no estar en cartera (HEWJ pago el 07-Dic, vendido el 02-Dic): el ingreso
    # es igual del sleeve que lo tuvo.
    ingresos, ing_sin_mapear = _ingresos_del_sleeve(txns, anchor_date, sleeve, M, by_ticker)
    if ingresos:
        neto = -sum(f["cost"] for f in ingresos)
        print(f"  Dividendos/distribuciones NETOS de retencion desde {anchor_date}: ${neto:+,.2f} "
              f"({len(ingresos)} asientos: {sorted({f['ticker'] for f in ingresos})}) -> suman al retorno")
    if ing_sin_mapear:
        print(f"  WARN: {len(ing_sin_mapear)} dividendo(s)/retencion(es) sin sleeve asignado, "
              f"NO cuentan: {ing_sin_mapear[:4]}")
    return flows + ingresos


# Tipos de asiento de Pershing que son INGRESO del activo (no operaciones).
_TIPOS_INGRESO = ("CASH DIVIDEND", "DIVIDEND RECEIVED", "CAPITAL GAIN", "NON-RESIDENT ALIEN TAX",
                  "FOREIGN TAX", "RETURN OF CAPITAL", "SUBSTITUTE PAYMENT", "BOND INTEREST")
_DESC_CACHE = {}


def _sec_por_descripcion():
    """{descripcion sin espacios: security_id} de todas las posiciones vistas en los canonical.
    Para los asientos que no traen simbolo (fondos mutuos): se identifican por el nombre."""
    if _DESC_CACHE:
        return _DESC_CACHE
    for f in sorted((ROOT / "data" / "canonical").glob("*/positions.json"))[-60:]:
        try:
            doc = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        for h in doc.get("holdings", []):
            d = "".join((h.get("description") or "").upper().split())
            if d and h.get("security_id"):
                _DESC_CACHE[d] = h["security_id"]
    return _DESC_CACHE


def _ingresos_del_sleeve(txns, anchor_date, sleeve, M, by_ticker):
    """Dividendos, distribuciones y retenciones del sleeve posteriores al anchor, como flujos
    {ticker, date, cost} con cost = -neto (ver el comentario en _load_net_flows_since)."""
    out, sin, vistos = [], [], set()
    for t in txns:
        if t.get("is_trade"):
            continue
        tt = " ".join(str(t.get("transaction_type") or "").upper().split())
        if not any(k in tt for k in _TIPOS_INGRESO):
            continue
        net = t.get("net_amount_base_ccy")
        fecha = t.get("process_date") or t.get("settlement_date")
        if not net or not fecha or fecha <= anchor_date:
            continue
        desc = "".join(str(t.get("description") or "").upper().split())
        # el mismo asiento puede venir repetido con espacios distintos en el nombre
        clave = (fecha, tt, round(net, 2), t.get("reference"), desc)
        if clave in vistos:
            continue
        vistos.add(clave)
        sym = t.get("symbol") or t.get("security_id") or t.get("cusip")
        tk, sl = (None, None)
        if sym in M:
            tk, sl = M[sym]
        elif sym in by_ticker:
            tk, sl = sym, by_ticker[sym]
        else:
            sec = _sec_por_descripcion().get(desc)
            if sec in M:
                tk, sl = M[sec]
        if sl is None:
            sin.append(f"{str(t.get('description'))[:28]} {tt[:22]} {net:+.2f}")
            continue
        if sl != sleeve:
            continue
        out.append({"ticker": tk, "date": fecha, "cost": -net, "ingreso": True})
    return out, sin


def _load_buys_since(holdings_file, anchor_date):
    """Lee buys_history de holdings_returns_equity.json (ya confiable, merge
    incremental + filtro PENDING CONFIRM, ver compute_holdings_returns.py),
    filtrando compras con fecha posterior a anchor_date.

    Returns: list de {ticker, date, cost}.
    """
    try:
        d = json.load(open(holdings_file, encoding="utf-8"))
    except Exception:
        return []
    out = []
    for h in d.get("holdings", []):
        for b in h.get("buys_history", []) or []:
            if b.get("date", "") > anchor_date:
                out.append({"ticker": h.get("ticker"), "date": b["date"], "cost": b["cost"]})
    return out


def _modified_dietz_return(mv_start, mv_end, flows, anchor_date, today_iso):
    """Modified Dietz ponderando cada flow por su fecha real dentro del
    periodo -- evita el sesgo de asumir que TODO el flow entro al final
    (formula previa), que se vuelve grande cuando el periodo es largo.
    Ver fix 2026-07-30 (anchor quedo pegado ~1 mes por corte de
    ucits_daily_nav.json, generando un Equity YTD deflactado ficticio).

    flows: list de {date, cost} (solo BUYS, cost positivo = entra plata).
    Returns: (return_pct_decimal, total_flow_usd).
    """
    d0 = date.fromisoformat(anchor_date)
    d1 = date.fromisoformat(today_iso)
    total_days = (d1 - d0).days
    if total_days <= 0:
        return 0.0, 0.0
    total_flow = 0.0
    weighted_flow = 0.0
    for f in flows:
        try:
            fd = date.fromisoformat(f["date"][:10])
        except Exception:
            continue
        days_remaining = (d1 - fd).days
        weight = max(0.0, min(1.0, days_remaining / total_days))
        total_flow += f["cost"]
        weighted_flow += f["cost"] * weight
    denom = mv_start + weighted_flow
    if denom <= 0:
        return 0.0, total_flow
    ret = (mv_end - mv_start - total_flow) / denom
    return ret, total_flow


def main():
    print(f"[{datetime.now().isoformat()}] Refresh equity daily...")
    data = json.load(open(SLEEVE_FILE, encoding="utf-8"))
    twr = data["twr_series"]
    acwi = data["acwi_index_series"]
    sleeve = data["sleeve_series_equity"]
    if len(twr) < 2:
        print("  twr_series muy corto, abort.")
        return

    daily_px = load_daily_prices()
    print(f"  Precios cierre anterior: {len(daily_px)} tickers")

    # qty actual de cada equity holding (Pershing positions_latest)
    pl = json.load(open(ROOT / "data" / "positions_latest.json", encoding="utf-8"))
    eq_qty = {p["ticker"]: p.get("qty") for p in pl["positions"] if p["sleeve"] == "Equity"}

    # MV today = sum(qty x precio_fresco)
    holdings_today = []
    mv_today = 0.0
    for tk, qty in eq_qty.items():
        if not qty or qty <= 0:
            continue
        px = daily_px.get(tk)
        if not _is_valid_price(px):
            # Guard NaN: si no hay precio valido, intentar fallback al ultimo MV conocido
            last_sleeve = sleeve[-1] if sleeve else {}
            last_holding = next(
                (h for h in last_sleeve.get("holdings", []) if h.get("ticker") == tk),
                None,
            )
            if last_holding and _is_valid_price(last_holding.get("mv")):
                fallback_mv = last_holding["mv"]
                fallback_px = last_holding.get("price")
                holdings_today.append({
                    "ticker": tk, "qty": qty, "price": fallback_px,
                    "mv": fallback_mv, "source": "fallback_last_known",
                })
                mv_today += fallback_mv
                print(f"  ! {tk}: sin precio fresco, fallback al ultimo MV ${fallback_mv:,.0f}")
            else:
                print(f"  WARNING: sin precio fresco NI fallback para {tk}, se omite del MV today")
            continue
        mv = qty * px
        if not _is_valid_price(mv):
            print(f"  WARNING: MV calculado NaN para {tk} (qty={qty}, px={px}), se omite")
            continue
        mv_today += mv
        holdings_today.append({"ticker": tk, "qty": qty, "price": px, "mv": mv, "source": "daily_close"})

    # Guard final: si mv_today no es valido, abort sin sobreescribir el JSON
    if not _is_valid_price(mv_today):
        print(f"  ABORT: mv_today calculado NaN/0 ({mv_today}). NO se sobreescribe el JSON.")
        return

    today_iso = date.today().isoformat()

    # Determinar ancla: el ultimo punto month-end REAL, buscado por fecha
    # (fix 2026-08-06, ver _find_last_real_month_end -- antes usaba twr[-2]
    # a ciegas, lo que dejaba de corresponder al ultimo mes real en cuanto
    # interpolate_equity_series.py insertaba/sacaba puntos intermedios).
    anchor = _find_last_real_month_end(twr)
    if anchor is None:
        print("  ABORT: no se encontro ningun anchor month-end valido en twr_series.")
        return

    # FIX 2026-07-30: Modified Dietz ponderando cada flow por su fecha real
    # (antes: comparaba qty vs un "anchor_sleeve" separado que se podia
    # quedar viejo por semanas si el refresh diario fallaba -- ej: se quedo
    # pegado por ~1 mes por el corte de ucits_daily_nav.json, generando un
    # Equity YTD deflactado el dia que volvio a andar, porque la formula
    # vieja asumia que TODO el flow acumulado en el mes entraba de una al
    # final del periodo). Ahora usa las fechas reales de
    # holdings_returns_equity.json (buys_history, ya confiable).
    days_gap = (date.fromisoformat(today_iso) - date.fromisoformat(anchor["date"])).days
    if days_gap > 5:
        print(f"  WARNING: anchor tiene {days_gap} dias de antiguedad -- revisar por que el refresh diario no corrio antes")
    flows_since_anchor = _load_net_flows_since(anchor["date"], sleeve="Equity")
    _ops = [f for f in flows_since_anchor if not f.get("ingreso")]
    n_compras = sum(1 for f in _ops if f["cost"] > 0)
    n_ventas = len(_ops) - n_compras
    mv_anchor = anchor["mv_usd"]

    def _partes(fl):
        """(flujo de OPERACIONES, ingresos netos cobrados). flow_in guarda solo operaciones: es
        lo que el validador cruza contra el movimiento de las posiciones."""
        ops = sum(f["cost"] for f in fl if not f.get("ingreso"))
        ing = -sum(f["cost"] for f in fl if f.get("ingreso"))
        return round(ops, 2), round(ing, 2)

    import sys as _sys
    if "--recompute-month" in _sys.argv:
        # Rehacer los puntos ya guardados del mes con los flujos de HOY (mismo anchor, mismo
        # mv_usd de cada dia). Igual que en FI y Alts. Se uso el 21-Dic-2026 para que los
        # dividendos de diciembre queden en la fecha en que se cobraron y no como un salto.
        n_re = 0
        for p in twr:
            if p["date"] <= anchor["date"] or p["date"] >= today_iso or not _is_valid_price(p.get("mv_usd")):
                continue
            fl = [f for f in flows_since_anchor if f["date"] <= p["date"]]
            r, _tot = _modified_dietz_return(mv_anchor, p["mv_usd"], fl, anchor["date"], p["date"])
            p["flow_in"], p["ingresos_netos"] = _partes(fl)
            p["twr"], p["index"] = r, round(anchor["index"] * (1 + r), 4)
            n_re += 1
        print(f"  --recompute-month: {n_re} puntos del mes recalculados desde el anchor {anchor['date']}")

    twr_today, flow_in = _modified_dietz_return(mv_anchor, mv_today, flows_since_anchor, anchor["date"], today_iso)
    flow_ops, ingresos_netos = _partes(flows_since_anchor)
    if abs(flow_in) > 1:
        print(f"  flow_in NETO desde {anchor['date']}: ${flow_ops:+,.0f} "
              f"({n_compras} compras / {n_ventas} ventas, por settlement date, "
              f"Modified Dietz ponderado por fecha)")
    index_today = anchor["index"] * (1 + twr_today)

    new_twr_point = {"date": today_iso, "mv_usd": mv_today, "flow_in": flow_ops,
                     "ingresos_netos": ingresos_netos,
                     "twr": twr_today, "index": round(index_today, 4)}
    new_sleeve_point = {"date": today_iso, "mv_usd": mv_today, "holdings": holdings_today}

    # Un punto por dia calendario: si ya hay un punto de HOY (re-corrida el
    # mismo dia), se reemplaza; si no, se agrega uno nuevo. Nunca se descarta
    # el punto de AYER para calcular el de hoy -- eso es lo que rompia el
    # ancla de _find_last_real_month_end() dia tras dia (ver arriba).
    if twr[-1]["date"] == today_iso:
        twr[-1] = new_twr_point
        sleeve[-1] = new_sleeve_point
    else:
        twr.append(new_twr_point)
        sleeve.append(new_sleeve_point)

    # ACWI: un punto REAL por dia de mercado (upsert de ~1 mes de cierres), no
    # solo "ultimo cierre sobre acwi[-1]". Ver scripts/bench_series.py (2026-10-14).
    closes, err = fetch_closes("ACWI", period="1mo")
    if closes:
        res = upsert_bench_series(acwi, closes, today_iso)
        print(f"  ACWI: {len(closes)} cierres bajados, {res['upserted']} puntos reales nuevos/corregidos, "
              f"{res['reinterpolated']} reinterpolados -> hoy ${res['last']['price']:.2f} index {res['last']['index']}")
    else:
        print(f"  ACWI no actualizado ({err}) -- se mantiene la serie")

    data["refreshedAt"] = datetime.now().isoformat()
    data["_daily_refresh_note"] = f"Punto {today_iso} recalculado con precios cierre anterior (baha+Stooq+Yahoo). qty de Pershing {pl.get('as_of','?')}."

    with open(SLEEVE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

    # YTD para el log
    dec_t = next((p for p in twr if p["date"] == ANCLA_YTD), None)
    dec_a = next((p for p in acwi if p["date"] == ANCLA_YTD), None)
    if dec_t and dec_a:
        big_ytd = (twr[-1]["index"] / dec_t["index"] - 1) * 100
        acwi_ytd = (acwi[-1]["index"] / dec_a["index"] - 1) * 100
        print(f"\n  Equity YTD: {big_ytd:+.2f}%  |  ACWI YTD: {acwi_ytd:+.2f}%  |  Alpha: {big_ytd-acwi_ytd:+.2f}pp")
    print(f"  Saved: {SLEEVE_FILE}  (MV today ${mv_today:,.0f})")


if __name__ == "__main__":
    main()
