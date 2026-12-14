# -*- coding: utf-8 -*-
"""
==========================================================================
  REGLA NUMERO UNO  --  SOLO LA CUENTA DEL FONDO. NUNCA CLIENTES.
==========================================================================
Pedido de Lucas, 2026-12-10. No se negocia y no se "flexibiliza para debug".

El robot de NetX360 existe para UNA cosa: bajar los activos de la cuenta del
fondo BIG (LSERIES DAC, JXD101380). El usuario con el que entra puede ver
otras cuentas de la firma, que son de CLIENTES. De esas cuentas este sistema:

  1. NO abre ninguna. La unica cuenta que se puede seleccionar es la del fondo.
  2. NO descarga nada. Un XLSX que no sea de la cuenta del fondo se BORRA en el
     acto y la corrida se corta.
  3. NO guarda nada: ni screenshot, ni HTML, ni texto de pantalla, ni numero de
     cuenta, ni nombre, ni saldo. Tampoco "solo para diagnosticar".
  4. NO imprime nada en el log (los logs y artifacts de GitHub los puede leer
     mas gente que el dashboard).
  5. NO procesa nada: los parsers rechazan cualquier archivo de otra cuenta.

Si algun dia hace falta sumar una cuenta, se agrega ACA, a mano y con el OK
explicito de Lucas. En ningun otro lugar del codigo se escribe un numero de
cuenta ni se decide que cuenta es valida.

LIMITE HONESTO: para llegar a la cuenta del fondo, NetX360 muestra primero la
cuenta por defecto del usuario y la lista de cuentas. El navegador del robot
pasa por esas pantallas unos segundos; lo que garantiza este modulo es que de
ahi no se lee, no se guarda y no se imprime nada. Que el usuario directamente
NO PUEDA ver otras cuentas solo lo puede configurar Pershing (usuario de solo
lectura restringido a la cuenta del fondo).
"""
from __future__ import annotations

import re
from pathlib import Path

# La UNICA lista de cuentas permitidas de todo el sistema.
CUENTAS_PERMITIDAS = frozenset({"JXD101380"})   # BIG Fund -- LSERIES DAC
CUENTA_FONDO = "JXD101380"

# Formato de numero de cuenta Pershing: 3 alfanumericos + 6 digitos.
# OJO: tambien matchea algunos IDs de activos (USD999997, G37271460), asi que
# sirve para decidir "ante la duda no guardo", NO para validar archivos.
_PATRON_CUENTA = re.compile(r"\b(?=[A-Z0-9]{0,2}[A-Z])[A-Z0-9]{3}\d{6}\b")

# Encabezados de columna que, si existen en un export, traen numero de cuenta.
_COLUMNAS_CUENTA = {"account", "account number", "account no", "account #", "acct"}


class CuentaNoPermitida(RuntimeError):
    """Se intento tocar una cuenta que no es la del fondo. Regla numero uno."""


def es_permitida(cuenta) -> bool:
    return str(cuenta or "").strip().upper() in CUENTAS_PERMITIDAS


def exigir_cuenta_permitida(cuenta, donde: str = "") -> None:
    """Corta la ejecucion si la cuenta no es la del fondo.

    El mensaje NO incluye la cuenta rechazada: si es de un cliente, no tiene
    que quedar escrita en un log ni en una alerta.
    """
    if not es_permitida(cuenta):
        raise CuentaNoPermitida(
            "REGLA 1: cuenta no permitida%s. Solo se trabaja con la cuenta del "
            "fondo. No se muestra cual era." % (f" en {donde}" if donde else ""))


def hay_cuentas_ajenas(texto: str) -> bool:
    """True si el texto contiene algo con forma de numero de cuenta que no es
    la del fondo. Conservador a proposito: ante la duda, True."""
    for m in _PATRON_CUENTA.findall((texto or "").upper()):
        if m not in CUENTAS_PERMITIDAS:
            return True
    return False


def verificar_xlsx(path, nombre_original: str | None = None) -> tuple[bool, str]:
    """¿Este export de NetX360 es de la cuenta del fondo y solo de ella?

    Chequea (a) el nombre del archivo, (b) la linea 'Account: ...' de la
    metadata y (c) cualquier columna de numero de cuenta. El motivo que
    devuelve nunca incluye la cuenta ajena.
    """
    import openpyxl

    path = Path(path)
    # nombre_original: el robot guarda el archivo con un nombre temporal hasta
    # verificarlo, asi que el nombre que cuenta es el que propuso Pershing.
    # (Bug 11 al 14-Dic-2026: se chequeaba el nombre temporal y se rechazaba
    # TODO export bueno. Tres dias sin posiciones nuevas.)
    stem = Path(nombre_original).stem if nombre_original else path.stem
    if not any(stem.upper().endswith("_" + c) for c in CUENTAS_PERMITIDAS):
        return False, "el nombre del archivo no termina en la cuenta del fondo"

    # Se lee todo y se CIERRA el archivo antes de decidir: en Windows un XLSX
    # abierto no se puede borrar, y si no es del fondo hay que borrarlo.
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            todas = list(wb.worksheets[0].iter_rows(values_only=True))
        finally:
            wb.close()
    except Exception as e:  # noqa: BLE001
        return False, f"no se pudo abrir para verificar ({type(e).__name__})"
    filas = todas[:40]

    cuenta_meta, header_idx = None, None
    for i, fila in enumerate(filas):
        llenas = [v for v in fila if v is not None]
        if len(llenas) >= 5:
            header_idx = i
            break
        v = fila[0] if fila else None
        if isinstance(v, str) and ":" in v:
            k, val = v.split(":", 1)
            if k.strip().lower() == "account":
                cuenta_meta = val.strip()

    if cuenta_meta is None:
        return False, "el archivo no declara cuenta en su encabezado"
    if not es_permitida(cuenta_meta):
        return False, "el encabezado declara una cuenta que no es la del fondo"

    if header_idx is not None:
        cols = [i for i, h in enumerate(filas[header_idx])
                if isinstance(h, str) and h.strip().lower() in _COLUMNAS_CUENTA]
        if cols:
            for fila in todas[header_idx + 1:]:
                for c in cols:
                    v = fila[c] if c < len(fila) else None
                    if v not in (None, "", "-") and not es_permitida(v):
                        return False, "hay filas de una cuenta que no es la del fondo"
    return True, "ok"
