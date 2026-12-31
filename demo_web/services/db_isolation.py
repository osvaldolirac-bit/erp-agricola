"""Aísla las bases de operación real del demo y de los tenants de prueba.

Crear un tenant, reiniciar Agrícola o inicializar el demo no puede abrir ni
reescribir La Concepción, El Espino, Río Maipo ni Comercial LC.
"""
from __future__ import annotations

import os
import sqlite3
from typing import Any

_FIJAS = (
    "/root/erp_concepcion_v6.db",
    "/root/espino/erp_espino.db",
    "/root/riomaipo/data/riomaipo_erp.db",
    "/root/riomaipo/data/comercial_lc.db",
)
_ENV = ("ERP_LC_DB", "ERP_ESPINO_DB", "ERP_RIOMAIPO_DB", "ERP_COMERCIAL_LC_DB")
_SLUGS = ("concepcion", "espino")


def _abs(path: str | None) -> str:
    return os.path.abspath(str(path or ""))


def rutas_db_operativas() -> set[str]:
    rutas = {_abs(p) for p in _FIJAS}
    for env_name in _ENV:
        val = (os.environ.get(env_name) or "").strip()
        if val:
            rutas.add(_abs(val))
    try:
        from demo_web.tenants import TENANTS, get_tenant

        for slug in _SLUGS:
            tenant = TENANTS.get(slug) or get_tenant(slug)
            if tenant and tenant.get("db"):
                rutas.add(_abs(str(tenant["db"])))
    except Exception:
        pass
    return rutas


def es_db_operativa(path: str | None) -> bool:
    if not path:
        return False
    return _abs(path) in rutas_db_operativas()


def assert_ruta_demo_segura(db_path: str | None, *, accion: str) -> None:
    if es_db_operativa(db_path):
        raise RuntimeError(
            f"Bloqueado: {accion} no puede usar una base operativa ({_abs(db_path)})"
        )


def assert_destino_prueba(db_path: str | None) -> None:
    assert_ruta_demo_segura(db_path, accion="crear tenant de prueba")
    destino = _abs(db_path)
    pruebas = _abs((os.environ.get("ERP_PRUEBAS_DIR") or "/root/pruebas/agricola").strip())
    if not destino.startswith(pruebas + os.sep):
        raise RuntimeError("Bloqueado: la base de prueba quedó fuera de su carpeta")


def huella_db(path: str) -> dict[str, Any] | None:
    if not path or not os.path.isfile(path):
        return None
    conn = sqlite3.connect(f"file:{_abs(path)}?mode=ro", uri=True)
    try:
        tablas = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        huella: dict[str, Any] = {"path": _abs(path)}
        if "facturas" in tablas:
            huella["facturas"] = conn.execute("SELECT COUNT(*), MAX(id) FROM facturas").fetchone()
        if "bitacora" in tablas:
            huella["bitacora"] = conn.execute("SELECT COUNT(*), MAX(id) FROM bitacora").fetchone()
        if "schema_meta" in tablas:
            row = conn.execute(
                "SELECT valor FROM schema_meta WHERE clave='demo_datos_v7'"
            ).fetchone()
            huella["demo_datos_v7"] = row[0] if row else None
        if "prorrateo_cc" in tablas:
            huella["ccs"] = tuple(
                r[0] for r in conn.execute("SELECT centro_costo FROM prorrateo_cc ORDER BY 1")
            )
        return huella
    finally:
        conn.close()


def huellas_operativas() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(rutas_db_operativas()):
        huella = huella_db(path)
        if huella is not None:
            out[path] = huella
    return out


def _regresion(antes: dict[str, Any], despues: dict[str, Any] | None) -> bool:
    if despues is None:
        return True
    if antes.get("demo_datos_v7") in (None, "") and despues.get("demo_datos_v7"):
        return True
    for clave in ("facturas", "bitacora"):
        previo = antes.get(clave)
        actual = despues.get(clave)
        if not previo or not actual:
            continue
        if actual[0] < previo[0] or (actual[1] or 0) < (previo[1] or 0):
            return True
    ccs_antes = set(antes.get("ccs") or ())
    ccs_despues = set(despues.get("ccs") or ())
    if ccs_antes and not ccs_antes.issubset(ccs_despues):
        return True
    return False


def assert_operativas_intactas(antes: dict[str, dict[str, Any]], *, accion: str) -> None:
    """Falla si una base operativa perdió datos o recibió la marca del seed demo."""
    despues = huellas_operativas()
    danadas = [
        path
        for path, huella in antes.items()
        if _regresion(huella, despues.get(path))
    ]
    if danadas:
        raise RuntimeError(
            f"Bloqueado: {accion} alteró una base operativa: {', '.join(danadas)}"
        )
