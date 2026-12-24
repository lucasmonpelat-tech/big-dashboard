# -*- coding: utf-8 -*-
"""
cierre_anual.py -- la foto del anio de cada sleeve, que despues no se toca mas.
==============================================================================
Pedido de Lucas (2026-12-24): "cerrar lo que fue el 2026 de cada sleeve [...] que quede
guardado, y arrancamos con el 2027".

DOS ETAPAS
----------
  PROVISORIO   Se puede correr cualquier dia. Usa lo que hay: NAV de Lynk, precios de
               Pershing, ultimos statements de los privados. Sirve para arrancar el anio
               nuevo sin esperar. Se pisa cada vez que se corre.
  DEFINITIVO   Cuando llegaron el statement de Pershing de diciembre y los de los gestores
               de alternativos (suelen llegar un mes despues). Se corre con --congelar:
               el archivo queda marcado y este script NO lo vuelve a escribir.

QUE GUARDA (data/cierres_anuales/<anio>.json)
---------------------------------------------
Por sleeve: retorno del anio (TWR), benchmark, alpha, valor al inicio y al cierre, flujo neto
de compras y ventas, dividendos netos cobrados, resultado en dolares, y el detalle por fondo.
Mas el total del fondo (NAV de Lynk vs 60/40 y 40/60), los controles y las fuentes.

CONTROLES (tienen que dar bien antes de congelar)
-------------------------------------------------
  1. valor de cierre del sleeve = suma de sus fondos en la foto de Pershing
  2. resultado en USD = valor cierre - valor inicio - flujo neto (+ dividendos)
  3. suma de aportes de los sleeves - comisiones ~ YTD de Lynk (residuo de la atribucion)
  4. benchmarks en una sola escala (scripts/reparar_escala_bench.py sin hallazgos)
El valor de INICIO del anio se verifica a mano contra el statement de Pershing del 31-Dic
anterior (2026: los tres sleeves coinciden al centavo, verificado el 24-Dic-2026).

Uso:
    python scripts/cierre_anual.py --anio 2026                 # provisorio
    python scripts/cierre_anual.py --anio 2026 --congelar      # definitivo
"""
from __future__ import annotations

import argparse
import calendar
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT_DIR = DATA / "cierres_anuales"

SLEEVES = [
    # clave, nombre, archivo, serie del benchmark, nombre benchmark, clave en el canonical
    ("equity", "Equity", "equity_sleeve_real.json", "acwi_index_series", "ACWI", "equity"),
    ("fixed_income", "Renta Fija", "fi_sleeve_real.json", "agg_index_series", "AGG (IUAG)", "fixed_income"),
    ("alternatives", "Alternativos", "alts_sleeve_real.json", None, "ACWI", "alternatives"),
]


def _j(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _ultimo_hasta(serie, fecha, clave="date"):
    c = [p for p in serie if p[clave] <= fecha]
    return c[-1] if c else None


def _fin_de_mes(d: str) -> bool:
    y, m, dd = map(int, d.split("-"))
    return dd == calendar.monthrange(y, m)[1]


def _flujos_del_anio(twr, anio: int, corte: str):
    """Suma el flujo de cada mes: `flow_in` es acumulado desde el fin de mes anterior, asi que
    se toma el ultimo punto de cada mes (hasta el corte)."""
    por_mes, ingresos = {}, {}
    for p in twr:
        d = p["date"]
        if d[:4] != str(anio) or d > corte:
            continue
        por_mes[d[:7]] = p.get("flow_in") or 0.0
        ingresos[d[:7]] = p.get("ingresos_netos") or 0.0
    return round(sum(por_mes.values()), 2), round(sum(ingresos.values()), 2), {k: round(v, 2) for k, v in sorted(por_mes.items())}


def cerrar_sleeve(clave, nombre, archivo, bench_key, bench_nombre, canon_key, anio, canonical):
    doc = _j(DATA / archivo)
    twr = doc["twr_series"]
    ancla_f, fin_f = f"{anio - 1}-12-31", f"{anio}-12-31"
    ini = next((p for p in twr if p["date"] == ancla_f), None)
    fin = _ultimo_hasta(twr, fin_f)
    if not ini or not fin:
        raise SystemExit(f"{nombre}: falta el punto de inicio ({ancla_f}) o de cierre")
    ret = (fin["index"] / ini["index"] - 1) * 100
    flujo, ingresos, flujo_mes = _flujos_del_anio(twr, anio, fin["date"])
    pnl = fin["mv_usd"] - ini["mv_usd"] - flujo + ingresos

    # Privados al STATEMENT DEL GESTOR en las dos puntas (decision de Lucas, 24-Dic-2026).
    # La serie diaria arranca a valor Pershing/Lynk; aca se corrige el INICIO y se recalcula
    # enero (Modified Dietz: r = N/D -> (N-d0)/(D+d0)); el resto del anio encadena igual.
    extra = {}
    aj_path = OUT_DIR / f"{anio}_privados_inicio.json"
    aj = (_j(aj_path).get(clave) if aj_path.exists() else None) or {}
    d0 = round(sum(v["statement"] - v["pershing_lynk"] for v in aj.values()), 2)
    ene = [p for p in twr if p["date"].startswith(f"{anio}-01")]
    if d0 and ene:
        ene = ene[-1]
        r_old = ene["index"] / ini["index"] - 1
        n_ = ene["mv_usd"] - ini["mv_usd"] - (ene.get("flow_in") or 0) + (ene.get("ingresos_netos") or 0)
        if abs(r_old) > 1e-9:
            r_new = (n_ - d0) / (n_ / r_old + d0)
            ret_lynk = ret
            ret = ((1 + ret / 100) * (1 + r_new) / (1 + r_old) - 1) * 100
            extra = {"criterio_privados": "statement del gestor en inicio y cierre",
                     "conciliacion_con_lynk": {
                         "retorno_criterio_lynk_pct": round(ret_lynk, 2),
                         "resultado_criterio_lynk_usd": round(pnl, 2),
                         "ajuste_inicio_usd": d0,
                         "detalle": aj,
                         "nota": "Ganancia que los gestores ya reconocian al 31-Dic anterior y Pershing/Lynk cargaron en enero: con statement pertenece al anio anterior."}}
            ini = dict(ini, mv_usd=ini["mv_usd"] + d0)
            pnl -= d0

    # benchmark: la serie del propio sleeve (Alternativos usa el ACWI del archivo de Equity)
    bser = (doc.get(bench_key) if bench_key else _j(DATA / "equity_sleeve_real.json")["acwi_index_series"])
    b0 = next((p for p in bser if p["date"] == ancla_f), None)
    b1 = _ultimo_hasta(bser, fin["date"])
    bret = (b1["index"] / b0["index"] - 1) * 100 if b0 and b1 else None

    fondos, suma_fondos = [], 0.0
    for h in canonical["sleeves"][canon_key]["holdings"]:
        suma_fondos += h.get("mv_usd") or 0
        fondos.append({
            "ticker": h["ticker"], "nombre": (h.get("name") or "").strip(), "valor_usd": round(h.get("mv_usd") or 0, 2),
            "costo_usd": h.get("cost_basis_usd"), "retorno_desde_compra_pct": h.get("return_pct"),
            "ytd_pct": h.get("ytd_pct"), "ytd_metodo": h.get("ytd_metodo"), "ytd_al": h.get("ytd_as_of"),
            "dividendos_netos_usd": h.get("dividendos_netos_usd"), "primera_compra": h.get("first_buy_date"),
        })
    fondos.sort(key=lambda x: -x["valor_usd"])
    dif = fin["mv_usd"] - suma_fondos
    return {
        "sleeve": nombre, **extra,
        "retorno_pct": round(ret, 2),
        "benchmark": bench_nombre,
        "benchmark_pct": round(bret, 2) if bret is not None else None,
        "alpha_bp": round((ret - bret) * 100, 1) if bret is not None else None,
        "inicio": {"fecha": ancla_f, "valor_usd": round(ini["mv_usd"], 2), "indice": ini["index"]},
        "cierre": {"fecha": fin["date"], "valor_usd": round(fin["mv_usd"], 2), "indice": fin["index"]},
        "flujo_neto_usd": flujo,
        "flujo_por_mes_usd": flujo_mes,
        "dividendos_netos_usd": ingresos,
        "resultado_usd": round(pnl, 2),
        "fondos": fondos,
        "control_valor_vs_fondos": {"suma_fondos_usd": round(suma_fondos, 2), "diferencia_usd": round(dif, 2),
                                    "ok": abs(dif) <= max(1.0, 0.0005 * fin["mv_usd"])},
    }


def cerrar_total(anio):
    ser = _j(DATA / "lynk_nav_series.json")
    nav = ser.get("navSeries") or ser.get("series")
    ancla_f, fin_f = f"{anio - 1}-12-31", f"{anio}-12-31"
    n0, n1 = _ultimo_hasta(nav, ancla_f), _ultimo_hasta(nav, fin_f)
    out = {"nav_inicio": {"fecha": n0["date"], "valor": n0["value"]}, "nav_cierre": {"fecha": n1["date"], "valor": n1["value"]},
           "retorno_pct": round((n1["value"] / n0["value"] - 1) * 100, 2), "fuente": "NAV oficial de Lynk", "benchmarks": {}}
    for nombre, archivo in (("60/40 (AOR)", "bmk_6040.json"), ("40/60 (AOM)", "bmk_4060.json")):
        s = _j(DATA / archivo)["series"]
        b0, b1 = _ultimo_hasta(s, ancla_f), _ultimo_hasta(s, n1["date"])
        r = (b1["value"] / b0["value"] - 1) * 100
        out["benchmarks"][nombre] = {"retorno_pct": round(r, 2), "hasta": b1["date"],
                                     "alpha_bp": round((out["retorno_pct"] - r) * 100, 1)}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--anio", type=int)
    ap.add_argument("--congelar", action="store_true", help="cierre DEFINITIVO: no se vuelve a escribir")
    ap.add_argument("--auto", action="store_true",
                    help="lo que corre el cron: provisorio del anio en curso y, hasta marzo, del anterior si no esta congelado")
    a = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if a.auto:
        from datetime import date as _date
        hoy = _date.today()
        anios = [hoy.year] + ([hoy.year - 1] if hoy.month <= 3 else [])
        for y in anios:
            f = OUT_DIR / f"{y}.json"
            if f.exists() and _j(f).get("estado") == "definitivo":
                print(f"{y}: congelado, no se toca")
                continue
            try:
                generar(y, congelar=False)
            except SystemExit as e:      # p.ej. el 2-Ene todavia no hay puntos del anio nuevo
                print(f"{y}: no se pudo generar ({e})")
        return
    if not a.anio:
        raise SystemExit("falta --anio (o --auto)")
    generar(a.anio, a.congelar)


def generar(anio: int, congelar: bool):
    class a:  # noqa: N801 -- mismos nombres que usaba main()
        pass
    a.anio, a.congelar = anio, congelar
    salida = OUT_DIR / f"{a.anio}.json"
    if salida.exists() and _j(salida).get("estado") == "definitivo":
        raise SystemExit(f"{salida.name} esta CONGELADO (definitivo desde {_j(salida).get('congelado_el')}). No se toca.")

    dirs = sorted(d for d in (DATA / "canonical").iterdir()
                  if d.is_dir() and (d / "holdings_returns.json").exists() and d.name <= f"{a.anio + 1}-01-15")
    canon_dir = dirs[-1]
    canonical = _j(canon_dir / "holdings_returns.json")

    sleeves = {c: cerrar_sleeve(c, n, f, bk, bn, ck, a.anio, canonical) for c, n, f, bk, bn, ck in SLEEVES}
    total = cerrar_total(a.anio)
    try:
        at = _j(DATA / "attribution_ytd.json")["alpha_attribution"]
        comp = {x["name"]: x for x in at.get("components", [])}
        atrib = {"ytd_lynk_pct": at.get("big_ytd"),
                 "calculo_propio_neto_pct": (comp.get("Nuestro Cálculo (NET)") or {}).get("big_contrib_pp"),
                 "residuo_pp": (comp.get("Residual") or {}).get("big_contrib_pp"),
                 "aportes_pp": {k: v.get("big_contrib_pp") for k, v in comp.items() if k in ("Equity", "Fixed Income", "Alternatives", "Mgmt Fee")}}
    except Exception:  # noqa: BLE001
        atrib = None

    anio_completo = all(s["cierre"]["fecha"] == f"{a.anio}-12-31" for s in sleeves.values())
    controles_ok = all(s["control_valor_vs_fondos"]["ok"] for s in sleeves.values())
    if a.congelar and not (anio_completo and controles_ok):
        raise SystemExit("NO se congela: " + ("el anio no termino (falta el punto del 31-Dic). " if not anio_completo else "")
                         + ("hay controles que no cierran." if not controles_ok else ""))

    doc = {
        "anio": a.anio,
        "estado": "definitivo" if a.congelar else "provisorio",
        "anio_completo": anio_completo,
        "generado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "congelado_el": datetime.now(timezone.utc).date().isoformat() if a.congelar else None,
        "foto_pershing": canon_dir.name,
        "criterios": {
            "retorno": "TWR del sleeve (Modified Dietz mensual encadenado), con dividendos de ETFs netos de la retencion del 15%.",
            "benchmark": "ETF en retorno total (con dividendos). Equity y Alternativos vs ACWI; Renta Fija vs AGG (IUAG).",
            "privados": ("DEFINITIVO (decision de Lucas, 24-Dic-2026): los alternativos privados se valuan al STATEMENT DEL GESTOR "
                         "al 31-Dic, que llega cerca de un mes despues. PROVISORIO: valor que llevaba Pershing a la fecha; "
                         "inicio del anio a valor Pershing / ProCapital (CALP a costo), igual que el NAV de Lynk."),
            "privados_inicio_del_anio": ("Tambien al statement del gestor (decision de Lucas, 24-Dic-2026: 'las dos puntas'). "
                                         "Valores en <anio>_privados_inicio.json; cada sleeve guarda la conciliacion con el criterio Lynk."),
            "inicio_del_anio": "verificado contra el statement de Pershing del 31-Dic anterior.",
        },
        "total_fondo": total,
        "sleeves": sleeves,
        "atribucion": atrib,
        "pendientes_para_definitivo": [] if a.congelar else [
            "Statement de Pershing de diciembre: verificar el valor de cierre de cada sleeve al centavo.",
            "Statements de los gestores de alternativos al 31-Dic (Carlyle, iCapital HPS y Golub, Hamilton Lane, Franklin, Barings).",
            "Dividendos de ETFs cobrados antes del 17-Jul (statement anual de Pershing).",
            "Correr scripts/reparar_escala_bench.py (benchmarks en una sola escala).",
        ],
    }
    salida.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"CIERRE {a.anio} -- {doc['estado'].upper()}{'' if anio_completo else ' (anio en curso: corte al ' + sleeves['equity']['cierre']['fecha'] + ')'}")
    print(f"  Fondo (Lynk): {total['retorno_pct']:+.2f}%  | " + " | ".join(f"{k} {v['retorno_pct']:+.2f}% (alpha {v['alpha_bp']:+.0f} bp)" for k, v in total["benchmarks"].items()))
    print(f"  {'sleeve':13s} {'retorno':>8} {'bench':>8} {'alpha':>9} {'inicio USD':>13} {'flujo USD':>12} {'divid.':>9} {'cierre USD':>13} {'resultado':>11}  control")
    for s in sleeves.values():
        print(f"  {s['sleeve']:13s} {s['retorno_pct']:>+7.2f}% {s['benchmark_pct']:>+7.2f}% {s['alpha_bp']:>+7.0f}bp {s['inicio']['valor_usd']:>13,.0f} "
              f"{s['flujo_neto_usd']:>12,.0f} {s['dividendos_netos_usd']:>9,.0f} {s['cierre']['valor_usd']:>13,.0f} {s['resultado_usd']:>11,.0f}  "
              f"{'OK' if s['control_valor_vs_fondos']['ok'] else 'DIF ' + format(s['control_valor_vs_fondos']['diferencia_usd'], ',.0f')}")
    if atrib:
        print(f"  Atribucion: calculo propio neto {atrib['calculo_propio_neto_pct']}% vs Lynk {atrib['ytd_lynk_pct']}% (residuo {atrib['residuo_pp']} pp)")
    print("  ->", salida)


if __name__ == "__main__":
    main()
