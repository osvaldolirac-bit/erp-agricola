"""Tenants de prueba Agrícola visibles en la consola mientras se valida el alta."""
from __future__ import annotations

import json
import os
from typing import Any


def _registro_path() -> str:
    status_dir = (os.environ.get("ERP_STATUS_DIR") or "/root/erp_status").strip() or "/root/erp_status"
    return os.path.join(status_dir, "tenants_prueba_agricola.json")


def _leer_registro() -> dict[str, Any]:
    path = _registro_path()
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        return {}
    return {}


def tenants_prueba_consola() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for slug, row in sorted(_leer_registro().items()):
        if not isinstance(row, dict):
            continue
        db = str(row.get("db") or "").strip()
        if not slug.startswith("prueba-") or not db or not os.path.isfile(db):
            continue
        nombre = str(row.get("nombre") or "Prueba Agrícola").strip() or "Prueba Agrícola"
        email = str(row.get("email") or "").strip()
        expira = str(row.get("fecha_expira") or "").strip()
        detalle = " · ".join(part for part in (email, f"vence {expira}" if expira else "") if part)
        out.append(
            {
                "slug": slug,
                "nombre": f"Prueba · {nombre}",
                "descripcion": detalle or "Prueba exclusiva con datos propios",
                "producto": "agricola",
                "kind": "demo",
                "db": db,
                "secrets": str(row.get("secrets") or ""),
                "nombre_erp": "ERP Agrícola · Prueba",
                "url": "/agricola/",
                "url_dashboard": "/agricola/m/dashboard",
                "url_admin": "/agricola/m/admin",
                "estado": "prueba",
                "es_prueba": True,
            }
        )
    return out
