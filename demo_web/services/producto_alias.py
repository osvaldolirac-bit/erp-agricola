"""Nombres de factura que corresponden a un producto ya existente en bodega."""
from __future__ import annotations


def _plano(nombre: str) -> str:
    return " ".join((nombre or "").upper().replace("(", " ").replace(")", " ").split())


def nombre_producto_bodega(nombre: str) -> str:
    """EVOLUTION SL es el mismo producto que EVOLUTION FIFTY."""
    plano = _plano(nombre)
    if plano == "EVOLUTION SL" or plano.startswith("EVOLUTION SL "):
        return "EVOLUTION FIFTY"
    return (nombre or "").strip()
