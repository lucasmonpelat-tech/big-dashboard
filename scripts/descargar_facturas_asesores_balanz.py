"""Baja de Gmail (IMAP) las facturas y notas de credito que mandan Segundo y Fede por mail y las archiva
en `Dropbox/Balanz/2026/Facturas/`.

Contexto: cada mes Lucas manda "Comisiones BALANZ" a Segundo y Fede; cada uno responde en esa cadena con
su factura (su 50%) adjunta. Si Balanz corrige montos, mandan nota de credito + factura nueva: se archivan TODAS.

Nombre: `<Factura|Nota de Credito> <Segundo|Fede> Balanz <Mes> <anio> (<pv>-<numero>).pdf`
No pisa nada: si el mismo PDF (por contenido) ya esta en la carpeta, lo saltea.

Uso:
    python scripts/descargar_facturas_asesores_balanz.py                 # mes anterior al de hoy
    python scripts/descargar_facturas_asesores_balanz.py --mes 10 --anio 2026
    python scripts/descargar_facturas_asesores_balanz.py --out C:\\tmp     # prueba

Mails del mes M: ventana del 1 de M+1 al 1 de M+2. Imprime un JSON (bajadas con tipo/numero/total/periodo,
ya_estaban, faltan = asesores sin ningun PDF).
"""
import argparse
import email
import hashlib
import imaplib
import io
import json
import re
import sys
from datetime import date, timedelta
from email.header import decode_header
from pathlib import Path

import keyring
from pypdf import PdfReader

CARPETA = Path(r"C:\Users\lmonp\Dropbox\Balanz\2026\Facturas")
MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto",
         "Septiembre", "Octubre", "Noviembre", "Diciembre"]
ASESORES = {"Segundo": "segundopodesta@gmail.com", "Fede": "federico.gustavo.dominguez@gmail.com"}
ASUNTO = "Balanz"  # cubre "Comisiones BALANZ" y "Factura Octubre Balanz-CORRECCION"


def _dec(s):
    return "".join(t.decode(c or "utf-8", "replace") if isinstance(t, bytes) else t
                   for t, c in decode_header(s or ""))


def _datos_pdf(data):
    """tipo, numero, total, periodo, emision leidos del PDF de ARCA (texto de la 1a pagina)."""
    try:
        t = PdfReader(io.BytesIO(data)).pages[0].extract_text()
    except Exception:
        return {"tipo": "Factura", "numero": None, "total": None, "periodo": None}
    tipo = "Nota de Credito" if re.search(r"NOTA DE CR", t) else "Factura"
    n = re.search(r"Comp\. Nro:\s*(\d{5})\s*(\d{8})", t)
    montos = [float(x.replace(".", "").replace(",", ".")) for x in re.findall(r"\d{3,},\d{2}(?!\d)", t)]
    fechas = re.findall(r"\d{2}/\d{2}/20\d\d", t)
    return {"tipo": tipo, "numero": f"{n.group(1)}-{n.group(2)}" if n else None,
            "total": max(montos) if montos else None,
            "periodo": f"{fechas[0]} a {fechas[1]}" if len(fechas) >= 2 else None,
            "emision": fechas[3] if len(fechas) >= 4 else None}


def main():
    hoy = date.today()
    ant = hoy.replace(day=1) - timedelta(days=1)
    ap = argparse.ArgumentParser()
    ap.add_argument("--mes", type=int, default=ant.month)
    ap.add_argument("--anio", type=int, default=ant.year)
    ap.add_argument("--out", default=str(CARPETA))
    a = ap.parse_args()
    mes = MESES[a.mes - 1]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    desde = date(a.anio + (a.mes == 12), a.mes % 12 + 1, 1)
    hasta = date(desde.year + (desde.month == 12), desde.month % 12 + 1, 1)
    hashes = {hashlib.sha1(p.read_bytes()).hexdigest() for p in out.glob("*.pdf")}

    user = keyring.get_password("big-gmail-otp", "email")
    pw = keyring.get_password("big-gmail-otp", "apppass")
    if not user or not pw:
        print(json.dumps({"error": "faltan credenciales Gmail en keyring (big-gmail-otp)"}))
        return 1
    m = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    m.login(user, pw)
    m.select("INBOX", readonly=True)

    res = {"mes": f"{mes} {a.anio}", "bajadas": [], "ya_estaban": [], "faltan": []}
    for nombre, addr in ASESORES.items():
        typ, ids = m.search(None, "FROM", f'"{addr}"', "SUBJECT", f'"{ASUNTO}"',
                            "SINCE", desde.strftime("%d-%b-%Y"), "BEFORE", hasta.strftime("%d-%b-%Y"))
        vistos = 0
        for i in ids[0].split():
            msg = email.message_from_bytes(m.fetch(i, "(RFC822)")[1][0][1])
            fecha_mail = str(email.utils.parsedate_to_datetime(msg["Date"]).date())
            for p in msg.walk():
                fn = _dec(p.get_filename())
                if not fn.lower().endswith(".pdf"):
                    continue
                data = p.get_payload(decode=True)
                vistos += 1
                h = hashlib.sha1(data).hexdigest()
                d = _datos_pdf(data)
                sufijo = f" ({d['numero']})" if d["numero"] else ""
                destino = out / f"{d['tipo']} {nombre} Balanz {mes} {a.anio}{sufijo}.pdf"
                if h in hashes or destino.exists():
                    res["ya_estaban"].append(destino.name)
                    continue
                destino.write_bytes(data)
                hashes.add(h)
                res["bajadas"].append({"asesor": nombre, "archivo": destino.name, "tipo": d["tipo"],
                                       "numero": d["numero"], "total": d["total"], "periodo": d["periodo"],
                                       "emision": d.get("emision"), "fecha_mail": fecha_mail,
                                       "adjunto_original": fn})
        if vistos == 0:
            res["faltan"].append(nombre)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
