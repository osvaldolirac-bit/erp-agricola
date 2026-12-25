"""Compra Link: enlace de campo para registrar boletas y facturas.

Abre una página propia, como riego o petróleo. No pasa por el inicio del ERP.
La primera vez pide la clave del ERP en esta misma página.
La compra queda pendiente hasta que un administrador la autoriza.
"""
from __future__ import annotations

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
    guardar_clave,
    leer_foto,
    manifest_lector,
    registrar_pendiente,
    url_lector_publico,
)

bp = Blueprint("lector_compras", __name__)


def _sesion_lista() -> bool:
    return bool(session.get("email") and session.get("tenant_slug"))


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

    if request.method == "POST" and (request.form.get("action") or "") == "entrar":
        error = _entrar()
        if not error and not session.get("lector_pendiente"):
            return redirect(url_for("lector_compras.pagina"))
        pendiente = session.get("lector_pendiente")

    if not _sesion_lista():
        return render_template(
            "lector_compras/form.html",
            acceso=True,
            error=error,
            pendiente=pendiente,
            enlace=url_lector_publico(),
        )

    demo = get_demo_module()
    bind_user_session(session["email"], session.get("rol") or "")
    if not demo.puede_acceder_modulo("Compras"):
        return render_template(
            "lector_compras/form.html",
            acceso=False,
            sin_permiso=True,
            enlace=url_lector_publico(),
        )

    conn = demo.conectar_db()
    try:
        demo._migrar_tipo_gasto_operacional(conn)
        if request.method == "POST":
            action = request.form.get("action") or ""
            result = None
            if action == "leer_documento":
                result = leer_foto(conn)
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

    return render_template(
        "lector_compras/form.html",
        acceso=False,
        sin_permiso=False,
        error=error,
        aviso=aviso,
        enlace=url_lector_publico(),
        **ctx,
    )
