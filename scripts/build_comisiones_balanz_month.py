"""Arma la hoja del mes en `Dropbox/Balanz/2026/Comisiones 2026.xlsx` (comisiones Balanz, IFA).

Copia la ultima hoja del libro (con su bloque de calculo), le pega SOLO las filas del mes del export
crudo de Balanz y recalcula las referencias. Hace backup en Crudo/ antes de escribir.

Reglas (aprendidas Oct-2026):
- Solo filas con FechaConcertacion dentro del mes, MAS las filas "Fondos"/"Fondos Off" con fecha del mes
  siguiente: el export de Balanz las trae PROVISORIAS con fecha futura (Oct-2026: 30-Nov) y pertenecen al mes
  liquidado. Antes se descartaban y la factura salio ARS 2,8M corta (Balanz pidio nota de credito).
  Como son provisorias, el script las incluye pero AVISA ("fondos_provisorios" en el JSON): el total
  correcto es el del detalle final que devuelve Balanz; compararlo ANTES de emitir la factura.
- Las demas filas de otros meses (boletos de los primeros dias del mes siguiente) NO entran.
- La fila "Alquiler de Titulos" va ultima de los datos.
- TC = CotizacionDolar (col M) de la fila del alquiler (= la cotizacion de cierre que da Lucas).
- Factura a Balanz = Net 50% de Segundo (asesor 5, con su alquiler) x TC.

Uso:
    python scripts/build_comisiones_balanz_month.py --export "C:/.../Comisiones (17).xlsx" --month 10 --year 2026
    (--xlsx para probar sobre una copia; --dry-run no guarda)
Ultima linea de salida: JSON con el resumen (para armar el mail).
"""
import argparse
import copy
import datetime as dt
import json
import re
import shutil
import sys
import warnings
from pathlib import Path

import openpyxl

warnings.filterwarnings("ignore")
LIBRO = Path(r"C:\Users\lmonp\Dropbox\Balanz\2026\Comisiones 2026.xlsx")
ABBR = {1: "ENE", 2: "FEB", 3: "MAR", 4: "ABR", 5: "MAY", 6: "JUN", 7: "JUL", 8: "AGO",
        9: "SEP", 10: "OCT", 11: "NOV", 12: "DIC"}
ASESOR = {"lucas": ("pampa capital asset management 7 (i)", "ifa 6271 (i)"),
          "segundo": ("pampa capital asset management 5",),
          "fede": ("pampa capital asset management 6",)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", required=True)
    ap.add_argument("--month", type=int, required=True)
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--xlsx", default=str(LIBRO))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--replace", action="store_true", help="reemplaza la hoja del mes si ya existe (hace backup)")
    a = ap.parse_args()
    P = Path(a.xlsx)
    abbr = ABBR[a.month]

    exp = openpyxl.load_workbook(a.export).active
    rows = [list(r) for r in exp.iter_rows(min_row=2, values_only=True) if r[0]]
    en_mes = [r for r in rows if r[0].year == a.year and r[0].month == a.month]
    prov = [r for r in rows if str(r[4]).startswith("Fondos") and r[0].date() > dt.date(a.year, a.month, 28)
            and (r[0].year, r[0].month) != (a.year, a.month)]
    mes = en_mes + prov
    descartadas = len(rows) - len(mes)
    prov_usd = round(sum(r[13] or 0 for r in prov), 2)
    alq = [r for r in mes if str(r[4]).startswith("Alquiler")]
    if len(alq) != 1:
        sys.exit(f"ERROR: esperaba 1 fila de alquiler en el mes, hay {len(alq)}")
    data = [r for r in mes if not str(r[4]).startswith("Alquiler")] + alq
    TC = alq[0][12]
    N = 1 + len(data)

    wb = openpyxl.load_workbook(P)
    if abbr in wb.sheetnames:
        if not a.replace:
            sys.exit(f"Ya existe la hoja {abbr}: no la piso (usar --replace).")
        if not a.dry_run:
            shutil.copy2(P, P.parent / "Crudo" / f"Comisiones 2026.{dt.date.today():%Y%m%d}-pre-{abbr}-replace.bak.xlsx")
        del wb[abbr]
    tpl = wb[wb.sheetnames[-1]]
    T_N = max(r for r in range(2, tpl.max_row + 1) if str(tpl.cell(r, 5).value).startswith("Alquiler"))
    SHIFT = N - T_N
    if not a.dry_run and not a.replace:
        shutil.copy2(P, P.parent / "Crudo" / f"Comisiones 2026.{dt.date.today():%Y%m%d}-pre-{abbr}.bak.xlsx")
    new = wb.copy_worksheet(tpl)
    new.title = abbr

    block = {}
    for row in tpl.iter_rows(min_row=T_N + 1, max_row=tpl.max_row):
        for c in row:
            if c.value is not None or c.has_style:
                block[(c.row, c.column)] = (c.value, copy.copy(c._style))
    style_row = [copy.copy(tpl.cell(2, c)._style) for c in range(1, 29)]
    blank = copy.copy(tpl.cell(2000, 1)._style)
    for r in range(2, new.max_row + 1):
        for c in range(1, 29):
            new.cell(r, c).value = None
            new.cell(r, c)._style = copy.copy(blank)
    for i, r in enumerate(data):
        for c, v in enumerate(r, 1):
            cell = new.cell(2 + i, c)
            cell.value = v
            cell._style = copy.copy(style_row[c - 1])

    pat = re.compile(r"(\$?)([A-Z]{1,2})(\$?)(\d+)")

    def mapref(m):
        row = int(m.group(4))
        nr = N if row == T_N else (N - 1 if row == T_N - 1 else (row + SHIFT if row > T_N else row))
        return f"{m.group(1)}{m.group(2)}{m.group(3)}{nr}"

    for (r, c), (v, st) in block.items():
        if isinstance(v, str) and v.startswith("="):
            v = "".join(p if p.startswith('"') else pat.sub(mapref, p) for p in re.split(r'("[^"]*")', v))
        new.cell(r + SHIFT, c).value = v
        new.cell(r + SHIFT, c)._style = st
    for (r, c), (v, _) in block.items():
        if v == "TC":
            new.cell(r + SHIFT, c + 1).value = TC
        elif isinstance(v, dt.datetime):
            new.cell(r + SHIFT, c).value = dt.datetime(a.year, a.month, 1)
        elif isinstance(v, str) and v in set(ABBR.values()):
            new.cell(r + SHIFT, c).value = abbr
    if not a.dry_run:
        wb.save(P)

    def gross(keys, hasta):
        return sum((new.cell(r, 14).value or 0) for r in range(2, hasta + 1)
                   if str(new.cell(r, 15).value or "").lower() in keys)
    luc = gross(ASESOR["lucas"], N - 1)
    seg = gross(ASESOR["segundo"], N)
    fed = gross(ASESOR["fede"], N - 1)
    tot = sum((new.cell(r, 14).value or 0) for r in range(2, N + 1))
    iva = sum((new.cell(r, 11).value or 0) for r in range(2, N + 1))
    iva_ap, pesos_ap = iva * 0.6, tot * TC * 0.6
    grav = 100 * iva_ap / 21
    fact_balanz = {"gravados": round(grav, 2), "iva_21": round(iva_ap, 2),
                   "no_gravados": round(pesos_ap - grav, 2), "total_iva_incl": round(pesos_ap + iva_ap, 2),
                   "nota": "Factura de PAMPA a BALANZ (FCE). El 1c de diferencia vs lo que informa Balanz es redondeo."}
    res = {"hoja": abbr, "filas": len(data), "descartadas_otros_meses": descartadas, "tc": TC,
           "total_usd": round(tot, 2), "check": round(tot - luc - seg - fed, 2),
           "asesores": {k: {"gross": round(v, 2), "net50": round(v / 2, 2), "net_ars": round(v / 2 * TC, 2)}
                        for k, v in (("lucas", luc), ("segundo", seg), ("fede", fed))},
           "factura_personal_segundo_ars": round(seg / 2 * TC, 2),
           "factura_a_balanz": fact_balanz, "guardado": not a.dry_run,
           "fondos_provisorios": {"filas": len(prov), "usd": prov_usd,
                                  "aviso": "Filas Fondos con fecha del mes siguiente incluidas (provisorias): confirmar el total contra el detalle final de Balanz antes de facturar" if prov else None}}
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
