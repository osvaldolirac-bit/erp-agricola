"""Widget de días restantes del periodo de prueba en el Dashboard."""
from __future__ import annotations

from datetime import date

from demo_web.demo_probar import dias_restantes_prueba, es_permanente


def _slug_actual() -> str:
    try:
        from flask import has_request_context, session

        if has_request_context():
            return str(session.get("tenant_slug") or "").strip().lower()
    except Exception:
        pass
    try:
        from demo_web.services.erp_loader import current_tenant

        tenant = current_tenant() or {}
        return str(tenant.get("slug") or "").strip().lower()
    except Exception:
        return ""


def _fecha_usuario(conn, email: str) -> str:
    try:
        row = conn.execute(
            "SELECT fecha_expira FROM usuarios WHERE lower(email)=lower(?)",
            ((email or "").strip(),),
        ).fetchone()
    except Exception:
        return ""
    if not row or not row[0]:
        return ""
    return str(row[0]).strip()


def _fecha_tenant_prueba(slug: str) -> str:
    try:
        from demo_web.tenants_prueba import fecha_expira_de_slug

        return fecha_expira_de_slug(slug)
    except Exception:
        return ""


def _fecha_txt(fecha_expira: str) -> str:
    try:
        return date.fromisoformat(fecha_expira[:10]).strftime("%d-%m-%Y")
    except ValueError:
        return fecha_expira


def contexto_widget_prueba(conn, email: str, rol: str) -> dict:
    """Datos del widget. Vacío si este Dashboard no debe mostrarlo."""
    vacio = {"prueba_widget": None}
    slug = _slug_actual()
    es_prueba = slug.startswith("prueba-")
    if slug != "demo" and not es_prueba:
        return vacio

    rol_n = (rol or "").strip().lower()
    fecha = _fecha_usuario(conn, email)
    if es_prueba and not fecha:
        fecha = _fecha_tenant_prueba(slug)
    elif slug == "demo":
        if rol_n == "super_admin" or es_permanente(email) or not fecha:
            return vacio

    dias = dias_restantes_prueba(fecha)
    if dias is None or dias < 0:
        return vacio

    if dias == 0:
        valor = "Hoy"
        etiqueta = "último día de prueba"
    elif dias == 1:
        valor = "1"
        etiqueta = "día restante"
    else:
        valor = str(dias)
        etiqueta = "días restantes"

    alerta = dias <= 3
    meta = f"Vence el {_fecha_txt(fecha)}"
    if alerta:
        meta += " · contacte al admin para extender"
    return {
        "prueba_widget": {
            "valor": valor,
            "etiqueta": etiqueta,
            "meta": meta,
            "alerta": alerta,
            "dias": dias,
        }
    }
