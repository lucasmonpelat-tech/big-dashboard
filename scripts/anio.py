# -*- coding: utf-8 -*-
"""
anio.py -- el anio en curso y su ancla, en UN solo lugar.

POR QUE EXISTE (2026-12-24, cierre anual pedido por Lucas)
---------------------------------------------------------
El "31-Dic-2025" estaba escrito a mano en 18 archivos ("2025-12-31", "anchors_2026",
"price_2025_dec_31"...). El 2-Ene-2027 todo eso hubiera seguido midiendo el YTD contra
2025. Ahora sale de aca y cambia solo con el calendario.

    ANIO            anio en curso                         2026 -> 2027
    ANCLA_YTD       ultimo dia del anio anterior          "2025-12-31" -> "2026-12-31"
    CLAVE_ANCLAS    clave en year_start_anchors.json      "anchors_2026" -> "anchors_2027"
    campo("price")  campo del ancla por fondo             "price_2025_dec_31" -> "price_2026_dec_31"

Para probar el cambio de anio sin esperar: variable de entorno BIG_HOY=2027-01-04.
"""
import os
from datetime import date


def hoy() -> date:
    v = os.environ.get("BIG_HOY")
    return date.fromisoformat(v) if v else date.today()


ANIO = hoy().year
ANCLA_YTD = f"{ANIO - 1}-12-31"
CLAVE_ANCLAS = f"anchors_{ANIO}"


def campo(nombre: str, anio: int | None = None) -> str:
    """campo('price') -> 'price_2025_dec_31' (para el anio en curso)."""
    return f"{nombre}_{(anio or ANIO) - 1}_dec_31"


def ancla_de(anio: int) -> str:
    return f"{anio - 1}-12-31"
