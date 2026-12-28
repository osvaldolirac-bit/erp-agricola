"""Arma una cotización Comercial con Gemini.

El pedido puede venir en texto, en una foto o en un PDF. La propuesta
queda en el formulario de Nueva cotización para revisarla y guardarla.
No aprueba, no crea cuenta por cobrar y no mueve bodega.
La clave es la misma de Administración → API.
"""
from __future__ import annotations

import base64
import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from flask import flash, redirect, render_template, request, session, url_for

from rmweb import core
from rmweb.compra_link import clave_gemini

SESION_BORRADOR = "cotizacion_ia_borrador"
MODELOS = ("gemini-3.5-flash-lite", "gemini-flash-latest")
MAX_ARCHIVO = 8 * 1024 * 1024
MAX_TEXTO = 12000
TIPOS_VENTA = ("servicio", "producto", "arriendo")

PROMPT = """Armas una cotización para un ERP comercial chileno.
Responde solo con un JSON, sin texto alrededor.

Usa el pedido escrito y, si viene, la foto o el PDF.
No inventes precios. Si el pedido o el documento no trae un precio, deja precio_unitario en null.
Si un dato no está, déjalo vacío o null.
Los montos van en pesos chilenos, sin puntos de miles y sin signo $.
No calcules gastos generales, utilidad ni IVA. Esos porcentajes los pone el ERP.
tipo_venta es servicio, producto o arriendo. Si no está claro, usa servicio.
En arriendo, dias_arriendo es la cantidad de días. Si no aparece, usa 1.

JSON:
{
  "tipo_venta": "servicio" | "producto" | "arriendo",
  "titulo": "",
  "proyecto": "",
  "asunto": "",
  "cliente": "",
  "validez_dias": null,
  "items": [
    {
      "descripcion": "",
      "obs": "",
      "unidad": "",
      "cantidad": null,
      "dias_arriendo": null,
      "precio_unitario": null
    }
  ],
  "notas": "",
  "dudas": ""
}

titulo es el nombre corto para la barra del PDF.
proyecto es la obra o el lugar.
asunto resume el pedido en una línea.
cliente es el nombre del cliente si aparece. Si no aparece, déjalo vacío.
notas son las condiciones comerciales del pedido: validez, alcance, garantía y forma de pago. Si el pedido no trae condiciones, deja notas vacío.
dudas anota lo que no quedó claro. Si todo está claro, déjalo vacío.
"""

# Tests replace this. Production leaves it as None.
GEMINI_READER = None


def _plano(texto: str) -> str:
    plano = unicodedata.normalize("NFKD", texto or "")
    plano = "".join(c for c in plano if not unicodedata.combining(c))
    plano = re.sub(r"[^A-Z0-9 ]", " ", plano.upper())
    return " ".join(plano.split())


def _num(valor):
    if valor is None or valor == "":
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip().replace("$", "").replace(" ", "")
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        return float(texto)
    except ValueError:
        return None


def _json_desde_texto(texto: str) -> dict:
    raw = (texto or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).strip()
        raw = re.sub(r"```$", "", raw).strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("La IA no devolvió una cotización.")
    return data


def _mime_archivo(blob: bytes, nombre: str, mime: str) -> str:
    nombre = (nombre or "").lower()
    mime = (mime or "").lower()
    if blob.startswith(b"%PDF") or mime == "application/pdf" or nombre.endswith(".pdf"):
        return "application/pdf"
    if blob.startswith(b"\x89PNG") or mime == "image/png" or nombre.endswith(".png"):
        return "image/png"
    if mime == "image/webp" or nombre.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def _llamar_gemini(clave: str, pedido: str, mime: str = "", blob: bytes = b"") -> dict:
    if GEMINI_READER is not None:
        return GEMINI_READER(clave, pedido, mime, blob)
    partes = [{"text": PROMPT}]
    if pedido:
        partes.append({"text": "Pedido:\n" + pedido})
    if blob:
        partes.append(
            {
                "inline_data": {
                    "mime_type": mime or "image/jpeg",
                    "data": base64.b64encode(blob).decode("ascii"),
                }
            }
        )
    cuerpo = json.dumps({"contents": [{"parts": partes}]}).encode("utf-8")
    ultimo = "Gemini no respondió."
    for modelo in MODELOS:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{modelo}:generateContent?key={urllib.parse.quote(clave)}"
        )
        req = urllib.request.Request(
            url,
            data=cuerpo,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                ultimo = "El modelo de Gemini no está disponible."
                continue
            ultimo = f"Gemini rechazó el pedido ({exc.code})."
            continue
        except Exception:
            ultimo = "No se pudo conectar con Gemini."
            continue
        partes_resp = (
            (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts"))
            or []
        )
        texto = "".join(str(p.get("text") or "") for p in partes_resp)
        if not texto.strip():
            ultimo = "Gemini no devolvió la cotización."
            continue
        return _json_desde_texto(texto)
    raise RuntimeError(ultimo)


def _catalogo(db) -> list[dict]:
    try:
        from rmweb import ops

        ops.ensure_ops_schema(db)
    except Exception:
        pass
    rows = db.execute(
        """
        SELECT id, COALESCE(codigo, '') AS codigo, nombre, COALESCE(unidad, 'un') AS unidad,
               COALESCE(precio, 0) AS precio,
               COALESCE(tarifa_arriendo, precio, 0) AS tarifa,
               COALESCE(tipo_item, '') AS tipo_item
        FROM productos
        WHERE activo=1
        ORDER BY nombre
        """
    ).fetchall()
    return [dict(r) for r in rows]


def _buscar_producto(catalogo: list[dict], descripcion: str, tipo_venta: str) -> dict | None:
    buscado = _plano(descripcion)
    if not buscado:
        return None
    candidatos = catalogo
    if tipo_venta == "arriendo":
        candidatos = [p for p in catalogo if (p.get("tipo_item") or "") == "arriendo"] or catalogo
    exactos = [p for p in candidatos if _plano(p.get("nombre") or "") == buscado]
    if len(exactos) == 1:
        return exactos[0]
    parciales = [
        p
        for p in candidatos
        if buscado in _plano(p.get("nombre") or "") or _plano(p.get("nombre") or "") in buscado
    ]
    if len(parciales) == 1:
        return parciales[0]
    return None


def _cliente_id(db, nombre: str, elegido: int | None) -> int | None:
    if elegido:
        row = db.execute("SELECT id FROM clientes WHERE id=?", (elegido,)).fetchone()
        if row:
            return int(row["id"])
    buscado = _plano(nombre)
    if not buscado:
        return None
    rows = db.execute(
        "SELECT id, razon_social FROM clientes WHERE COALESCE(activo, 1)=1"
    ).fetchall()
    exactos = [r for r in rows if _plano(r["razon_social"] or "") == buscado]
    if len(exactos) == 1:
        return int(exactos[0]["id"])
    return None


def normalizar_propuesta(data: dict, catalogo: list[dict], condiciones_def: str) -> dict:
    tipo = str(data.get("tipo_venta") or "servicio").strip().lower()
    if tipo not in TIPOS_VENTA:
        tipo = "servicio"
    items = []
    sin_precio = 0
    for raw in data.get("items") or []:
        if not isinstance(raw, dict):
            continue
        desc = str(raw.get("descripcion") or "").strip()
        if not desc:
            continue
        producto = _buscar_producto(catalogo, desc, tipo)
        cantidad = _num(raw.get("cantidad"))
        if cantidad is None or cantidad <= 0:
            cantidad = 1.0
        precio = _num(raw.get("precio_unitario"))
        obs = str(raw.get("obs") or "").strip()
        unidad = str(raw.get("unidad") or "").strip()
        if producto:
            desc = producto["nombre"] or desc
            if not unidad:
                unidad = producto.get("unidad") or "un"
            if precio is None:
                if tipo == "arriendo":
                    precio = float(producto.get("tarifa") or 0)
                else:
                    precio = float(producto.get("precio") or 0)
        if not unidad:
            unidad = "un"
        if precio is None or precio < 0:
            precio = 0.0
        if precio == 0:
            sin_precio += 1
            if "Revisar precio" not in obs:
                obs = (obs + " · " if obs else "") + "Revisar precio"
        dias = _num(raw.get("dias_arriendo"))
        if tipo == "arriendo" and (dias is None or dias <= 0):
            dias = 1.0
        items.append(
            {
                "producto_id": int(producto["id"]) if producto else None,
                "descripcion": desc,
                "obs": obs,
                "unidad": unidad,
                "cantidad": cantidad,
                "dias_arriendo": dias or 0,
                "precio_unitario": precio,
            }
        )
    notas = str(data.get("notas") or "").strip() or (condiciones_def or "")
    validez = _num(data.get("validez_dias"))
    dudas = str(data.get("dudas") or "").strip()
    avisos = []
    if dudas:
        avisos.append(dudas)
    if sin_precio:
        avisos.append(f"{sin_precio} ítem(s) quedaron sin precio.")
    if not items:
        avisos.append("La IA no armó ítems. Agréguelos antes de guardar.")
    return {
        "tipo_venta": tipo,
        "titulo": str(data.get("titulo") or "").strip(),
        "proyecto": str(data.get("proyecto") or "").strip(),
        "asunto": str(data.get("asunto") or "").strip(),
        "cliente_nombre": str(data.get("cliente") or "").strip(),
        "validez_dias": int(validez) if validez and validez > 0 else None,
        "items": items[:24],
        "notas": notas,
        "aviso": " ".join(avisos),
    }


def contexto_pagina(db) -> dict:
    clientes = db.execute(
        """
        SELECT id, razon_social, COALESCE(activo, 1) AS activo
        FROM clientes WHERE COALESCE(activo, 1)=1
        ORDER BY razon_social
        """
    ).fetchall()
    return {
        "clientes": clientes,
        "clave_guardada": bool(clave_gemini(db)),
        "hoy": core.hoy_chile().isoformat(),
    }


def armar_desde_pedido(db) -> dict:
    clave = clave_gemini(db)
    if not clave:
        return {
            "ok": False,
            "msg": "Falta la clave de Gemini. Un administrador la guarda en Administración → API.",
        }
    pedido = (request.form.get("pedido") or "").strip()
    if len(pedido) > MAX_TEXTO:
        return {"ok": False, "msg": "El pedido es demasiado largo. Déjelo más corto."}
    archivo = request.files.get("archivo")
    blob = b""
    mime = ""
    if archivo and archivo.filename:
        blob = archivo.read()
        if not blob:
            return {"ok": False, "msg": "El archivo llegó vacío."}
        if len(blob) > MAX_ARCHIVO:
            return {"ok": False, "msg": "El archivo pesa más de 8 MB."}
        mime = _mime_archivo(blob, archivo.filename or "", archivo.mimetype or "")
    if not pedido and not blob:
        return {"ok": False, "msg": "Escriba el pedido o adjunte una foto o un PDF."}
    try:
        cliente_elegido = int(request.form.get("cliente_id") or 0) or None
    except (TypeError, ValueError):
        cliente_elegido = None
    tipo_pedido = (request.form.get("tipo_venta") or "").strip().lower()
    catalogo = _catalogo(db)
    if catalogo:
        nombres = ", ".join(
            f"{p['nombre']} ({p['unidad']}, ${int(float(p['precio'] or 0))})"
            for p in catalogo[:80]
        )
        pedido_modelo = (pedido + "\n\nCatálogo de la empresa:\n" + nombres).strip()
    else:
        pedido_modelo = pedido
    try:
        crudo = _llamar_gemini(clave, pedido_modelo, mime, blob)
    except Exception as exc:
        return {"ok": False, "msg": str(exc) or "No se pudo armar la cotización."}
    if tipo_pedido in TIPOS_VENTA:
        crudo["tipo_venta"] = tipo_pedido
    condiciones = getattr(core, "CONDICIONES_COTIZACION_DEFECTO", "") or ""
    propuesta = normalizar_propuesta(crudo, catalogo, condiciones)
    propuesta["cliente_id"] = _cliente_id(db, propuesta.get("cliente_nombre") or "", cliente_elegido)
    if not propuesta["items"]:
        return {"ok": False, "msg": "La IA no encontró ítems para cotizar. Precise el pedido."}
    guardar_borrador(propuesta, db)
    return {"ok": True, "msg": ""}


def _usuario_borrador() -> str:
    return str(session.get("auth_user") or "").strip()


def _abrir_db(db):
    if db is not None:
        return db, False
    return core.conn(), True


def ensure_borrador_schema(db) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS cotizacion_ia_borrador (
            usuario TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            actualizado TEXT NOT NULL
        )
        """
    )


def _payload_valido(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    items = data.get("items")
    if items is not None and not isinstance(items, list):
        return None
    return data


def _leer_borrador_db(db, usuario: str) -> dict | None:
    if not usuario:
        return None
    ensure_borrador_schema(db)
    row = db.execute(
        "SELECT payload FROM cotizacion_ia_borrador WHERE usuario=?",
        (usuario,),
    ).fetchone()
    if not row:
        return None
    try:
        crudo = row["payload"]
    except (TypeError, KeyError, IndexError):
        crudo = row[0]
    try:
        data = json.loads(crudo)
    except (TypeError, ValueError):
        return None
    return _payload_valido(data)


def _escribir_borrador_db(db, usuario: str, propuesta: dict) -> None:
    if not usuario:
        return
    ensure_borrador_schema(db)
    db.execute(
        """
        INSERT INTO cotizacion_ia_borrador (usuario, payload, actualizado)
        VALUES (?, ?, ?)
        ON CONFLICT(usuario) DO UPDATE SET
            payload=excluded.payload,
            actualizado=excluded.actualizado
        """,
        (
            usuario,
            json.dumps(propuesta, ensure_ascii=False),
            core.ahora_chile().isoformat(timespec="seconds"),
        ),
    )
    db.commit()


def guardar_borrador(propuesta: dict, db=None) -> None:
    data = _payload_valido(propuesta)
    if data is None:
        return
    session[SESION_BORRADOR] = data
    session.modified = True
    usuario = _usuario_borrador()
    if not usuario or not session.get("auth_ok"):
        return
    conn, propia = _abrir_db(db)
    try:
        _escribir_borrador_db(conn, usuario, data)
    finally:
        if propia:
            conn.close()


def migrar_borrador_sesion(db=None) -> None:
    """Pasa a la base un borrador que todavía vive solo en la cookie."""
    data = _payload_valido(session.get(SESION_BORRADOR))
    usuario = _usuario_borrador()
    if data is None or not usuario or not session.get("auth_ok"):
        return
    conn, propia = _abrir_db(db)
    try:
        if _leer_borrador_db(conn, usuario) is None:
            _escribir_borrador_db(conn, usuario, data)
    finally:
        if propia:
            conn.close()


def tomar_borrador(db=None) -> dict | None:
    usuario = _usuario_borrador()
    conn, propia = _abrir_db(db)
    try:
        if usuario and session.get("auth_ok"):
            migrar_borrador_sesion(conn)
            guardado = _leer_borrador_db(conn, usuario)
            if guardado is not None:
                session[SESION_BORRADOR] = guardado
                session.modified = True
                return guardado
    finally:
        if propia:
            conn.close()
    return _payload_valido(session.get(SESION_BORRADOR))


def limpiar_borrador(db=None) -> None:
    session.pop(SESION_BORRADOR, None)
    session.modified = True
    usuario = _usuario_borrador()
    if not usuario:
        return
    conn, propia = _abrir_db(db)
    try:
        ensure_borrador_schema(conn)
        conn.execute("DELETE FROM cotizacion_ia_borrador WHERE usuario=?", (usuario,))
        conn.commit()
    finally:
        if propia:
            conn.close()


def borrador_desde_formulario() -> dict | None:
    """Arma el borrador con lo que está en el formulario, incluidos los cambios aún no guardados."""
    tipo = (request.form.get("tipo_venta") or "servicio").strip().lower()
    if tipo not in TIPOS_VENTA:
        tipo = "servicio"
    try:
        cliente_id = int(request.form.get("cliente_id") or 0) or None
    except (TypeError, ValueError):
        cliente_id = None
    validez = _num(request.form.get("validez"))
    descs = request.form.getlist("desc")
    obss = request.form.getlist("obs")
    unds = request.form.getlist("und")
    cants = request.form.getlist("cant")
    valores = request.form.getlist("valor")
    pids = request.form.getlist("producto_id")
    diass = request.form.getlist("dias")
    items = []
    for i, desc in enumerate(descs):
        texto = str(desc or "").strip()
        if not texto:
            continue
        try:
            pid = int(pids[i] or 0) if i < len(pids) else 0
        except (TypeError, ValueError):
            pid = 0
        cantidad = _num(cants[i] if i < len(cants) else None)
        precio = _num(valores[i] if i < len(valores) else None)
        dias = _num(diass[i] if i < len(diass) else None)
        items.append(
            {
                "producto_id": pid or None,
                "descripcion": texto,
                "obs": str(obss[i] if i < len(obss) else "").strip(),
                "unidad": str(unds[i] if i < len(unds) else "").strip() or "un",
                "cantidad": cantidad if cantidad and cantidad > 0 else 1.0,
                "dias_arriendo": dias or 0,
                "precio_unitario": precio if precio and precio > 0 else 0.0,
            }
        )
    if not items:
        return None
    previo = tomar_borrador() or {}
    return {
        "tipo_venta": tipo,
        "titulo": str(request.form.get("titulo") or "").strip(),
        "proyecto": str(request.form.get("proyecto") or "").strip(),
        "asunto": str(request.form.get("asunto") or "").strip(),
        "cliente_id": cliente_id,
        "cliente_nombre": str(previo.get("cliente_nombre") or "").strip(),
        "validez_dias": int(validez) if validez and validez > 0 else None,
        "items": items[:24],
        "notas": str(request.form.get("notas") or "").strip(),
        "aviso": str(previo.get("aviso") or "").strip(),
        "gg_pct": _num(request.form.get("gg_pct")),
        "utilidad_pct": _num(request.form.get("utilidad_pct")),
    }


def register_cotizacion_ia_routes(app, login_required):
    @app.route("/cotizaciones/ia", methods=["GET", "POST"])
    @login_required
    def cotizacion_ia():
        db = core.conn()
        if request.method == "POST":
            result = armar_desde_pedido(db)
            db.close()
            if not result.get("ok"):
                flash(result.get("msg") or "No se pudo armar la cotización.", "danger")
                return redirect(url_for("cotizacion_ia"))
            flash("Revise la cotización armada por la IA antes de guardarla.", "ok")
            return redirect(url_for("cotizaciones_form"))
        ctx = contexto_pagina(db)
        borrador = tomar_borrador(db)
        db.close()
        return render_template(
            "cotizaciones/ia.html",
            active="cotizacion_ia",
            borrador_ia=borrador,
            **ctx,
        )

    @app.post("/cotizaciones/ia/borrador")
    @login_required
    def cotizacion_ia_guardar_borrador():
        if tomar_borrador() is None:
            return {"ok": False, "msg": "No hay una cotización sin guardar."}, 409
        propuesta = borrador_desde_formulario()
        if propuesta is None:
            return {"ok": False, "msg": "El formulario no tiene ítems para conservar."}, 400
        guardar_borrador(propuesta)
        return {"ok": True}
