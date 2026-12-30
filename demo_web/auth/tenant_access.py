"""Acceso multi-tenant por email (LC, Espino, Demo)."""
from __future__ import annotations

from demo_web.tenants import get_tenant, list_tenants

_SWITCHABLE_KINDS = frozenset({"lc", "demo", "espino", "prueba"})


def _tenant_access_row(email: str, tenant: dict) -> dict | None:
    slug = str(tenant.get("slug") or "").strip().lower()
    if tenant.get("kind") not in _SWITCHABLE_KINDS:
        return None
    try:
        from demo_web.services.erp_loader import using_tenant_db

        with using_tenant_db(slug) as erp:
            conn = erp.conectar_db()
            try:
                from demo_web.auth.user_db import fetch_bridge_user

                row = fetch_bridge_user(conn, email)
            finally:
                conn.close()
            if not row:
                return None
            if not erp.usuario_prueba_vigente(row[2]):
                return None
            rol = (
                erp.normalizar_rol_usuario(row[1], row[0])
                if hasattr(erp, "normalizar_rol_usuario")
                else row[1]
            )
            return {
                "slug": slug,
                "nombre": tenant.get("nombre") or slug,
                "descripcion": tenant.get("descripcion") or "",
                "rol": rol,
            }
    except Exception:
        return None


def list_accessible_tenants(email: str) -> list[dict]:
    em = (email or "").strip()
    if not em:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for tenant in list_tenants():
        slug = str(tenant.get("slug") or "").strip().lower()
        if slug in seen:
            continue
        row = _tenant_access_row(em, tenant)
        if row:
            seen.add(slug)
            out.append(row)
    return out


def tenant_access_option(email: str, slug: str) -> dict | None:
    tenant = get_tenant(slug)
    if not tenant:
        return None
    return _tenant_access_row(email, tenant)


def sesion_es_portal_aparte(slug: str) -> bool:
    """GlobalGAP consultor no entra al cambiador de empresas agrícolas.

    Si el mismo correo también está en La Concepción, la sesión del portal
    no debe devolverse al dashboard agrícola.
    """
    return (slug or "").strip().lower() == "globalgap"


def sesion_puede_estar_en(slug: str, accessible: list[dict]) -> bool:
    """False cuando la empresa de la sesión no está en las bases de ese email.

    Lista vacía (fallo al leer) no corta la sesión.
    """
    cur = (slug or "").strip().lower()
    if not cur or not accessible:
        return True
    return any(str(t.get("slug") or "").strip().lower() == cur for t in accessible)


def email_dueno_prueba(slug: str | None) -> str:
    wanted = str(slug or "").strip().lower()
    if not wanted.startswith("prueba-"):
        return ""
    try:
        from demo_web.tenants_prueba import _leer_registro

        row = _leer_registro().get(wanted)
    except Exception:
        return ""
    if not isinstance(row, dict):
        return ""
    return str(row.get("email") or "").strip().lower()


def tenant_visible_en_cambio(email: str, slug: str | None) -> bool:
    """El tenant de prueba solo aparece en Cambiar empresa para su propio usuario.

    Las cuentas de consola pueden entrar por la consola, pero no deben ver
    ese tenant como otra empresa del dueño.
    """
    wanted = str(slug or "").strip().lower()
    if not wanted.startswith("prueba-"):
        return True
    dueno = email_dueno_prueba(wanted)
    return bool(dueno) and (email or "").strip().lower() == dueno


def other_tenant_switch_options(
    accessible: list[dict],
    current_slug: str | None,
    email: str | None = None,
) -> list[dict]:
    cur = (current_slug or "").strip().lower()
    em = (email or "").strip()
    out = []
    for tenant in accessible:
        slug = str(tenant.get("slug") or "").strip().lower()
        if slug == cur:
            continue
        if em and not tenant_visible_en_cambio(em, slug):
            continue
        out.append(tenant)
    return out
