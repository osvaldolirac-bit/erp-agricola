"""Tenants exclusivos para cada usuario de prueba Agrícola."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any

from demo_web.demo_probar import (
    CLAVE_DEMO,
    DEMO_DIAS_PRUEBA,
    crear_usuario_demo,
    fecha_fin_prueba,
    usuario_prueba_vigente,
)
from demo_web.tenants import get_tenant

MAX_PRUEBAS_ACTIVAS = 20
REGISTRO_NAME = "tenants_prueba_agricola.json"


def _status_dir() -> str:
    status_dir = (os.environ.get("ERP_STATUS_DIR") or "/root/erp_status").strip() or "/root/erp_status"
    try:
        os.makedirs(status_dir, exist_ok=True)
    except Exception:
        status_dir = "/tmp"
    return status_dir


def registro_path() -> str:
    return os.path.join(_status_dir(), REGISTRO_NAME)


def pruebas_dir() -> str:
    path = (os.environ.get("ERP_PRUEBAS_DIR") or "/root/pruebas/agricola").strip() or "/root/pruebas/agricola"
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        path = os.path.join(_status_dir(), "pruebas_agricola")
        os.makedirs(path, exist_ok=True)
    return path


def slug_prueba(email: str) -> str:
    digest = hashlib.sha256((email or "").strip().lower().encode("utf-8")).hexdigest()[:10]
    return f"prueba-{digest}"


def es_slug_prueba(slug: str | None) -> bool:
    return str(slug or "").strip().lower().startswith("prueba-")


def fecha_expira_de_slug(slug: str | None) -> str:
    wanted = str(slug or "").strip().lower()
    if not wanted:
        return ""
    row = _leer_registro().get(wanted)
    if not isinstance(row, dict):
        return ""
    return str(row.get("fecha_expira") or "").strip()


def _leer_registro() -> dict[str, Any]:
    path = registro_path()
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        return {}
    return {}


def _guardar_registro(data: dict[str, Any]) -> None:
    path = registro_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def listar_tenants_prueba() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for slug, row in sorted(_leer_registro().items()):
        if not isinstance(row, dict):
            continue
        db = str(row.get("db") or "").strip()
        if not db or not os.path.isfile(db):
            continue
        out.append(
            {
                "slug": slug,
                "erp_app": "demo",
                "kind": "prueba",
                "nombre": row.get("nombre") or "Prueba Agrícola",
                "nombre_erp": "ERP Agrícola · Prueba",
                "db": db,
                "secrets": row.get("secrets") or "",
                "descripcion": "Prueba exclusiva con datos propios",
                "email": row.get("email") or "",
                "fecha_expira": row.get("fecha_expira") or "",
            }
        )
    return out


def tenant_prueba(slug: str | None) -> dict[str, Any] | None:
    wanted = str(slug or "").strip().lower()
    if not es_slug_prueba(wanted):
        return None
    for tenant in listar_tenants_prueba():
        if tenant["slug"] == wanted:
            return tenant
    return None


def _email_en_tenant(db_path: str, email: str) -> bool:
    if not db_path or not os.path.isfile(db_path):
        return False
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(usuarios)")}
        campo = "email" if "email" in cols else "usuario" if "usuario" in cols else ""
        if not campo:
            return False
        row = conn.execute(
            f"SELECT 1 FROM usuarios WHERE lower({campo})=lower(?)",
            (email,),
        ).fetchone()
        return bool(row)
    except Exception:
        return False
    finally:
        conn.close()


def email_en_tenant_operativo(email: str) -> bool:
    """Lee, sin escribir, si el correo ya pertenece a un tenant operativo."""
    email_n = (email or "").strip().lower()
    if not email_n:
        return False
    for slug in ("concepcion", "espino", "globalgap"):
        tenant = get_tenant(slug)
        if tenant and _email_en_tenant(str(tenant.get("db") or ""), email_n):
            return True
    return False


def _pruebas_activas(registro: dict[str, Any]) -> int:
    n = 0
    for row in registro.values():
        if isinstance(row, dict) and usuario_prueba_vigente(str(row.get("fecha_expira") or "")):
            n += 1
    return n


def _base_limpia(origen: str, destino: str) -> None:
    from demo_web.services.db_isolation import assert_destino_prueba, assert_ruta_demo_segura

    assert_ruta_demo_segura(origen, accion="copiar origen de prueba")
    assert_destino_prueba(destino)
    src = sqlite3.connect(f"file:{origen}?mode=ro", uri=True)
    dst = sqlite3.connect(destino)
    try:
        src.backup(dst)
        tablas = [
            r[0]
            for r in dst.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('schema_meta', 'sqlite_sequence')"
            )
        ]
        dst.execute("PRAGMA foreign_keys=OFF")
        for tabla in tablas:
            dst.execute(f'DELETE FROM "{tabla}"')
        dst.execute("PRAGMA foreign_keys=ON")
        # schema_meta se conserva para las marcas de versión, pero la clave de
        # Gemini del demo no debe quedar en el tenant de prueba.
        dst.execute(
            "DELETE FROM schema_meta WHERE clave=?",
            ("gemini_api_key_compras",),
        )
        dst.commit()
    finally:
        src.close()
        dst.close()
    renovar_tokens_publicos(destino)


def renovar_tokens_publicos(db_path: str) -> None:
    """Cada tenant de prueba recibe tokens propios. No copia los del DEMO."""
    import secrets

    from demo_web.services.db_isolation import assert_destino_prueba

    assert_destino_prueba(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_meta (clave TEXT PRIMARY KEY, valor TEXT)"
        )
        for clave in (
            "salida_petroleo_token_v1",
            "registro_riego_token_v1",
            "stock_bodega_link_token_v1",
        ):
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (clave, valor) VALUES (?, ?)",
                (clave, secrets.token_urlsafe(24)),
            )
        conn.commit()
    finally:
        conn.close()


def crear_tenant_prueba(
    *,
    email: str,
    nombre: str,
    telefono: str,
    dias: int = DEMO_DIAS_PRUEBA,
    clave: str = CLAVE_DEMO,
) -> tuple[bool, str, str, str]:
    """Crea o renueva el tenant exclusivo. Devuelve ok, mensaje, vencimiento y db."""
    email_n = (email or "").strip().lower()
    if not email_n or "@" not in email_n:
        return False, "Correo inválido.", "", ""
    if email_en_tenant_operativo(email_n):
        return False, "Ese correo ya pertenece a un ERP activo. Usa otro mail para la prueba.", "", ""

    demo = get_tenant("demo") or {}
    origen = str(demo.get("db") or "")
    secrets = str(demo.get("secrets") or "")
    if not origen or not os.path.isfile(origen):
        return False, "Demo no disponible.", "", ""

    slug = slug_prueba(email_n)
    registro = _leer_registro()
    existente = registro.get(slug) if isinstance(registro.get(slug), dict) else None
    db_path = str((existente or {}).get("db") or os.path.join(pruebas_dir(), f"{slug}.db"))

    if not existente and _pruebas_activas(registro) >= MAX_PRUEBAS_ACTIVAS:
        return False, "Hay demasiadas pruebas activas. Intenta más tarde.", "", ""

    from demo_web.services.db_isolation import (
        assert_destino_prueba,
        assert_operativas_intactas,
        assert_ruta_demo_segura,
        huellas_operativas,
    )

    assert_ruta_demo_segura(origen, accion="crear tenant de prueba")
    assert_destino_prueba(db_path)
    antes = huellas_operativas()
    creado_ahora = False
    try:
        if not os.path.isfile(db_path):
            _base_limpia(origen, db_path)
            creado_ahora = True
        ok, msg, exp = crear_usuario_demo(
            db_path=db_path,
            email=email_n,
            nombre=nombre,
            telefono=telefono,
            dias=dias,
            clave=clave,
        )
        if not ok:
            if creado_ahora and os.path.isfile(db_path):
                os.remove(db_path)
            assert_operativas_intactas(antes, accion="crear tenant de prueba")
            return False, msg, "", ""
        asegurar_usuarios_consola(db_path, origen)
        registro[slug] = {
            "email": email_n,
            "nombre": (nombre or "").strip() or "Prueba Agrícola",
            "db": db_path,
            "secrets": secrets,
            "fecha_expira": exp or fecha_fin_prueba(dias),
            "creado": (existente or {}).get("creado") or datetime.now(timezone.utc).isoformat(),
        }
        _guardar_registro(registro)
        assert_operativas_intactas(antes, accion="crear tenant de prueba")
        return True, "Usuario listo.", exp, db_path
    except Exception:
        if creado_ahora and os.path.isfile(db_path):
            try:
                os.remove(db_path)
            except Exception:
                pass
        try:
            assert_operativas_intactas(antes, accion="crear tenant de prueba")
        except Exception:
            return False, "La creación se detuvo porque una base operativa cambió.", "", ""
        return False, "No se pudo crear el acceso. Intenta de nuevo.", "", ""


def _emails_consola() -> list[str]:
    master_db = (os.environ.get("ERP_MASTER_DB") or "/root/erp_master.db").strip()
    if not master_db or not os.path.isfile(master_db):
        return []
    conn = sqlite3.connect(f"file:{master_db}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(master_usuarios)")}
        if "email" not in cols:
            return []
        activo = "AND COALESCE(activo, 1)=1" if "activo" in cols else ""
        rows = conn.execute(
            f"SELECT email FROM master_usuarios WHERE email IS NOT NULL {activo}"
        ).fetchall()
        return [str(r[0]).strip().lower() for r in rows if str(r[0] or "").strip()]
    except Exception:
        return []
    finally:
        conn.close()


def asegurar_usuarios_consola(db_path: str, demo_db: str) -> None:
    """Deja en el tenant de prueba las cuentas de consola que ya existen en el DEMO.

    Copia solo esas filas. No escribe el DEMO ni las bases operativas.
    """
    emails = _emails_consola()
    if not emails or not db_path or not os.path.isfile(db_path):
        return
    if not demo_db or not os.path.isfile(demo_db):
        return
    src = sqlite3.connect(f"file:{demo_db}?mode=ro", uri=True)
    dst = sqlite3.connect(db_path)
    try:
        for email in emails:
            existe = dst.execute(
                "SELECT 1 FROM usuarios WHERE lower(email)=lower(?)",
                (email,),
            ).fetchone()
            if existe:
                continue
            row = src.execute(
                "SELECT email, password, rol FROM usuarios WHERE lower(email)=lower(?)",
                (email,),
            ).fetchone()
            if not row:
                continue
            dst.execute(
                """
                INSERT INTO usuarios (email, password, rol, fecha_expira, modulos)
                VALUES (?, ?, ?, NULL, '')
                """,
                (row[0], row[1], row[2] or "super_admin"),
            )
        dst.commit()
    finally:
        src.close()
        dst.close()


def eliminar_tenant_prueba(email: str) -> None:
    """Borra un tenant de prueba de ensayo. No toca otras bases."""
    slug = slug_prueba(email)
    registro = _leer_registro()
    row = registro.pop(slug, None)
    _guardar_registro(registro)
    db_path = str((row or {}).get("db") or "")
    if db_path and os.path.isfile(db_path) and os.path.abspath(db_path).startswith(os.path.abspath(pruebas_dir())):
        os.remove(db_path)
