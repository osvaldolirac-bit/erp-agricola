"""Tenant en links públicos (registro riego, salida petróleo, cosecha): ?tenant= gana sobre sesión."""
from __future__ import annotations

from flask import request, session

# Endpoints sin login donde el operador abre un URL con token (WhatsApp / QR).
_PUBLIC_LINK_ENDPOINTS = frozenset(
    {
        "registro_riego.formulario",
        "salida_petroleo.formulario",
        "stock_bodega_link.formulario",
        "stock_bodega_link.kardex",
        "stock_bodega_link.pdf_kardex",
        "auth.cosecha_formulario",
    }
)


def tenant_slug_from_query() -> str:
    return (request.args.get("tenant") or request.form.get("tenant") or "").strip().lower()


def slug_link_publico(raw: str | None) -> str:
    """Sin tenant, el link antiguo sigue en La Concepción. Un slug indicado se respeta."""
    slug = str(raw or "").strip().lower()
    return slug or "concepcion"


def tenant_para_url_publica() -> str:
    try:
        from demo_web.services.tenant_scope import tenant_slug

        slug = (tenant_slug() or "").strip().lower()
    except Exception:
        slug = ""
    if slug:
        return slug
    try:
        from flask import g, has_request_context

        if has_request_context():
            slug = str(getattr(g, "tenant_slug", None) or session.get("tenant_slug") or "").strip().lower()
            if slug:
                return slug
    except Exception:
        pass
    return "concepcion"


def agregar_tenant_url(url: str) -> str:
    """La Concepción conserva el link antiguo. Demo, Espino y prueba llevan su tenant."""
    slug = tenant_para_url_publica()
    if slug and slug != "concepcion" and "tenant=" not in url:
        url += f"&tenant={slug}"
    return url


def tenant_slug_for_request(endpoint: str | None = None) -> str | None:
    ep = endpoint if endpoint is not None else (request.endpoint or "")
    if ep in _PUBLIC_LINK_ENDPOINTS:
        q = tenant_slug_from_query()
        if q:
            return slug_link_publico(q)
        # Links WhatsApp antiguos sin ?tenant=: no heredar sesión web (p. ej. Espino).
        return "concepcion"
    slug = session.get("tenant_slug")
    return str(slug).strip().lower() if slug else None
