"""
compute_holdings_returns.py
============================
Calcula returns por holding usando cost basis ponderado (matchea Pershing).

Methodology (2026-06-17, decided con Lucas):
- Cost basis y Market Value: del UGL Pershing (Current Total Cost + Market Value)
- Realized G/L para CLOSED: del RGL Pershing
- ACWI Dollar-Weighted (Equity) y AGG Dollar-Weighted (FI): calculado con
  transactions (cada buy ponderado por monto, return desde su fecha hasta hoy)
- Alpha REAL: Return % - ACWI/AGG DW

Outputs:
    data/holdings_returns_equity.json
    data/holdings_returns_fi.json
    data/holdings_returns_alts.json

Inputs:
    Pershing UGL xlsx (cost basis + MV de OPEN)
    Pershing RGL xlsx (Realized G/L de CLOSED)
    Pershing Transactions xlsx (timing de buys para ACWI DW)
    Yahoo Finance: ACWI + AGG historical

Usage:
    python scripts/compute_holdings_returns.py \
        --ugl "C:/path/UGL.xlsx" \
        --rgl "C:/path/RGL.xlsx" \
        --tx  "C:/path/Transactions.xlsx"
"""

import argparse
import json
import sys as _sys_anio; _sys_anio.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'scripts'))
from anio import ANIO, ANCLA_YTD, CLAVE_ANCLAS, campo as _campo_ancla

import math
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).parent.parent

# Mapping: Pershing identifier (Symbol o CUSIP) -> mi ticker
PERSHING_TO_MY = {
    # Equity
    'CSTNL':       ('CSPX',     'Equity'),
    'CSPX:GB':     ('CSPX',     'Equity'),
    'G6430T809':   ('NBGMT',    'Equity'),
    # 2026-11-06: EMXC (iShares MSCI EM ex China, comprado 05-Nov-2026). Sin esto,
    # el flujo de la compra entraba al sleeve (via UGL) pero la posicion NO
    # (sync_positions_latest la omitia): TWR Equity -0.66% falso el 06-Nov.
    'EMXC':         ('EMXC',     'Equity'),
    'US46434G7640': ('EMXC',     'Equity'),
    'L6366L196':   ('MFSCV',    'Equity'),
    'G8T49N214':   ('THOR',     'Equity'),
    'L468AA656':   ('JHGSC',    'Equity'),
    'G5S05E528':   ('LGLI',     'Equity'),
    'IDMBF':       ('4BRZ',     'Equity'),
    '4BRZ:DE':     ('4BRZ',     'Equity'),
    'ARGT':        ('ARGT',     'Equity'),
    # 2026-10-05: compras del 02-Oct (~$100k c/u). DYNF = iShares U.S. Equity Factor
    # Rotation (reemplazo parcial de CSPX); CPER = tesis cobre -> commodity, como GLD.
    'DYNF':        ('DYNF',     'Equity'),
    'CPER':        ('CPER',     'Alternatives'),
    # 2026-12-03: Neuberger Berman Commodities Fund USD I Acc (compra 30-Nov, $95k). Alternatives
    # por decision de Lucas (commodity, como CPER y GLD). ISIN + CUSIP juntos: sin mapear caia en Equity.
    'IE000MVZ49F4': ('NBCOM',   'Alternatives'),
    'G64401204':    ('NBCOM',   'Alternatives'),
    # 2026-12-18: Jupiter Merian Global Equity Absolute Return Fund I USD Acc (compra 16-Dic, USD 10k de
    # prueba). Es un hedge fund market-neutral: ALTERNATIVES por decision de Lucas ("el absolute return
    # tiene que estar en alternativos"). Sin mapear cayo en Equity, porque el nombre dice "EQUITY".
    'IE00BLP5S684': ('JGEAR',   'Alternatives'),
    'G6016P767':    ('JGEAR',   'Alternatives'),
    'ILF':         ('ILF',      'Equity'),
    # Fixed Income
    'G7113P361':   ('PIMCO-INC', 'Fixed Income'),
    'G7S11T150':   ('PIMCO-LD',  'Fixed Income'),
    'G7097Y503':   ('PIMCO-EM',  'Fixed Income'),
    # 2026-11-06: Neuberger Berman CLO Income Fund I Acc USD ($300k, trade 05-Nov,
    # reemplaza a parte de PIMCO-EM). ISIN + CUSIP juntos ("nunca a medias").
    'IE00BF4NG566': ('NBCLO',    'Fixed Income'),
    # 2026-11-17: Morgan Stanley INVF Emerging Markets Debt Opportunities (clase I USD), comprado 12-Nov
    # ($575k, reemplaza a PIMCO-EM). ISIN + CUSIP juntos ("nunca a medias"): sin esto caia al sleeve Equity.
    'LU2631835845': ('MSEMD',    'Fixed Income'),
    'L6487Q587':    ('MSEMD',    'Fixed Income'),
    'G6430U178':    ('NBCLO',    'Fixed Income'),
    'G5896H580':   ('MANIG',     'Fixed Income'),
    'G594CD616':   ('MANEM',     'Fixed Income'),
    'G5478EAA2':   ('TGF',       'Fixed Income'),
    'L8147L735':   ('SGCB',      'Fixed Income'),
    # GAM Swiss Re Cat Bond, clase Institutional. Pershing lo identifica por el
    # ISIN, no por CUSIP como al resto. Entro en Sep-2026 sin mapeo y quedo con
    # el ISIN como ticker, que es lo que hacia fallar al validador.
    'IE00B6WYL972': ('GAMCB',    'Fixed Income'),
    # 2026-09-25: las TRANSACCIONES de Pershing traen el CUSIP, no el ISIN. Sin
    # esta clave la compra del 11-Sep ($200k) no contaba como flujo del sleeve
    # FI y el fondo quedaba fuera del TWR (ni MV ni flujo).
    'G37271460':    ('GAMCB',    'Fixed Income'),
    'HEWJ':        ('HEWJ',     'Equity'),
    # 2026-12-03: EWJ (iShares MSCI Japan, SIN cobertura) reemplaza a HEWJ: swap del 02-Dec ($249k).
    'EWJ':         ('EWJ',      'Equity'),
    'MAGS':        ('MAGS',     'Equity'),
    # Alternatives
    'L4680C117':   ('HLGPI',    'Alternatives'),
    'L4R58Q111':   ('FLEX',     'Alternatives'),
    '449LP0055':   ('HLEND',    'Alternatives'),
    '379LP0083':   ('GCRED',    'Alternatives'),
    'G7151GAA7':   ('BPCC',     'Alternatives'),
    'GLD':         ('GLD',      'Alternatives'),
    'IBIT':        ('IBIT',     'Alternatives'),
    # Cash
    'USD999997':   ('CASH',     'Cash'),
    # Closed (no aparecen en positions actuales)
    'BRK B':       ('BRK.B',    'Equity'),
    'G5441Y310':   ('NBRE',     'Equity'),
    'G9373W177':   ('VIRTUS',   'Equity'),
    'L6712R194':   ('NBPEA',    'Alternatives'),
    'L9690L577':   ('WELLCRED', 'Fixed Income'),
    # Sweep cash (no se trackea, lo skipeamos)
    'L4060F300':   ('__SWEEP_FRX__', 'SKIP'),
    'L4058R662':   ('__SWEEP_FRX2__', 'SKIP'),
}


def _is_valid(v):
    if v is None:
        return False
    try:
        x = float(v)
        return not (math.isnan(x) or math.isinf(x))
    except (TypeError, ValueError):
        return False


def _identify_ticker(row):
    """Map a Pershing row to (my_ticker, sleeve). Try Symbol, then CUSIP."""
    for col in ['Symbol', 'SYMBOL', 'CUSIP', 'Cusip', 'Security Identifier']:
        if col in row.index and pd.notna(row[col]):
            key = str(row[col]).strip()
            if key in PERSHING_TO_MY:
                return PERSHING_TO_MY[key]
    return None, None


def load_ugl_open(ugl_path):
    """Lee UGL Pershing y agrega taxlots a holding level (rows con Trade Date == 'Multiple').

    Returns: dict {my_ticker: {qty, mv, cost, gl, gl_pct, sleeve}}
    """
    df = pd.read_excel(ugl_path, header=14)
    df = df.dropna(subset=['Security Identifier', 'Cusip'])

    # Tomar solo agregados por seguridad (Trade Date = 'Multiple') o single taxlots
    multi = df[df['Trade Date'].astype(str) == 'Multiple']
    multi_cusips = set(multi['Cusip'].unique())
    single = df[~df['Cusip'].isin(multi_cusips)]
    clean = pd.concat([multi, single])

    out = {}
    skipped = []
    for _, row in clean.iterrows():
        ticker, sleeve = _identify_ticker(row)
        if not ticker or sleeve == 'SKIP':
            skipped.append((row.get('Symbol') or row.get('Cusip'), row.get('Security Description', '?')))
            continue
        out[ticker] = {
            'qty':    float(row['Quantity']),
            'mv':     float(row['Market Value']),
            'cost':   float(row['Current Total Cost']),
            'gl':     float(row['Gain/Loss']),
            'gl_pct': float(row['Gain/Loss %']),
            'sleeve': sleeve,
            'last_price': float(row.get('Last Price', 0)) if pd.notna(row.get('Last Price')) else None,
            'desc': str(row.get('Security Description', ''))[:60],
        }
    return out, skipped


def load_rgl_closed(rgl_path):
    """Lee RGL Pershing y agrega lots cerrados a holding level.

    Returns: dict {my_ticker: {cost, proceeds, gl, gl_pct, sleeve, n_lots,
                               opening_date, closing_date}}
    """
    df = pd.read_excel(rgl_path, header=14)
    df = df.dropna(subset=['Security Identifier'])

    # Igual que load_ugl_open(): si un CUSIP tiene fila "Multiple" (agregado de
    # todos los lots), usar SOLO esa -- no sumarla ademas de los lots
    # individuales. FIX 2026-07-30: antes se sumaban las 2 (Multiple + cada
    # lot individual), duplicando cost/proceeds/gl (ej: PIMCO-INC mostraba
    # cost=$6.82M/proceeds=$7.2M cuando el real, segun la fila Multiple, era
    # $3.41M/$3.6M).
    multi = df[df['Opening Date'].astype(str) == 'Multiple']
    multi_cusips = set(multi['Cusip'].unique())
    single = df[~df['Cusip'].isin(multi_cusips)]
    df = pd.concat([multi, single])

    out = {}
    for _, row in df.iterrows():
        ticker, sleeve = _identify_ticker(row)
        if not ticker or sleeve == 'SKIP':
            continue
        cost = float(row.get('Cost Basis', 0)) if pd.notna(row.get('Cost Basis')) else 0
        proceeds = float(row.get('Proceeds', 0)) if pd.notna(row.get('Proceeds')) else 0
        gl = float(row.get('Gain/Loss', 0)) if pd.notna(row.get('Gain/Loss')) else 0
        gl_pct = float(row.get('Gain/Loss %', 0)) if pd.notna(row.get('Gain/Loss %')) else 0
        if cost == 0:
            continue
        # Agregar si ya existe (multiples lots cerrados)
        if ticker in out:
            existing = out[ticker]
            existing['cost'] += cost
            existing['proceeds'] += proceeds
            existing['gl'] += gl
            existing['n_lots'] += 1
            # Recalcular gl_pct ponderado
            existing['gl_pct'] = existing['gl'] / existing['cost'] * 100 if existing['cost'] else 0
        else:
            out[ticker] = {
                'cost': cost,
                'proceeds': proceeds,
                'gl': gl,
                'gl_pct': gl_pct,
                'sleeve': sleeve,
                'n_lots': 1,
                'opening_date': str(row.get('Opening Date', '?'))[:10],
                'closing_date': str(row.get('Closing Date', '?'))[:10],
                'desc': str(row.get('Security Description', ''))[:60],
            }
    return out


# Fix 2026-08-04: netx360_auto.py (descarga automatica del cron, reporte
# "Duration: 1 Month") NO trae columna 'Buy/Sell' ni 'Quantity'/'Price'
# separadas -- viene todo embebido como texto en 'Transaction Type', ej:
# "Buy 2150.62400 share(s) of L4680C117 at 139.4944" (a veces sin "share(s)",
# ej SGCB: "Buy 23.29000 of L8147L735 at 2147.1000"). Esto es DISTINTO del
# export manual "Last 2 Years" de Lucas (44 columnas, con Buy/Sell/Quantity/
# Price separados) que este script se escribio originalmente para leer.
# Se detecta el formato por la presencia de la columna 'Buy/Sell' y se
# parsea con regex si no esta. No se encontro "PENDING CONFIRM" en ninguna
# fila de este formato en pruebas (1 mes de datos) -- puede ser que este
# reporte solo muestre transacciones ya confirmadas; se deja el check por
# si acaso aparece en 'Transaction Type' en el futuro.
_TX_TYPE_RE = re.compile(
    r'^(Buy|Sell)\s+([\d.]+)\s+(?:share\(s\)\s+)?of\s+(\S+)\s+at\s+([\d.]+)',
    re.IGNORECASE,
)


def _parse_compact_tx_type(tx_type):
    m = _TX_TYPE_RE.match(str(tx_type).strip())
    if not m:
        return None
    side_raw, qty, sec_id, price = m.groups()
    return {
        'side': 'BUY' if side_raw.upper() == 'BUY' else 'SELL',
        'qty': float(qty),
        'security_id': sec_id,
        'price': float(price),
    }


def load_transactions(tx_path):
    """Lee transactions y agrupa por ticker.

    Returns: dict {my_ticker: list of {date, qty, price, cost (abs), side}}
    """
    tx = pd.read_excel(tx_path, header=10)
    compact_format = 'Buy/Sell' not in tx.columns

    if compact_format:
        parsed = tx['Transaction Type'].apply(_parse_compact_tx_type)
        tx = tx[parsed.notna()].copy()
        tx['Security Identifier'] = [p['security_id'] for p in parsed[parsed.notna()]]
        tx['Buy/Sell'] = [p['side'] for p in parsed[parsed.notna()]]
        tx['Quantity'] = [p['qty'] for p in parsed[parsed.notna()]]
        tx['Price (Transaction Currency)'] = [p['price'] for p in parsed[parsed.notna()]]
        # PENDING/no confirmado (fix 2026-08-07): este formato no tiene texto
        # "PENDING CONFIRM" como el manual, pero un trade sin confirmar sale con
        # 'Reference Number' y 'Settlement Date' en '-' (placeholder) en vez de
        # un valor real. Pershing repite esta fila TODOS los dias con el
        # Process Date de ESE dia mientras siga pendiente (mismo comportamiento
        # que "PENDING CONFIRM" en el formato manual) -- si no se filtra,
        # merge_buys_history() lo cuenta como una compra nueva cada dia porque
        # el date cambia (dedupe es por date+cost). Confirmado con HLGPI/FLEX:
        # el mismo trade de $300K/$130K aparecio 3 dias seguidos con fechas
        # distintas, triplicando el flow_in en refresh_alts_sleeve_daily.py.
        pending = (tx['Settlement Date'].astype(str) == '-') | (tx['Reference Number'].astype(str) == '-')
        if pending.any():
            print(f"  [PENDING] {pending.sum()} transaccion(es) sin confirmar (Settlement Date/Reference Number '-'), excluidas")
        tx = tx[~pending].copy()

    tx_trades = tx[tx['Buy/Sell'].isin(['BUY', 'SELL'])].copy()

    out = {}
    for _, row in tx_trades.iterrows():
        ticker, sleeve = _identify_ticker(row)
        if not ticker or sleeve == 'SKIP':
            continue
        # PENDING CONFIRM: Pershing repite esta fila TODOS los dias (con el
        # Process Date de ESE dia) mientras el trade siga pendiente de
        # confirmar -- no es una compra nueva cada vez. Si la contamos,
        # buys_history/bench_dw se infla con la misma plata varias veces
        # (ej: HLGPI/FLEX mostraban 3 "compras" identicas de $300K/$130K en
        # 3 dias seguidos). Se ignora hasta que aparezca el trade real
        # confirmado (misma fila sin "PENDING CONFIRM" en la descripcion).
        tx_desc = str(row.get('Transaction Description') or row.get('Transaction Type') or '').upper()
        if 'PENDING CONFIRM' in tx_desc:
            continue
        date_raw = row.get('Process Date') or row.get('Trade Date')
        if pd.isna(date_raw):
            continue
        try:
            d = pd.Timestamp(date_raw).date()
        except Exception:
            continue
        qty = abs(float(row['Quantity']))
        price = float(row['Price (Transaction Currency)']) if pd.notna(row['Price (Transaction Currency)']) else 0
        net = float(row['Net Amount (Base Currency)']) if pd.notna(row['Net Amount (Base Currency)']) else 0
        side = row['Buy/Sell']
        cost = abs(net) if side == 'BUY' else 0  # solo cost de buys para DW
        out.setdefault(ticker, []).append({
            'date': d.isoformat(),
            'qty': qty,
            'price': price,
            'cost': cost,
            'side': side,
            'net': net,
        })
    # Ordenar por fecha
    for tk, trades in out.items():
        trades.sort(key=lambda x: x['date'])
    return out


def fetch_bench_history(ticker, start_date, end_date):
    """Trae cierres T-1 de yfinance para el benchmark (ACWI o AGG).

    Returns: dict {date_iso: close_price}
    """
    import yfinance as yf
    t = yf.Ticker(ticker)
    h = t.history(start=start_date.isoformat(), end=(end_date + timedelta(days=2)).isoformat())
    out = {}
    for ts, row in h.iterrows():
        close = row.get('Close')
        if _is_valid(close) and close > 0:
            out[ts.strftime('%Y-%m-%d')] = float(close)
    return out


def get_bench_price_on_or_before(bench_hist, target_date_iso):
    """Encuentra el precio del bench en target_date_iso o el dia anterior mas cercano."""
    if target_date_iso in bench_hist:
        return bench_hist[target_date_iso]
    # Buscar el dia previo mas cercano
    dates = sorted(bench_hist.keys())
    target = target_date_iso
    prev = None
    for d in dates:
        if d <= target:
            prev = d
        else:
            break
    return bench_hist.get(prev) if prev else None


def compute_bench_dw(transactions_list, bench_hist, today_iso):
    """Calcula benchmark dollar-weighted return.

    Para cada BUY:
        - bench_then = precio del bench en la fecha del buy
        - bench_now  = precio del bench hoy
        - buy_value_now = buy_cost * (bench_now / bench_then)

    Bench DW return = (sum(buy_value_now) - sum(buy_cost)) / sum(buy_cost) * 100

    Solo considera BUYs (no SELLs) porque queremos saber el return del bench
    si TODA la plata hubiera entrado en el bench en las fechas reales.
    """
    bench_now = get_bench_price_on_or_before(bench_hist, today_iso)
    if not bench_now:
        return None

    total_cost = 0
    total_value_now = 0
    for tx in transactions_list:
        if tx['side'] != 'BUY':
            continue
        bench_then = get_bench_price_on_or_before(bench_hist, tx['date'])
        if not bench_then or bench_then <= 0:
            continue
        cost = tx['cost']
        if cost <= 0:
            continue
        value_now = cost * (bench_now / bench_then)
        total_cost += cost
        total_value_now += value_now

    if total_cost <= 0:
        return None
    return (total_value_now / total_cost - 1) * 100


def get_first_buy_date(transactions_list):
    buys = [t for t in transactions_list if t['side'] == 'BUY']
    if not buys:
        return None
    return buys[0]['date']


def load_existing_buys_history():
    """Lee buys_history existente de los 3 holdings_returns_{sleeve}.json.

    Necesario porque el Transactions.xlsx que baja el cron todos los dias
    es SOLO 'ultimo mes' (no bootstrap/2-years) -- si escribieramos
    directo perderiamos el historial de compras viejas. Este merge
    incremental es lo que hace seguro correr este script todos los dias.

    Returns: dict {my_ticker: [{date, cost}, ...]}
    """
    out = {}
    for fname in ['holdings_returns_equity.json', 'holdings_returns_fixed_income.json',
                  'holdings_returns_alternatives.json']:
        try:
            d = json.load(open(ROOT / 'data' / fname, encoding='utf-8'))
        except Exception:
            continue
        for h in d.get('holdings', []):
            tk = h.get('ticker')
            buys = h.get('buys_history')
            if tk and buys:
                out[tk] = [{'date': b['date'], 'cost': b['cost']} for b in buys]
    return out


def merge_buys_history(existing, new_buys):
    """Combina buys existentes + nuevos, dedupe por (date, cost redondeado),
    ordenado por fecha. new_buys: lista de tx dicts (side='BUY') del run actual."""
    combined = {}
    for b in existing:
        key = (b['date'], round(b['cost'], 2))
        combined[key] = {'date': b['date'], 'cost': b['cost'], 'side': 'BUY'}
    for t in new_buys:
        if t['side'] != 'BUY':
            continue
        key = (t['date'], round(t['cost'], 2))
        combined[key] = {'date': t['date'], 'cost': t['cost'], 'side': 'BUY'}
    return sorted(combined.values(), key=lambda x: x['date'])


def load_existing_ytd_per_holding():
    """Lee YTD por ticker de los archivos existentes (equity_race, fi_race, alts_race)."""
    ytd = {}
    for fname in ['equity_race.json', 'fi_race.json', 'alts_race.json']:
        try:
            d = json.load(open(ROOT / 'data' / fname, encoding='utf-8'))
            for h in d.get('holdings', []):
                tk = h.get('ticker')
                v = h.get('ytd_return_pct')
                if tk and v is not None:
                    ytd[tk] = v
        except Exception:
            pass
    return ytd


def fetch_bench_ytd_spot(ticker, ytd_anchor=ANCLA_YTD):
    """YTD spot del bench (ACWI o AGG) usando yfinance."""
    try:
        import yfinance as yf
        import pandas as pd
        from datetime import date, timedelta
        t = yf.Ticker(ticker)
        end = date.today()
        h = t.history(start='2025-12-28', end=(end + timedelta(days=2)).isoformat(), auto_adjust=True)
        if h is None or h.empty:
            return None
        try:
            h.index = h.index.tz_localize(None)
        except Exception:
            pass
        anchor_idx = h.index.get_indexer([pd.Timestamp(ytd_anchor)], method='nearest')[0]
        anchor = h.iloc[anchor_idx]['Close']
        last = h.iloc[-1]['Close']
        if not _is_valid(anchor) or not _is_valid(last):
            return None
        return (last / anchor - 1) * 100
    except Exception as e:
        print(f"  ERR fetching {ticker} YTD: {e}")
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--ugl', required=True)
    parser.add_argument('--rgl', required=True)
    parser.add_argument('--tx',  required=True)
    parser.add_argument('--today', default=None, help='YYYY-MM-DD (default: today)')
    args = parser.parse_args()

    today = date.fromisoformat(args.today) if args.today else date.today()
    today_iso = today.isoformat()

    print(f"[{datetime.now().isoformat()}] Computing holdings returns (cost basis methodology)")
    print(f"  Today: {today_iso}")

    # 1. Load UGL (OPEN holdings)
    open_data, skipped = load_ugl_open(args.ugl)
    print(f"\n  UGL: {len(open_data)} OPEN holdings cargados")
    if skipped:
        print(f"  Skipped: {[s[0] for s in skipped]}")

    # 2. Load RGL (CLOSED holdings)
    closed_data = load_rgl_closed(args.rgl)
    print(f"  RGL: {len(closed_data)} CLOSED holdings cargados")

    # 3. Load Transactions (ventana del run actual -- puede ser solo "ultimo
    #    mes" si el XLSX viene del cron diario, no bootstrap)
    tx_by_ticker = load_transactions(args.tx)
    print(f"  TX (ventana de este run): {len(tx_by_ticker)} tickers con transactions")

    # 3b. Merge con buys_history ya guardado (evita perder historia vieja
    #     cuando el XLSX de este run es solo incremental -- ver docstring
    #     de merge_buys_history). Necesario para poder correr esto TODOS
    #     los dias via cron sin destruir el historial.
    existing_buys = load_existing_buys_history()
    merged_buys_by_ticker = {}
    for ticker in set(list(open_data.keys()) + list(existing_buys.keys())):
        new_buys = tx_by_ticker.get(ticker, [])
        merged_buys_by_ticker[ticker] = merge_buys_history(
            existing_buys.get(ticker, []), new_buys)
    print(f"  Buys history mergeado: {sum(1 for v in merged_buys_by_ticker.values() if v)} tickers con historial")

    # 4. Fetch ACWI and AGG history (1 year before earliest buy, considerando
    #    el historial YA MERGEADO -- no solo la ventana de este run)
    all_dates = [b['date'] for buys in merged_buys_by_ticker.values() for b in buys]
    if all_dates:
        earliest = min(all_dates)
        bench_start = date.fromisoformat(earliest) - timedelta(days=30)
    else:
        bench_start = today - timedelta(days=400)

    print(f"\n  Fetching benchmark history (since {bench_start})...")
    acwi_hist = fetch_bench_history('ACWI', bench_start, today)
    agg_hist  = fetch_bench_history('IUAG.L',  bench_start, today)  # iShares Core US Aggregate UCITS USD Acc (London)
    print(f"    ACWI: {len(acwi_hist)} pts")
    print(f"    AGG:  {len(agg_hist)} pts")

    # Bench YTD spot (un solo numero por sleeve)
    acwi_ytd_spot = fetch_bench_ytd_spot('ACWI')
    agg_ytd_spot  = fetch_bench_ytd_spot('IUAG.L')  # iShares Core US Agg UCITS USD Acc (London) — alineado con baha
    print(f"    ACWI YTD spot: {acwi_ytd_spot:+.2f}%" if acwi_ytd_spot is not None else "    ACWI YTD: N/A")
    print(f"    AGG (IUAG.L) YTD spot:  {agg_ytd_spot:+.2f}%" if agg_ytd_spot is not None else "    AGG YTD: N/A")

    # YTD por holding (de archivos race existentes)
    ytd_per_holding = load_existing_ytd_per_holding()
    print(f"    YTD per holding loaded: {len(ytd_per_holding)} tickers")

    # 5. Compute returns por holding
    by_sleeve = {'Equity': [], 'Fixed Income': [], 'Alternatives': [], 'Cash': []}

    # OPEN holdings
    for ticker, data in open_data.items():
        sleeve = data['sleeve']
        if sleeve == 'Cash':
            continue
        txs = merged_buys_by_ticker.get(ticker, [])
        bench_hist = agg_hist if sleeve == 'Fixed Income' else acwi_hist
        bench_label = 'AGG' if sleeve == 'Fixed Income' else 'ACWI'
        bench_dw = compute_bench_dw(txs, bench_hist, today_iso) if txs else None
        first_buy = get_first_buy_date(txs)

        alpha_real = None
        if data['gl_pct'] is not None and bench_dw is not None:
            alpha_real = data['gl_pct'] - bench_dw

        # YTD del holding (de archivos race) y bench YTD spot
        h_ytd = ytd_per_holding.get(ticker)
        bench_ytd_spot = agg_ytd_spot if sleeve == 'Fixed Income' else acwi_ytd_spot
        alpha_ytd = None
        if h_ytd is not None and bench_ytd_spot is not None:
            alpha_ytd = h_ytd - bench_ytd_spot

        row = {
            'ticker': ticker,
            'sleeve': sleeve,
            'status': 'OPEN',
            'name': data['desc'],
            'qty': data['qty'],
            'mv_usd': data['mv'],
            'cost_basis_usd': data['cost'],
            'unrealized_gl_usd': data['gl'],
            'return_pct': data['gl_pct'],
            'last_price_pershing': data.get('last_price'),
            'bench_label': bench_label,
            'bench_dw_pct': round(bench_dw, 2) if bench_dw is not None else None,
            'alpha_real_pp': round(alpha_real, 2) if alpha_real is not None else None,
            # YTD: del activo (TWR price-based) y vs bench YTD spot
            'ytd_pct': round(h_ytd, 2) if h_ytd is not None else None,
            'bench_ytd_pct': round(bench_ytd_spot, 2) if bench_ytd_spot is not None else None,
            'alpha_ytd_pp': round(alpha_ytd, 2) if alpha_ytd is not None else None,
            'first_buy_date': first_buy,
            'period_end': today_iso,
            'n_trades': len(txs),
            # Buys cachedos para que refresh_holdings_returns_daily.py pueda
            # recalcular bench_dw_pct con precios ACWI/AGG actuales sin necesitar
            # el archivo Pershing transactions.xlsx.
            'buys_history': [
                {'date': t['date'], 'cost': t['cost']}
                for t in txs if t['side'] == 'BUY'
            ],
        }
        by_sleeve[sleeve].append(row)

    # CLOSED holdings
    for ticker, data in closed_data.items():
        sleeve = data['sleeve']
        if sleeve == 'Cash':
            continue
        txs = tx_by_ticker.get(ticker, [])
        first_buy = get_first_buy_date(txs)
        # For closed: get last sell date
        sells = [t for t in txs if t['side'] == 'SELL']
        last_sell = sells[-1]['date'] if sells else data.get('closing_date', '?')

        row = {
            'ticker': ticker,
            'sleeve': sleeve,
            'status': 'CLOSED',
            'name': data['desc'],
            'cost_basis_usd': data['cost'],
            'proceeds_usd': data['proceeds'],
            'realized_gl_usd': data['gl'],
            'realized_gl_pct': round(data['gl_pct'], 2),
            'first_buy_date': first_buy or data.get('opening_date'),
            'last_sell_date': last_sell,
            'n_lots': data['n_lots'],
        }
        by_sleeve[sleeve].append(row)

    # 6. Output
    refreshed = datetime.now().isoformat()
    for sleeve, holdings in by_sleeve.items():
        if sleeve == 'Cash':
            continue
        out_path = ROOT / 'data' / f'holdings_returns_{sleeve.lower().replace(" ","_")}.json'
        # Sort: OPEN by mv desc, CLOSED at end by realized_gl_pct
        open_h = sorted([h for h in holdings if h['status'] == 'OPEN'], key=lambda x: -x.get('mv_usd', 0))
        closed_h = sorted([h for h in holdings if h['status'] == 'CLOSED'], key=lambda x: -x.get('realized_gl_pct', 0))
        out = {
            'refreshedAt': refreshed,
            'method': 'Cost basis ponderado (UGL Pershing) + Bench Dollar-Weighted (transactions). Alpha Real = Return - Bench DW.',
            'sleeve': sleeve,
            'period_end': today_iso,
            'n_open': len(open_h),
            'n_closed': len(closed_h),
            'holdings': open_h + closed_h,
        }
        out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding='utf-8')
        print(f"\n  [{sleeve}] {len(open_h)} OPEN + {len(closed_h)} CLOSED -> {out_path.name}")

    # Print summary
    print(f"\n{'='*100}")
    print("RESUMEN POR SLEEVE")
    print('=' * 100)
    for sleeve in ['Equity', 'Fixed Income', 'Alternatives']:
        holdings = by_sleeve[sleeve]
        if not holdings:
            continue
        print(f"\n--- {sleeve} ---")
        print(f"{'Ticker':<10} {'Status':<8} {'MV':>12} {'Return %':>10} {'Bench DW':>10} {'Alpha':>10}")
        for h in sorted(holdings, key=lambda x: (x['status'] != 'OPEN', -x.get('mv_usd', 0) if x['status']=='OPEN' else -x.get('realized_gl_pct', 0))):
            if h['status'] == 'OPEN':
                mv_s = f"${h['mv_usd']:,.0f}"
                ret = h.get('return_pct')
                bdw = h.get('bench_dw_pct')
                alpha = h.get('alpha_real_pp')
                ret_s = f"{ret:+.2f}%" if ret is not None else 'N/A'
                bdw_s = f"{bdw:+.2f}%" if bdw is not None else 'N/A'
                alpha_s = f"{alpha:+.2f}pp" if alpha is not None else 'N/A'
                print(f"{h['ticker']:<10} {'OPEN':<8} {mv_s:>12} {ret_s:>10} {bdw_s:>10} {alpha_s:>10}")
            else:
                rg = h.get('realized_gl_pct')
                rg_s = f"{rg:+.2f}%" if rg is not None else 'N/A'
                print(f"{h['ticker']:<10} {'CLOSED':<8} {'':>12} {rg_s:>10} (realized){'':>5}")


if __name__ == '__main__':
    main()
