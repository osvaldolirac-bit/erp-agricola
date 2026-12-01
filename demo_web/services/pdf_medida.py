"""Cantidades del PDF que no son pesos: hectáreas, horas y metros cúbicos.

El generador trata como plata todo número que no reconoce. Un 4,5 ha
pasaba por el redondeo de pesos y quedaba en un entero.
"""
from __future__ import annotations

_COLUMNAS = {
    "ha",
    "há",
    "hectarea",
    "hectáreas",
    "hectareas",
    "hectárea",
    "superficie",
    "hora",
    "horas",
    "m3",
    "m³",
}


def es_columna_medida(col_n) -> bool:
    """La columna es superficie, tiempo o caudal, no un monto."""
    col = str(col_n or "").lower().strip()
    return col in _COLUMNAS


def fmt_medida(item) -> str:
    """Decimal chileno, sin ceros de más. El vacío sigue vacío."""
    if item is None:
        return ""
    s = str(item).strip().replace("—", "").replace("–", "").replace("−", "")
    if s in ("", "-", "None"):
        return ""
    try:
        n = float(s)
    except (TypeError, ValueError):
        return str(item).strip()
    txt = f"{n:.2f}".rstrip("0").rstrip(".")
    return txt.replace(".", ",")
