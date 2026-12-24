"""
sync_ucits_nav_from_pershing.py
================================
Reemplaza baha_nav_refresher.py como fuente de data/ucits_daily_nav.json.

Motivo (2026-07-28): baha_nav_refresher.py (Playwright + login) nunca funciono
en CI desde que se creo (22-May-2026) -- NBGMT/MFSCV quedaron con el NAV semilla
congelado 2+ meses, silenciado por el patron "merge preserva el ultimo valor
bueno". El precio de Pershing (via NetX360, ya bajado a diario por
dashboard_v2/ingest/netx360_auto.py -> data/canonical/{date}/positions.json) es
mas simple, mas confiable (sin login/Cloudflare) y es el precio real que marca
el custodio -- decision de Lucas 2026-07-28.

Lee el positions.json canonical MAS RECIENTE ya commiteado en el repo (no hace
falta que sea el de hoy: el precio de Pershing ya viene con lag T-2/T-3 tipico)
y escribe data/ucits_daily_nav.json con el MISMO schema que generaba
baha_nav_refresher.py, para que TODOS los consumers (refresh_equity_daily,
refresh_fi_daily, refresh_equity_race_daily, refresh_holdings_returns_daily,
refresh_fi_race_daily, portfolio_reconstructor) sigan funcionando sin cambios.

FIX 2026-07-28 (extension): Lucas pidio "unificar todo con Pershing" para FI y
alts liquidos tambien -- se agregaron los fondos FI (MANIG, PIMCO-INC, TGF,
BPCC, PIMCO-LD, PIMCO-EM, SGCB, MANEM) al mismo INSTRUMENTS dict. El nombre del
archivo/output sigue siendo "ucits_daily_nav.json" por compatibilidad con los
consumers existentes (varios ya leen ESTE archivo buscando tickers FI, solo que
antes nunca matcheaban nada porque baha jamas los trajo).

Si el price_date del positions.json usado queda mas viejo que MAX_STALE_BDAYS
dias habiles, escribe data/_alerts/ucits_price_stale_YYYY-MM-DD.json.

Usage:
    python sync_ucits_nav_from_pershing.py
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).parent.parent
CANONICAL_DIR = ROOT / "data" / "canonical"
OUTPUT_FILE = ROOT / "data" / "ucits_daily_nav.json"
ALERTS_DIR = ROOT / "data" / "_alerts"

MAX_STALE_BDAYS = 5

# Excepciones por ticker: algunos fondos simplemente no marcan NAV todos los
# dias (dealing frequency propia), asi que 5 dias habiles es un umbral falso
# positivo para ellos -- no es que el download de NetX360 este fallando.
# SGCB (Schroder GAIA Cat Bond): confirmado 2026-08-10 con el fund facts del
# fondo -- "Dealing frequency: Fortnightly on the 2nd and 4th Friday in a
# month" (mas el ultimo dia habil del mes). Peor caso entre dos dealing dates
# (4to viernes de un mes -> 2do viernes del siguiente) puede ser ~15 dias
# habiles; se deja margen a 16 para no generar falsos positivos.
MAX_STALE_BDAYS_OVERRIDE = {
    "SGCB": 16,
    # TGF (nota LFEEDER/Tenac, cotiza por 100 de nominal): Pershing la marca cada
    # 1-2 semanas, no a diario. 6 dias habiles sin precio nuevo es normal, no una
    # falla del download (alerta falsa del 06-Oct-2026).
    "TGF": 15,
}

# ISINs que antes scrapeaba baha_nav_refresher.py (equity sleeve UCITS + 4BRZ).
INSTRUMENTS = {
    "IE00BFMHRK20": {"ticker": "NBGMT", "name": "NB Global Equity Megatrends I USD"},
    "LU1985812756": {"ticker": "MFSCV", "name": "MFS Meridian Contrarian Value I1 USD"},
    "LU2940405447": {"ticker": "JHGSC", "name": "Janus Henderson Horizon Global Smaller Cos F2 USD"},
    "IE00BF4KN675": {"ticker": "LGLI",  "name": "Lazard Global Listed Infrastructure A Acc USD"},
    "IE00B6YCBF59": {"ticker": "THOR",  "name": "Thornburg Equity Income Builder I Acc USD"},
    "DE000A0Q4R85": {"ticker": "4BRZ",  "name": "iShares MSCI Brazil UCITS (DE)"},
    # 2026-07-28: CSPX/ARGT/ILF usaban yfinance en paralelo (YMAP en
    # refresh_equity_race_daily.py) -- Lucas: "quiero que este todo con
    # Pershing", una sola fuente para todo el equity sleeve.
    "IE00B5BMR087": {"ticker": "CSPX", "name": "iShares Core S&P 500 UCITS ETF"},
    "US37950E2596": {"ticker": "ARGT", "name": "Global X MSCI Argentina ETF"},
    "US4642873909": {"ticker": "ILF",  "name": "iShares Latin America 40 ETF"},
    # 2026-12-03: EWJ (reemplaza a HEWJ desde el 02-Dec). Sin precio aca, refresh_equity_daily lo
    # omitia del MV pero SI contaba la compra como flujo: el Equity sleeve caia -2,9% falso.
    "US46434G8226": {"ticker": "EWJ",  "name": "iShares MSCI Japan ETF"},
    # 2026-12-24 (OK de Lucas): DYNF, MAGS y EMXC eran los unicos ETFs del sleeve Equity que
    # seguian tomando el precio SOLO de Yahoo (live_prices.json). El 22-Dic-2026 Yahoo no
    # publico ese cierre para ningun ETF y el 23-Dic el sleeve los valuo con el precio del
    # 21, cuando Pershing ya tenia el del 22 (64,60 / 67,09 / 82,60). Ahora salen de Pershing
    # como el resto ("con que agarre lo ultimo que tiene Pershing"); Yahoo queda de respaldo.
    "US09290C1036": {"ticker": "DYNF", "name": "iShares U.S. Equity Factor Rotation Active ETF"},
    "US53656G4982": {"ticker": "MAGS", "name": "Roundhill Magnificent Seven ETF"},
    "US46434G7640": {"ticker": "EMXC", "name": "iShares MSCI Emerging Markets ex China ETF"},
    # FI open-end funds (2026-07-28): mismo problema que las UCITS de arriba --
    # fi_fund_nav.json (baha) nunca trajo nada ("navs": {} desde siempre). NO se
    # incluyen aca TGF/BPCC (bonos, precio per-100-face, ya resueltos via
    # sync_alts_ugl.py con metodologia de devengo) ni IBIT/GLD (ETFs liquidos,
    # ya tienen precio diario confiable via Yahoo en live_prices.json).
    "IE000OE87WX6": {"ticker": "MANIG",     "name": "Man GLG Global Investment Grade Opportunities IVY USD"},
    "IE00B87KCF77": {"ticker": "PIMCO-INC", "name": "PIMCO GIS Income Fund Inst Acc USD"},
    "IE00BDT57R20": {"ticker": "PIMCO-LD",  "name": "PIMCO GIS Low Duration Income Inst Acc USD"},
    "IE00B29K0P99": {"ticker": "PIMCO-EM",  "name": "PIMCO GIS Emerging Local Bond Inst Acc USD"},
    "LU2049315265": {"ticker": "SGCB",      "name": "Schroder GAIA Cat Bond C Acc USD"},
    "IE00089T5MA6": {"ticker": "MANEM",     "name": "Man EM Corporate Credit Alternative IV USD"},
    "IE00BF4NG566": {"ticker": "NBCLO",     "name": "Neuberger Berman CLO Income Fund I Acc USD"},  # alta 2026-11-06
    "LU2631835845": {"ticker": "MSEMD",     "name": "Morgan Stanley INVF Emerging Markets Debt Opportunities I USD"},  # alta 2026-11-17
    # 2026-09-25: alta en el sleeve FI (comprado 11-Sep-2026, $200k).
    "IE00B6WYL972": {"ticker": "GAMCB",     "name": "GAM Swiss Re Cat Bond Institutional USD Acc"},
    # 2026-09-25: TGF SI entra. La nota de arriba ("bonos ya resueltos via
    # sync_alts_ugl") era vieja: refresh_fi_daily no tenia precio para TGF y
    # caia a "pershing_frozen" -- el MV quedo clavado en $823,047 desde el
    # 28-May-2026 (7% del sleeve sin marcar). Pershing lo cotiza por 100 de
    # nominal (153.61 = $817,206 / 532,000), asi que el "nav" por unidad es
    # precio/100 para que qty x nav = MV de Pershing.
    "XS2324777171": {"ticker": "TGF",       "name": "LFEEDER DAC EMTN (Tenac)", "per_100": True},
    # Alts liquidos (2026-07-28): antes via Stooq/Yahoo en live_prices.json.
    # Mismo pedido de Lucas -- Pershing como unica fuente tambien para esto.
    "US46438F1012": {"ticker": "IBIT", "name": "iShares Bitcoin Trust"},
    "US78463V1070": {"ticker": "GLD",  "name": "SPDR Gold Trust"},
}


def _bdays_between(d1: date, d2: date) -> int:
    """Dias habiles (lun-vie) entre d1 y d2, aproximado (sin feriados)."""
    if d2 <= d1:
        return 0
    n = 0
    d = d1
    while d < d2:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def latest_canonical_positions():
    """Ultimo data/canonical/{date}/positions.json disponible en el repo."""
    if not CANONICAL_DIR.exists():
        return None, None
    dates = sorted(p.name for p in CANONICAL_DIR.iterdir() if p.is_dir())
    for d in reversed(dates):
        f = CANONICAL_DIR / d / "positions.json"
        if f.exists():
            try:
                return json.load(open(f, encoding="utf-8")), d
            except Exception:
                continue
    return None, None


def main():
    print(f"[{datetime.now().isoformat()}] Sync UCITS NAV desde Pershing (canonical positions.json)...")
    positions, snapshot_date = latest_canonical_positions()
    if positions is None:
        print("  ERROR: no hay ningun canonical positions.json disponible. Abortando.")
        return

    print(f"  Usando snapshot: {snapshot_date}")
    by_isin = {h["isin"]: h for h in positions.get("holdings", []) if h.get("isin")}

    navs = {}
    stale = {}
    today = date.today()
    for isin, meta in INSTRUMENTS.items():
        h = by_isin.get(isin)
        # FIX 2026-11-24: NB CLO llego a Positions con precio 0.0 (market_price_ccy) pero con MV y
        # cantidad correctos ($300.165 / 16.556 cuotas). Si el precio es vacio/0 se deriva el NAV
        # del MV: nav = MV / cantidad (misma convencion per_100 aparte).
        if h and not h.get("market_price_ccy") and h.get("market_value_ccy") and h.get("quantity"):
            h = {**h, "market_price_ccy": h["market_value_ccy"] / h["quantity"] * (100.0 if meta.get("per_100") else 1.0)}
            print(f"  {meta['ticker']:<8} precio de Pershing vacio/0 -> NAV derivado de MV/cantidad = {h['market_price_ccy']:.4f}")
        if not h or not h.get("market_price_ccy"):
            print(f"  {meta['ticker']:<8} sin posicion/precio en el snapshot -- se omite")
            continue
        price_date_iso = h.get("price_date")
        nav = h["market_price_ccy"] / 100.0 if meta.get("per_100") else h["market_price_ccy"]
        navs[isin] = {
            "ticker": meta["ticker"],
            "nav": nav,
            "currency": h.get("position_ccy", "USD"),
            "baha_fund_id": None,
            "name": meta["name"],
            "price_date": price_date_iso,
            "source": "pershing_netx360",
            "scrapedAt": datetime.now().isoformat(),
        }
        bdays_old = None
        if price_date_iso:
            try:
                bdays_old = _bdays_between(date.fromisoformat(price_date_iso), today)
            except ValueError:
                pass
        flag = ""
        max_stale = MAX_STALE_BDAYS_OVERRIDE.get(meta["ticker"], MAX_STALE_BDAYS)
        if bdays_old is not None and bdays_old > max_stale:
            stale[meta["ticker"]] = {"isin": isin, "price_date": price_date_iso, "bdays_old": bdays_old}
            flag = f"  [STALE {bdays_old}bd]"
        print(f"  {meta['ticker']:<8} {h['market_price_ccy']:>12.4f}  price_date={price_date_iso}{flag}")

    if len(navs) < len(INSTRUMENTS):
        print(f"  WARNING: solo {len(navs)}/{len(INSTRUMENTS)} instrumentos con precio en el snapshot.")

    out = {
        "_description": "NAV T-1 (aprox) de cada UCITS/ETF-DE del equity sleeve, desde el precio "
                         "oficial de Pershing (custodio) via NetX360. Reemplaza el scrape de baha.com "
                         "(nunca funciono en CI, ver git history pre-2026-07-28).",
        "refreshedAt": datetime.now().isoformat(),
        "source": f"Pershing/NetX360 via canonical/{snapshot_date}/positions.json (sync_ucits_nav_from_pershing.py)",
        "snapshot_date": snapshot_date,
        "navs": navs,
    }
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    print(f"Saved: {OUTPUT_FILE}  ({len(navs)} NAVs)")

    if stale:
        ALERTS_DIR.mkdir(parents=True, exist_ok=True)
        alert_file = ALERTS_DIR / f"ucits_price_stale_{today.isoformat()}.json"
        with open(alert_file, "w", encoding="utf-8") as f:
            json.dump({
                "date": today.isoformat(),
                "source": "sync_ucits_nav_from_pershing.py",
                "error": f"El precio de Pershing (NetX360) para estos UCITS tiene mas de "
                         f"{MAX_STALE_BDAYS} dias habiles: {', '.join(stale.keys())}. "
                         "Probable falla del download diario de NetX360 (positions.xlsx) "
                         "varios dias seguidos.",
                "accion": "Revisar netx360_download_*.json en data/_alerts/ de los ultimos dias "
                          "y/o correr dashboard_v2/ingest/netx360_auto.py manualmente.",
                "detail": stale,
            }, f, indent=2, ensure_ascii=False)
        print(f"  ALERTA stale -> {alert_file.name}: {list(stale.keys())}")


if __name__ == "__main__":
    main()
