"""Compra Link: enlace de campo para registrar boletas y facturas.

Abre una página propia, como riego o petróleo. No pasa por el inicio del ERP.
La primera vez pide la clave del ERP en esta misma página.
La compra queda pendiente hasta que un administrador la autoriza.
"""
from __future__ import annotations

import time

from flask import (
    Blueprint,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from demo_web.services.demo_loader import bind_user_session, get_demo_module
from demo_web.services.native.compras_lector import (
    SW_LECTOR,
    contexto_lector,
    crear_proveedor_desde_lectura,
    guardar_clave,
    leer_foto,
    manifest_lector,
    registrar_pendiente,
    url_lector_publico,
)

bp = Blueprint("lector_compras", __name__)

INACTIVIDAD_SEGUNDOS = 600
CLAVE_ACTIVIDAD = "compra_link_last_activity"


def _sesion_lista() -> bool:
    return bool(session.get("email") and session.get("tenant_slug"))


def _marcar_actividad() -> None:
    session[CLAVE_ACTIVIDAD] = time.time()


def _sesion_inactiva() -> bool:
    if not _sesion_lista():
        return False
    try:
        ultimo = float(session.get(CLAVE_ACTIVIDAD) or 0)
    except (TypeError, ValueError):
        ultimo = 0
    if ultimo <= 0:
        return False
    return (time.time() - ultimo) > INACTIVIDAD_SEGUNDOS


def _cerrar_sesion() -> None:
    session.clear()


def _empresas_del_usuario(email: str) -> list[dict]:
    """Empresas donde existe ese correo, igual que Cambiar empresa del ERP."""
    try:
        from demo_web.auth.tenant_access import list_accessible_tenants

        return list_accessible_tenants(email)
    except ImportError:
        pass
    from demo_web.auth.user_db import fetch_bridge_user
    from demo_web.services.erp_loader import get_erp_module_for
    from demo_web.tenants import list_tenants

    out = []
    for tenant in list_tenants():
        if tenant.get("kind") not in {"lc", "demo", "espino"}:
            continue
        slug = str(tenant.get("slug") or "").strip().lower()
        try:
            erp = get_erp_module_for(slug)
            conn = erp.conectar_db()
            try:
                row = fetch_bridge_user(conn, email)
            finally:
                conn.close()
            if not row or not erp.usuario_prueba_vigente(row[2]):
                continue
            rol = (
                erp.normalizar_rol_usuario(row[1], row[0])
                if hasattr(erp, "normalizar_rol_usuario")
                else row[1]
            )
            out.append(
                {
                    "slug": slug,
                    "nombre": tenant.get("nombre") or slug,
                    "rol": rol,
                }
            )
        except Exception:
            continue
    return out


def _contexto_empresa() -> dict:
    from demo_web.tenants import get_tenant

    email = (session.get("email") or "").strip()
    actual = (session.get("tenant_slug") or "").strip().lower()
    empresas = _empresas_del_usuario(email)
    tenant = get_tenant(actual) or {}
    otras = [e for e in empresas if str(e.get("slug") or "").strip().lower() != actual]
    return {
        "empresa_actual": tenant.get("nombre") or actual,
        "empresas_cambio": otras,
        "usuario_email": email,
    }


def _cambiar_empresa() -> str | None:
    from demo_web.auth.routes import _activate_session

    email = (session.get("email") or "").strip()
    slug = (request.form.get("tenant_slug") or "").strip().lower()
    actual = (session.get("tenant_slug") or "").strip().lower()
    if not email or not slug:
        return "No se pudo cambiar de empresa."
    if slug == actual:
        return None
    try:
        from demo_web.services.mantenimiento import en_mantenimiento

        if en_mantenimiento(slug):
            return "Esa empresa está en mantención."
    except Exception:
        pass
    elegida = next(
        (e for e in _empresas_del_usuario(email) if str(e.get("slug") or "").strip().lower() == slug),
        None,
    )
    if not elegida:
        return "Su usuario no tiene acceso a esa empresa."
    try:
        _activate_session(
            email=email,
            rol=elegida.get("rol") or "operador",
            tenant_slug=slug,
            accessible_tenants=_empresas_del_usuario(email),
        )
    except TypeError:
        _activate_session(
            email=email,
            rol=elegida.get("rol") or "operador",
            tenant_slug=slug,
        )
    session.pop("login_next", None)
    session["compra_link_aviso"] = f"Ahora está en {elegida.get('nombre') or slug}."
    _marcar_actividad()
    return None


def _entrar() -> str | None:
    from demo_web.auth.routes import _activate_session, _find_login_matches

    email = (request.form.get("email") or "").strip()
    password = request.form.get("password") or ""
    elegido = (request.form.get("tenant_slug") or "").strip().lower()
    pendiente = session.get("lector_pendiente") or {}
    if elegido and pendiente.get("options"):
        elegido_match = next((m for m in pendiente["options"] if m.get("slug") == elegido), None)
        if not elegido_match:
            return "Elija una empresa válida."
    else:
        if not email or not password:
            return "Ingrese correo y clave del ERP."
        matches = _find_login_matches(email, password)
        if not matches:
            return "Correo o clave incorrectos."
        if len(matches) > 1:
            session["lector_pendiente"] = {
                "email": matches[0]["email"],
                "options": matches,
            }
            return None
        elegido_match = matches[0]
    session.pop("lector_pendiente", None)
    session.pop("login_next", None)
    _activate_session(
        email=elegido_match["email"],
        rol=elegido_match["rol"],
        tenant_slug=elegido_match["slug"],
    )
    session.pop("login_next", None)
    _marcar_actividad()
    return None


def _guardar_lectura(demo, conn) -> dict:
    return registrar_pendiente(demo, conn)


@bp.route("/lector-compras", methods=["GET", "POST"])
def pagina():
    if request.args.get("manifest") == "1":
        start = url_for("lector_compras.pagina")
        icon = url_for("static", filename="apple-touch-icon.png")
        return jsonify(manifest_lector(start, icon))
    if request.args.get("sw") == "1":
        resp = Response(SW_LECTOR, mimetype="application/javascript")
        resp.headers["Service-Worker-Allowed"] = url_for("lector_compras.pagina")
        return resp

    error = None
    aviso = None
    pendiente = session.get("lector_pendiente")

    if request.method == "POST" and (request.form.get("action") or "") in {"salir", "salir_inactividad"}:
        inactiva = (request.form.get("action") or "") == "salir_inactividad"
        _cerrar_sesion()
        if inactiva:
            return redirect(url_for("lector_compras.pagina", inactividad=1))
        return redirect(url_for("lector_compras.pagina"))

    if _sesion_inactiva():
        _cerrar_sesion()
        if request.method == "POST" and (request.form.get("action") or "") == "actividad":
            return jsonify({"ok": False, "error": "inactividad"}), 401
        error = "La sesión se cerró por inactividad. Vuelva a entrar."
        pendiente = None

    if request.method == "POST" and (request.form.get("action") or "") == "actividad":
        if not _sesion_lista():
            return jsonify({"ok": False, "error": "inactividad"}), 401
        _marcar_actividad()
        return ("", 204)

    if request.method == "POST" and (request.form.get("action") or "") == "entrar":
        error = _entrar()
        if not error and not session.get("lector_pendiente"):
            return redirect(url_for("lector_compras.pagina"))
        pendiente = session.get("lector_pendiente")

    if request.method == "POST" and (request.form.get("action") or "") == "cambiar_empresa":
        if not _sesion_lista():
            return redirect(url_for("lector_compras.pagina"))
        error = _cambiar_empresa()
        if not error:
            return redirect(url_for("lector_compras.pagina"))

    if not _sesion_lista():
        if not error and request.args.get("inactividad") == "1":
            error = "La sesión se cerró por inactividad. Vuelva a entrar."
        return render_template(
            "lector_compras/form.html",
            acceso=True,
            error=error,
            pendiente=pendiente,
            enlace=url_lector_publico(),
        )

    _marcar_actividad()
    aviso = session.pop("compra_link_aviso", None) or aviso
    empresa = _contexto_empresa()

    demo = get_demo_module()
    bind_user_session(session["email"], session.get("rol") or "")
    if not demo.puede_acceder_modulo("Compras"):
        return render_template(
            "lector_compras/form.html",
            acceso=False,
            sin_permiso=True,
            error=error,
            aviso=aviso,
            enlace=url_lector_publico(),
            inactividad_segundos=INACTIVIDAD_SEGUNDOS,
            **empresa,
        )

    conn = demo.conectar_db()
    try:
        demo._migrar_tipo_gasto_operacional(conn)
        if request.method == "POST":
            action = request.form.get("action") or ""
            result = None
            if action == "leer_documento":
                result = leer_foto(conn)
            elif action == "crear_proveedor_lectura":
                result = crear_proveedor_desde_lectura(demo, conn)
            elif action == "guardar_lectura":
                result = _guardar_lectura(demo, conn)
            elif action == "guardar_clave_gemini":
                if not demo.es_admin() or demo.es_solo_lectura():
                    result = {"ok": False, "msg": "Solo el administrador puede guardar la clave."}
                else:
                    result = guardar_clave(conn, request.form.get("clave_gemini") or "")
            if result:
                if result.get("ok"):
                    aviso = result.get("msg")
                else:
                    error = result.get("msg")
        ctx = contexto_lector(demo, conn)
    finally:
        conn.close()

    _marcar_actividad()
    return render_template(
        "lector_compras/form.html",
        acceso=False,
        sin_permiso=False,
        error=error,
        aviso=aviso,
        enlace=url_lector_publico(),
        inactividad_segundos=INACTIVIDAD_SEGUNDOS,
        **empresa,
        **ctx,
    )
