"""Compra Link del ERP Comercial.

La foto o el PDF se lee con Gemini. La compra queda pendiente hasta que un
administrador la autoriza en Compras. Autorizar usa las mismas reglas de la
compra directa: cuenta por pagar, imputación a cotización o entrada a bodega.
"""
from __future__ import annotations

import base64
import json
import re
import smtplib
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from flask import flash, redirect, render_template, request, session, url_for

from rmweb import core, ops, ops_cc
from rmweb.tenants import get_tenant, list_tenants

CLAVE_PARAM = "gemini_api_key_compras"
SESION_LECTURA = "comercial_compra_lectura"
SESION_PENDIENTE = "comercial_compra_link_pendiente"
IDLE_SECONDS = 600
MODELOS = ("gemini-3.5-flash-lite", "gemini-flash-latest")
MAX_ARCHIVO = 8 * 1024 * 1024
TIPOS_DOC = ("factura", "boleta", "guia", "otro")

PROMPT = """Lee este documento chileno (boleta, factura o guía), en foto o PDF, y responde solo con un JSON, sin texto alrededor.

No inventes datos. Si un campo no se lee, déjalo vacío o null.
Los montos van en pesos chilenos, sin puntos de miles y sin signo $.
Las fechas van como AAAA-MM-DD.
fecha_emision es la fecha del documento.
fecha_vencimiento es la fecha de vencimiento o de pago impresa en el documento. Si no aparece, déjala vacía. No copies la fecha de emisión.
El RUT va con puntos y guion, por ejemplo 76.123.456-7.
razon_social_comprador es el cliente o receptor del documento, no el proveedor.
rut_comprador es el RUT del cliente o receptor. Si no aparece, déjalo vacío.
En las líneas, precio_unitario y total van netos, sin IVA.

JSON:
{
  "tipo_documento": "factura" | "boleta" | "guia" | "otro",
  "numero": "",
  "fecha_emision": "",
  "fecha_vencimiento": "",
  "proveedor": "",
  "rut_proveedor": "",
  "razon_social_comprador": "",
  "rut_comprador": "",
  "neto": null,
  "iva": null,
  "total": null,
  "concepto": "",
  "lineas": [
    {
      "descripcion": "",
      "cantidad": null,
      "unidad": "",
      "precio_unitario": null,
      "total": null
    }
  ],
  "dudas": ""
}

En "concepto" resume en una línea qué se compró.
En "dudas" anota lo que no se leyó bien. Si todo se leyó claro, déjalo vacío.
"""

# Tests replace these. Production leaves them as None.
GEMINI_READER = None
MAIL_SENDER = None


def _norm(texto: str) -> str:
    plano = unicodedata.normalize("NFKD", texto or "")
    plano = "".join(c for c in plano if not unicodedata.combining(c))
    plano = re.sub(r"[^A-Z0-9 ]", " ", plano.upper())
    plano = " ".join(plano.split())
    for sufijo in (" SPA", " S A", " SA", " LTDA", " LIMITADA", " EIRL", " E I R L"):
        if plano.endswith(sufijo):
            plano = plano[: -len(sufijo)].strip()
    return plano


def _rut_clave(rut: str) -> str:
    return re.sub(r"[^0-9K]", "", (rut or "").upper())


def _num(valor):
    if valor is None or valor == "":
        return None
    try:
        return float(str(valor).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _fecha_iso(valor) -> str:
    texto = str(valor or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto):
        return texto
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", texto)
    if m:
        d, mes, y = m.groups()
        return f"{y}-{int(mes):02d}-{int(d):02d}"
    return ""


def _es_admin() -> bool:
    return (session.get("auth_tipo") or "") == "Administrador"


def _puede_enviar() -> bool:
    return (session.get("auth_tipo") or "") in {"Administrador", "Operador"}


def _usuario() -> str:
    return (session.get("auth_user") or "").strip() or "usuario"


def migrar_tabla(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS compras_link (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo TEXT UNIQUE NOT NULL,
            creado_en TEXT NOT NULL,
            usuario TEXT NOT NULL,
            estado TEXT NOT NULL DEFAULT 'pendiente',
            nro_doc TEXT,
            proveedor TEXT,
            proveedor_id INTEGER,
            monto REAL,
            concepto TEXT,
            destino TEXT,
            resumen TEXT,
            payload TEXT NOT NULL,
            autorizado_por TEXT,
            autorizado_en TEXT,
            rechazado_por TEXT,
            rechazado_en TEXT,
            rechazo_motivo TEXT,
            factura_id INTEGER
        )"""
    )
    db.commit()


def clave_gemini(db) -> str:
    row = db.execute(
        "SELECT valor FROM parametros WHERE clave=?", (CLAVE_PARAM,)
    ).fetchone()
    if not row:
        return ""
    return str(row["valor"] or "").strip()


def guardar_clave_gemini(db, clave: str) -> dict:
    clave = (clave or "").strip()
    if len(clave) < 20:
        return {"ok": False, "msg": "La clave de Gemini se ve incompleta."}
    db.execute(
        "INSERT INTO parametros (clave, valor) VALUES (?, ?) "
        "ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
        (CLAVE_PARAM, clave),
    )
    db.commit()
    return {"ok": True, "msg": "Clave de Gemini guardada."}


def contar_pendientes(db) -> int:
    try:
        migrar_tabla(db)
        row = db.execute(
            "SELECT COUNT(*) AS n FROM compras_link WHERE estado='pendiente'"
        ).fetchone()
        return int(row["n"] if row else 0)
    except Exception:
        return 0


def origenes_por_factura(db) -> dict[int, dict]:
    try:
        migrar_tabla(db)
        rows = db.execute(
            """SELECT factura_id, usuario, codigo
               FROM compras_link
               WHERE estado='autorizado' AND factura_id IS NOT NULL"""
        ).fetchall()
    except Exception:
        return {}
    out = {}
    for row in rows:
        out[int(row["factura_id"])] = {
            "usuario": row["usuario"] or "",
            "codigo": row["codigo"] or "",
        }
    return out


def listar_registros(db, limite: int = 40) -> list[dict]:
    migrar_tabla(db)
    rows = db.execute(
        """SELECT codigo, creado_en, usuario, estado, nro_doc, proveedor, monto,
                  concepto, destino, resumen, autorizado_por, rechazado_por,
                  rechazo_motivo, factura_id
           FROM compras_link
           ORDER BY CASE estado WHEN 'pendiente' THEN 0 ELSE 1 END, id DESC
           LIMIT ?""",
        (limite,),
    ).fetchall()
    salida = []
    for row in rows:
        salida.append(
            {
                "codigo": row["codigo"],
                "creado_en": row["creado_en"],
                "usuario": row["usuario"],
                "estado": row["estado"],
                "nro_doc": row["nro_doc"] or "",
                "proveedor": row["proveedor"] or "",
                "monto": row["monto"] or 0,
                "concepto": row["concepto"] or "",
                "destino": row["destino"] or "",
                "resumen": row["resumen"] or "",
                "autorizado_por": row["autorizado_por"] or "",
                "rechazado_por": row["rechazado_por"] or "",
                "rechazo_motivo": row["rechazo_motivo"] or "",
                "factura_id": row["factura_id"],
            }
        )
    return salida


def contexto_compras(db) -> dict:
    return {
        "compra_link_url": _url_publica(),
        "compra_link_registros": listar_registros(db),
        "compra_link_pendientes": contar_pendientes(db),
        "compra_link_puede_autorizar": _es_admin(),
        "compra_link_origenes": origenes_por_factura(db),
    }


def contexto_admin_api(db) -> dict:
    clave = clave_gemini(db) if _es_admin() else ""
    return {
        "api_gemini_guardada": bool(clave),
        "api_gemini_final": clave[-4:] if len(clave) >= 4 else "",
    }


def _url_publica() -> str:
    prefix = (request.script_root or "/comercial").rstrip("/")
    return f"https://erpmaster.cl{prefix}/compra-link"


def _siguiente_codigo(db) -> str:
    row = db.execute(
        "SELECT codigo FROM compras_link WHERE codigo LIKE 'COM-%' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    n = 0
    if row and row["codigo"]:
        try:
            n = int(str(row["codigo"]).split("-", 1)[1])
        except (IndexError, ValueError):
            n = 0
    return f"COM-{n + 1:04d}"


def _json_desde_texto(texto: str) -> dict:
    raw = (texto or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).strip()
        raw = re.sub(r"```$", "", raw).strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("La lectura no devolvió un documento.")
    return data


def _llamar_gemini(clave: str, mime: str, blob: bytes) -> dict:
    if GEMINI_READER is not None:
        return GEMINI_READER(clave, mime, blob)
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": PROMPT},
                    {
                        "inline_data": {
                            "mime_type": mime,
                            "data": base64.b64encode(blob).decode("ascii"),
                        }
                    },
                ]
            }
        ]
    }
    cuerpo = json.dumps(payload).encode("utf-8")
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
            with urllib.request.urlopen(req, timeout=35) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                ultimo = "El modelo de Gemini no está disponible."
                continue
            ultimo = f"Gemini rechazó la lectura ({exc.code})."
            continue
        except Exception:
            ultimo = "No se pudo conectar con Gemini."
            continue
        partes = (
            (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts"))
            or []
        )
        texto = "".join(str(p.get("text") or "") for p in partes)
        if not texto.strip():
            ultimo = "Gemini no devolvió datos del documento."
            continue
        return _json_desde_texto(texto)
    raise RuntimeError(ultimo)


def _completar_montos(neto, iva, total, lineas: list[dict]):
    if neto is None and lineas:
        suma = 0.0
        completo = True
        for ln in lineas:
            if ln.get("total") is not None:
                suma += float(ln["total"])
            elif ln.get("precio_unitario") is not None and ln.get("cantidad"):
                suma += float(ln["precio_unitario"]) * float(ln["cantidad"])
            else:
                completo = False
                break
        if completo and suma > 0:
            neto = round(suma, 2)
    if neto is not None and iva is not None and total is None:
        total = round(float(neto) + float(iva), 2)
    elif neto is not None and total is not None and iva is None:
        iva = round(float(total) - float(neto), 2)
    elif iva is not None and total is not None and neto is None:
        neto = round(float(total) - float(iva), 2)
    return neto, iva, total


def normalizar_lectura(data: dict) -> dict:
    tipo = str(data.get("tipo_documento") or "factura").strip().lower()
    if tipo not in TIPOS_DOC:
        tipo = "factura"
    lineas = []
    for ln in data.get("lineas") or []:
        if not isinstance(ln, dict):
            continue
        desc = str(ln.get("descripcion") or "").strip()
        if not desc:
            continue
        lineas.append(
            {
                "descripcion": desc,
                "cantidad": _num(ln.get("cantidad")) or 1,
                "unidad": str(ln.get("unidad") or "").strip() or "un",
                "precio_unitario": _num(ln.get("precio_unitario")),
                "total": _num(ln.get("total")),
            }
        )
    neto, iva, total = _completar_montos(
        _num(data.get("neto")),
        _num(data.get("iva")),
        _num(data.get("total")),
        lineas,
    )
    return {
        "tipo_documento": tipo,
        "numero": str(data.get("numero") or "").strip(),
        "fecha_emision": _fecha_iso(data.get("fecha_emision")),
        "fecha_vencimiento": _fecha_iso(data.get("fecha_vencimiento")),
        "proveedor": str(data.get("proveedor") or "").strip(),
        "rut_proveedor": str(data.get("rut_proveedor") or "").strip(),
        "razon_social_comprador": str(data.get("razon_social_comprador") or "").strip(),
        "rut_comprador": str(data.get("rut_comprador") or "").strip(),
        "neto": neto,
        "iva": iva,
        "total": total,
        "concepto": str(data.get("concepto") or "").strip(),
        "lineas": lineas,
        "dudas": str(data.get("dudas") or "").strip(),
    }


def _mime_archivo(blob: bytes, nombre: str, mime: str) -> str:
    nombre = (nombre or "").lower()
    mime = (mime or "").lower()
    if blob.startswith(b"%PDF") or mime == "application/pdf" or nombre.endswith(".pdf"):
        return "application/pdf"
    if blob.startswith(b"\x89PNG") or mime == "image/png" or nombre.endswith(".png"):
        return "image/png"
    if mime in {"image/jpeg", "image/jpg", "image/webp"}:
        return "image/jpeg" if mime != "image/webp" else "image/webp"
    return "image/jpeg"


def leer_archivo(db) -> dict:
    clave = clave_gemini(db)
    if not clave:
        return {"ok": False, "msg": "Falta la clave de Gemini. Un administrador la guarda en Administración → API."}
    archivo = request.files.get("foto")
    if not archivo:
        return {"ok": False, "msg": "Elija una foto o un PDF."}
    blob = archivo.read()
    if not blob:
        return {"ok": False, "msg": "El archivo llegó vacío."}
    if len(blob) > MAX_ARCHIVO:
        return {"ok": False, "msg": "El archivo pesa más de 8 MB."}
    mime = _mime_archivo(blob, archivo.filename or "", archivo.mimetype or "")
    try:
        crudo = _llamar_gemini(clave, mime, blob)
        lectura = normalizar_lectura(crudo)
    except Exception as exc:
        return {"ok": False, "msg": str(exc) or "No se pudo leer el documento."}
    session[SESION_LECTURA] = lectura
    session.modified = True
    return {"ok": True, "msg": ""}


def _proveedores(db) -> list[dict]:
    rows = db.execute(
        "SELECT id, razon_social, COALESCE(rut, '') AS rut FROM proveedores WHERE activo=1 ORDER BY razon_social"
    ).fetchall()
    return [
        {"id": int(r["id"]), "nombre": r["razon_social"], "rut": r["rut"]}
        for r in rows
    ]


def sugerir_proveedor(leido: str, proveedores: list[dict], rut: str = "") -> dict | None:
    clave_rut = _rut_clave(rut)
    if len(clave_rut) >= 7:
        por_rut = [p for p in proveedores if _rut_clave(p.get("rut") or "") == clave_rut]
        if len(por_rut) == 1:
            return por_rut[0]
    objetivo = _norm(leido)
    if not objetivo:
        return None
    exactos = [p for p in proveedores if _norm(p.get("nombre") or "") == objetivo]
    if len(exactos) == 1:
        return exactos[0]
    parciales = [
        p
        for p in proveedores
        if objetivo in _norm(p.get("nombre") or "") or _norm(p.get("nombre") or "") in objetivo
    ]
    if len(parciales) == 1:
        return parciales[0]
    return None


def _empresa(db) -> dict:
    row = db.execute("SELECT rut, razon_social FROM empresa WHERE id=1").fetchone()
    if not row:
        ten = get_tenant(session.get("tenant_slug")) or {}
        emp = ten.get("empresa_default") or {}
        return {"rut": emp.get("rut") or "", "razon": emp.get("razon_social") or ten.get("nombre") or ""}
    return {"rut": row["rut"] or "", "razon": row["razon_social"] or ""}


def revisar_cliente(db, lectura: dict | None) -> dict:
    empresa = _empresa(db)
    nombre_emp = empresa.get("razon") or "esta empresa"
    nombre = str((lectura or {}).get("razon_social_comprador") or "").strip()
    rut = str((lectura or {}).get("rut_comprador") or "").strip()
    if not nombre and not rut:
        return {
            "ok": False,
            "empresa": nombre_emp,
            "leido": "",
            "rut": "",
            "alerta": (
                f"No se leyó el cliente del documento. "
                f"Revise si corresponde a {nombre_emp}. ¿Quiere seguir con la compra?"
            ),
        }
    rut_emp = _rut_clave(empresa.get("rut") or "")
    rut_doc = _rut_clave(rut)
    if len(rut_emp) >= 7 and len(rut_doc) >= 7:
        if rut_emp == rut_doc:
            return {"ok": True, "empresa": nombre_emp, "leido": nombre, "rut": rut, "alerta": ""}
        leido = nombre or "sin nombre"
        return {
            "ok": False,
            "empresa": nombre_emp,
            "leido": nombre,
            "rut": rut,
            "alerta": (
                f"El cliente del documento ({leido} · {rut}) no corresponde a {nombre_emp}. "
                f"¿Quiere seguir con la compra?"
            ),
        }
    texto = _norm(nombre)
    emp_norm = _norm(nombre_emp)
    if texto and emp_norm and (emp_norm in texto or texto in emp_norm):
        return {"ok": True, "empresa": nombre_emp, "leido": nombre, "rut": rut, "alerta": ""}
    leido = nombre or "sin nombre"
    if rut:
        leido = f"{leido} · {rut}"
    return {
        "ok": False,
        "empresa": nombre_emp,
        "leido": nombre,
        "rut": rut,
        "alerta": (
            f"El cliente del documento ({leido}) no corresponde a los datos de {nombre_emp}. "
            f"¿Quiere seguir con la compra?"
        ),
    }


def crear_proveedor(db) -> dict:
    nombre = (request.form.get("nombre_proveedor") or "").strip()
    rut = (request.form.get("rut_proveedor") or "").strip()
    if not nombre or not rut:
        return {"ok": False, "msg": "Indique el nombre y el RUT del proveedor."}
    existente = sugerir_proveedor(nombre, _proveedores(db), rut)
    if existente:
        lectura = session.get(SESION_LECTURA) or {}
        lectura["proveedor"] = existente["nombre"]
        lectura["rut_proveedor"] = existente.get("rut") or rut
        session[SESION_LECTURA] = lectura
        return {"ok": True, "msg": f"El proveedor ya estaba: {existente['nombre']}."}
    db.execute(
        """INSERT INTO proveedores (rut, razon_social, activo, creado_en)
           VALUES (?, ?, 1, ?)""",
        (rut, nombre, core.hoy_chile().isoformat()),
    )
    db.commit()
    lectura = session.get(SESION_LECTURA) or {}
    lectura["proveedor"] = nombre
    lectura["rut_proveedor"] = rut
    session[SESION_LECTURA] = lectura
    session.modified = True
    return {"ok": True, "msg": f"Proveedor creado: {nombre}."}


def _match_producto(db, nombre: str) -> int | None:
    objetivo = _norm(nombre)
    if not objetivo:
        return None
    rows = db.execute(
        "SELECT id, nombre FROM productos WHERE activo=1"
    ).fetchall()
    exactos = [int(r["id"]) for r in rows if _norm(r["nombre"] or "") == objetivo]
    if len(exactos) == 1:
        return exactos[0]
    return None


def _lineas_formulario() -> list[dict]:
    try:
        n = int(request.form.get("n_lineas") or 0)
    except ValueError:
        n = 0
    lineas = []
    for i in range(n):
        desc = (request.form.get(f"linea_desc_{i}") or "").strip()
        if not desc:
            continue
        try:
            cant = float(request.form.get(f"linea_cant_{i}") or 1)
        except ValueError:
            cant = 1.0
        try:
            costo = float(request.form.get(f"linea_costo_{i}") or 0)
        except ValueError:
            costo = 0.0
        unidad = (request.form.get(f"linea_unidad_{i}") or "un").strip() or "un"
        lineas.append(
            {
                "descripcion": desc,
                "cantidad": cant,
                "unidad": unidad,
                "costo_unitario": costo,
            }
        )
    return lineas


def _payload_desde_form() -> dict:
    destino = (request.form.get("destino_compra") or "cotizacion").strip().lower()
    if destino not in {"cotizacion", "bodega"}:
        destino = "cotizacion"
    modo = (request.form.get("modo_compra") or "detalle").strip().lower()
    if modo not in {"detalle", "monto"}:
        modo = "detalle"
    try:
        proveedor_id = int(request.form.get("proveedor_id") or 0)
    except ValueError:
        proveedor_id = 0
    try:
        rubro_id = int(request.form.get("rubro_id") or 0)
    except ValueError:
        rubro_id = 0
    try:
        cotizacion_id = int(request.form.get("cotizacion_imputar") or 0)
    except ValueError:
        cotizacion_id = 0
    try:
        monto_unico = float(request.form.get("monto_unico") or 0)
    except ValueError:
        monto_unico = 0.0
    tipo = (request.form.get("tipo_documento") or "factura").strip().lower()
    if tipo not in TIPOS_DOC:
        tipo = "factura"
    return {
        "proveedor_id": proveedor_id,
        "documento": (request.form.get("documento") or "").strip(),
        "tipo_documento": tipo,
        "concepto": (request.form.get("concepto") or "").strip(),
        "fecha_emision": (request.form.get("fecha_emision") or "").strip(),
        "fecha_vencimiento": (request.form.get("fecha_vencimiento") or "").strip(),
        "destino_compra": destino,
        "rubro_id": rubro_id,
        "cotizacion_imputar": cotizacion_id,
        "imputar_bruto": bool(request.form.get("imputar_bruto")),
        "modo_compra": modo,
        "monto_unico": monto_unico,
        "notas": (request.form.get("notas") or "").strip(),
        "lineas": _lineas_formulario(),
        "confirmar_cliente": bool(request.form.get("confirmar_cliente")),
        "neto_leido": _num(request.form.get("neto")),
        "iva_leido": _num(request.form.get("iva")),
        "total_leido": _num(request.form.get("total")),
    }


def _duplicado(db, documento: str, proveedor_id: int, codigo_ignorar: str = "") -> str:
    if not documento or not proveedor_id:
        return ""
    ya = db.execute(
        "SELECT id FROM facturas_compra WHERE documento=? AND proveedor_id=? LIMIT 1",
        (documento, proveedor_id),
    ).fetchone()
    if ya:
        return "Ese documento de ese proveedor ya está en Compras."
    migrar_tabla(db)
    pend = db.execute(
        """SELECT codigo FROM compras_link
           WHERE estado IN ('pendiente', 'autorizando')
             AND nro_doc=? AND proveedor_id=? AND codigo<>?
           LIMIT 1""",
        (documento, proveedor_id, codigo_ignorar or ""),
    ).fetchone()
    if pend:
        return f"Ese documento ya está pendiente en {pend['codigo']}."
    return ""


def validar_payload(db, payload: dict, *, exigir_cliente: bool) -> str:
    if not payload.get("proveedor_id"):
        return "Elija el proveedor."
    if not payload.get("documento"):
        return "Indique el número del documento."
    if not payload.get("rubro_id"):
        return "Elija el rubro de gasto."
    rubro = db.execute(
        "SELECT id FROM rubros_gasto WHERE id=? AND activo=1",
        (payload["rubro_id"],),
    ).fetchone()
    if not rubro:
        return "El rubro de gasto no está activo."
    prov = db.execute(
        "SELECT id FROM proveedores WHERE id=? AND activo=1",
        (payload["proveedor_id"],),
    ).fetchone()
    if not prov:
        return "El proveedor no está activo."
    destino = payload.get("destino_compra")
    modo = payload.get("modo_compra")
    if destino == "bodega" and modo == "monto":
        return "El ingreso a bodega necesita el detalle de cada material."
    if destino == "cotizacion":
        cot_id = int(payload.get("cotizacion_imputar") or 0)
        if not cot_id:
            return "Elija la cotización abierta."
        cot = db.execute(
            """SELECT c.estado, cu.id AS cxc_id, cu.saldo, cu.estado AS cxc_estado
               FROM cotizaciones c
               LEFT JOIN cuentas cu ON cu.id = c.cxc_id
               WHERE c.id=?""",
            (cot_id,),
        ).fetchone()
        if not cot or (cot["estado"] or "") != "aprobada":
            return "Elige una cotización aprobada."
        if core.cotizacion_pagada(
            cot["cxc_id"] is not None, cot["saldo"], cot["cxc_estado"]
        ):
            return "Esa cotización está cerrada: el cliente ya la pagó."
    if modo == "monto":
        if float(payload.get("monto_unico") or 0) <= 0:
            return "Indique el monto de la compra."
    else:
        lineas = payload.get("lineas") or []
        if not lineas:
            return "Agregue al menos un material."
        for ln in lineas:
            if float(ln.get("cantidad") or 0) <= 0 or float(ln.get("costo_unitario") or 0) < 0:
                return "Revise cantidad y costo de cada material."
            if float(ln.get("costo_unitario") or 0) <= 0:
                return "Cada material necesita un costo neto."
    if exigir_cliente:
        lectura = session.get(SESION_LECTURA)
        cliente = revisar_cliente(db, lectura)
        if not cliente.get("ok") and not payload.get("confirmar_cliente"):
            return "Confirme que el documento corresponde a esta empresa."
    dup = _duplicado(db, payload.get("documento") or "", int(payload.get("proveedor_id") or 0))
    if dup:
        return dup
    return ""


def _monto_payload(db, payload: dict) -> float:
    if payload.get("modo_compra") == "monto":
        return float(payload.get("monto_unico") or 0)
    neto = 0.0
    for ln in payload.get("lineas") or []:
        neto += float(ln.get("cantidad") or 0) * float(ln.get("costo_unitario") or 0)
    iva_pct = _iva_pct(db)
    return round(neto * (1 + iva_pct / 100.0), 2)


def _iva_pct(db) -> float:
    try:
        row = db.execute("SELECT valor FROM parametros WHERE clave='iva'").fetchone()
        return float((row["valor"] if row else "19") or 19)
    except Exception:
        return 19.0


def _resumen(payload: dict) -> str:
    destino = "Bodega" if payload.get("destino_compra") == "bodega" else "Cotización"
    if payload.get("modo_compra") == "monto":
        return f"{destino} · monto único"
    n = len(payload.get("lineas") or [])
    return f"{destino} · {n} material{'es' if n != 1 else ''}"


def registrar_pendiente(db) -> dict:
    if not _puede_enviar():
        return {"ok": False, "msg": "Su usuario no puede enviar compras."}
    payload = _payload_desde_form()
    error = validar_payload(db, payload, exigir_cliente=True)
    if error:
        return {"ok": False, "msg": error}
    prov = db.execute(
        "SELECT razon_social FROM proveedores WHERE id=?",
        (payload["proveedor_id"],),
    ).fetchone()
    proveedor = prov["razon_social"] if prov else ""
    monto = _monto_payload(db, payload)
    fh = core.hoy_chile().strftime("%Y-%m-%d %H:%M:%S")
    migrar_tabla(db)
    db.execute("BEGIN IMMEDIATE")
    codigo = _siguiente_codigo(db)
    db.execute(
        """INSERT INTO compras_link
           (codigo, creado_en, usuario, estado, nro_doc, proveedor, proveedor_id,
            monto, concepto, destino, resumen, payload)
           VALUES (?,?,?,'pendiente',?,?,?,?,?,?,?,?)""",
        (
            codigo,
            fh,
            _usuario(),
            payload["documento"],
            proveedor,
            payload["proveedor_id"],
            monto,
            payload.get("concepto") or "",
            payload.get("destino_compra") or "",
            _resumen(payload),
            json.dumps(payload, ensure_ascii=False),
        ),
    )
    db.commit()
    registro = {
        "codigo": codigo,
        "usuario": _usuario(),
        "nro_doc": payload["documento"],
        "proveedor": proveedor,
        "monto": monto,
        "resumen": _resumen(payload),
        "concepto": payload.get("concepto") or "",
        "destino": payload.get("destino_compra") or "",
    }
    mail_ok = enviar_alerta(registro, autorizado=False)
    session.pop(SESION_LECTURA, None)
    session.modified = True
    aviso = f"{codigo} quedó pendiente. Un administrador debe autorizarla en Compras."
    if mail_ok:
        aviso += " Se avisó al administrador."
    return {"ok": True, "msg": aviso, "codigo": codigo, "mail_ok": mail_ok}


def _smtp_tenant() -> dict | None:
    ten = get_tenant(session.get("tenant_slug")) or {}
    from rmweb.mail_alertas import _smtp_from_secrets

    return _smtp_from_secrets(ten.get("secrets") or "")


def enviar_alerta(registro: dict, *, autorizado: bool, autorizador: str = "") -> bool:
    if MAIL_SENDER is not None:
        return bool(MAIL_SENDER(registro, autorizado, autorizador))
    smtp = _smtp_tenant()
    if not smtp:
        return False
    try:
        import os
        import sys

        for root in ("/root", "/root/demo-web"):
            if root not in sys.path and os.path.isdir(root):
                sys.path.insert(0, root)
        from erp_correo_html import html_esc, plantilla_correo_html, smtp_from_header
    except Exception:
        return False
    ten = get_tenant(session.get("tenant_slug")) or {}
    nombre = ten.get("nombre_erp") or ten.get("nombre") or "ERP Comercial"
    codigo = registro.get("codigo") or ""
    monto_txt = core.clp(registro.get("monto") or 0)
    if autorizado:
        titulo = f"{codigo} — Compra Link autorizada"
        intro = (
            "Un administrador <b>autorizó</b> la compra de <b>Compra Link</b> "
            "y quedó registrada en Compras."
        )
        pie = "Compra Link autorizada en el ERP Comercial."
        asunto = f"{nombre} | {codigo} autorizado | Compra Link | {(registro.get('proveedor') or '')[:30]}"
    else:
        titulo = f"{codigo} — Compra Link"
        intro = (
            "Se registró una compra desde <b>Compra Link</b>. Un administrador debe "
            "<b>autorizarla</b> en Compras para imputarla."
        )
        pie = "Registro vía Compra Link. Pendiente de autorización. Todavía no imputa."
        asunto = f"{nombre} | {codigo} | Compra Link | {(registro.get('proveedor') or '')[:30]}"
    extra = ""
    if autorizado:
        extra = f"<p style=\"margin:6px 0;\"><b>Autorizada por:</b> {html_esc(autorizador)}</p>"
    interior = f"""
        <p style="color:#1F2933;line-height:1.55;margin:0 0 12px;">{intro}</p>
        <div style="background:#E8F5E9;border:1px solid #A5D6A7;border-radius:10px;padding:16px 18px;">
          <p style="margin:6px 0;"><b>Código:</b> {html_esc(codigo)}</p>
          <p style="margin:6px 0;"><b>Usuario:</b> {html_esc(registro.get('usuario', ''))}</p>
          {extra}
          <p style="margin:6px 0;"><b>Documento:</b> {html_esc(registro.get('nro_doc', ''))}</p>
          <p style="margin:6px 0;"><b>Proveedor:</b> {html_esc(registro.get('proveedor', ''))}</p>
          <p style="margin:6px 0;"><b>Monto:</b> {html_esc(monto_txt)}</p>
          <p style="margin:6px 0;"><b>Detalle:</b> {html_esc(registro.get('resumen', ''))}</p>
        </div>
    """
    cuerpo = plantilla_correo_html(
        "vencimiento",
        titulo,
        interior,
        nombre_erp=nombre,
        pie=pie,
    )
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = asunto
        msg["From"] = smtp_from_header(smtp["emisor"], smtp.get("nombre"))
        msg["To"] = smtp["receptor"]
        msg.attach(MIMEText(cuerpo, "html", "utf-8"))
        server = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
        server.starttls()
        server.login(smtp["emisor"], smtp["clave"])
        server.sendmail(smtp["emisor"], [smtp["receptor"]], msg.as_string())
        server.quit()
        return True
    except Exception:
        return False


def guardar_compra_directa(db, payload: dict, *, codigo: str, usuario: str) -> dict:
    """Guarda la compra con las mismas reglas de la compra directa."""
    error = validar_payload(db, payload, exigir_cliente=False)
    # El duplicado de la propia pendiente no debe bloquear la autorización.
    if error and error.startswith("Ese documento ya está pendiente"):
        error = _duplicado(
            db,
            payload.get("documento") or "",
            int(payload.get("proveedor_id") or 0),
            codigo_ignorar=codigo,
        )
        if error.startswith("Ese documento ya está pendiente"):
            error = ""
    if error:
        return {"ok": False, "msg": error}

    ops.ensure_ops_schema(db)
    ops_cc.ensure_cc_schema(db)
    proveedor_id = int(payload["proveedor_id"])
    documento = payload["documento"]
    tipo_documento = payload.get("tipo_documento") or "factura"
    concepto = payload.get("concepto") or ""
    fe = payload.get("fecha_emision") or core.hoy_chile().isoformat()
    fv = payload.get("fecha_vencimiento") or ""
    if not fv:
        try:
            dias_row = db.execute(
                "SELECT valor FROM parametros WHERE clave='dias_credito'"
            ).fetchone()
            dias = int((dias_row["valor"] if dias_row else 30) or 30)
        except Exception:
            dias = 30
        try:
            fv = (date.fromisoformat(fe) + timedelta(days=max(0, dias))).isoformat()
        except ValueError:
            fv = fe
    afecta_stock = 1 if payload.get("destino_compra") == "bodega" else 0
    rubro_id = int(payload["rubro_id"])
    cc_base = ops_cc.normalizar_cc_base("bruto" if payload.get("imputar_bruto") else "neto")
    cot_imp = int(payload.get("cotizacion_imputar") or 0)
    cc_selected: list[int] = []
    if cot_imp and not afecta_stock:
        cc_id = core.asegurar_cc_cotizacion(db, cot_imp)
        if not cc_id:
            return {"ok": False, "msg": "No se pudo abrir el centro de esa cotización."}
        cc_selected = [cc_id]
    notas = (payload.get("notas") or "").strip()
    marca = f"Compra Link {codigo} · {usuario}"
    notas = f"{notas} · {marca}" if notas else marca
    modo_monto = payload.get("modo_compra") == "monto"
    iva_pct = _iva_pct(db)
    lineas = []
    if modo_monto:
        montos = core.montos_compra_unica(
            tipo_documento,
            payload.get("monto_unico") or 0,
            iva_pct,
            imputar_bruto=bool(payload.get("imputar_bruto")),
        )
        neto = montos["neto"]
        iva = montos["iva"]
        total = montos["total"]
        cc_base = montos["cc_base"]
        desc_monto = concepto or "Materiales"
        lineas = [(None, desc_monto, "gl", 1.0, neto, neto, 1)]
    else:
        neto = 0.0
        for ln in payload.get("lineas") or []:
            cant = float(ln.get("cantidad") or 1)
            costo = float(ln.get("costo_unitario") or 0)
            desc = ln.get("descripcion") or ""
            un = ln.get("unidad") or "un"
            pid = _match_producto(db, desc)
            es_serv = 0 if afecta_stock else 0
            total_l = cant * costo
            neto += total_l
            lineas.append((pid, desc, un, cant, costo, total_l, es_serv))
        iva = neto * iva_pct / 100.0
        total = neto + iva
    if cot_imp and not afecta_stock:
        cot_iva = db.execute(
            "SELECT iva_pct, iva FROM cotizaciones WHERE id=?",
            (cot_imp,),
        ).fetchone()
        if cot_iva and core.cotizacion_sin_iva(cot_iva["iva_pct"], cot_iva["iva"]):
            cc_base = "bruto"
    monto_cc = ops_cc.monto_base_imputacion(neto, total, cc_base)
    try:
        cur = db.execute(
            """
            INSERT INTO facturas_compra
            (documento, tipo_documento, proveedor_id, concepto, fecha_emision, fecha_vencimiento,
             neto, iva, total, pagado, saldo, estado, afecta_stock, notas, orden_compra_id, rubro_id, cc_base)
            VALUES (?,?,?,?,?,?,?,?,?,0,?,'pendiente',?,?,?,?,?)
            """,
            (
                documento,
                tipo_documento,
                proveedor_id,
                concepto,
                fe,
                fv,
                neto,
                iva,
                total,
                total,
                afecta_stock,
                notas,
                None,
                rubro_id,
                cc_base,
            ),
        )
        fid = int(cur.lastrowid)
        for pid, desc, un, cant, costo, total_l, es_serv in lineas:
            db.execute(
                """
                INSERT INTO factura_compra_items
                (factura_id, producto_id, descripcion, unidad, cantidad, costo_unitario, total, es_servicio)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (fid, pid, desc, un, cant, costo, total_l, es_serv),
            )
        if not afecta_stock:
            ok_cc, msg_cc = ops_cc.guardar_imputacion_cc(db, fid, cc_selected, monto_cc)
            if not ok_cc:
                db.rollback()
                return {"ok": False, "msg": msg_cc}
        ops.recalc_factura_compra(db, fid)
        if afecta_stock:
            ok, msg = ops.aplicar_entrada_compra(db, fid)
            if not ok:
                db.rollback()
                return {"ok": False, "msg": msg}
        db.commit()
    except Exception as exc:
        db.rollback()
        return {"ok": False, "msg": f"No se pudo guardar: {exc}"}
    return {"ok": True, "msg": "Compra directa registrada", "factura_id": fid}


def autorizar_registro(db, codigo: str, usuario: str) -> dict:
    if not _es_admin():
        return {"ok": False, "msg": "Solo un administrador puede autorizar."}
    migrar_tabla(db)
    row = db.execute(
        "SELECT estado, payload, usuario, nro_doc, proveedor, monto, resumen, concepto, destino FROM compras_link WHERE codigo=?",
        (codigo,),
    ).fetchone()
    if not row:
        return {"ok": False, "msg": "No se encontró esa compra."}
    if row["estado"] == "autorizado":
        return {"ok": False, "msg": f"{codigo} ya está autorizado."}
    if row["estado"] == "rechazado":
        return {"ok": False, "msg": f"{codigo} fue rechazado."}
    try:
        payload = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        return {"ok": False, "msg": "El registro pendiente está incompleto."}
    db.execute(
        "UPDATE compras_link SET estado='autorizando' WHERE codigo=? AND estado='pendiente'",
        (codigo,),
    )
    db.commit()
    result = guardar_compra_directa(db, payload, codigo=codigo, usuario=row["usuario"] or usuario)
    if not result.get("ok"):
        db.execute(
            "UPDATE compras_link SET estado='pendiente' WHERE codigo=? AND estado='autorizando'",
            (codigo,),
        )
        db.commit()
        return result
    ahora = core.hoy_chile().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        """UPDATE compras_link
           SET estado='autorizado', autorizado_por=?, autorizado_en=?, factura_id=?
           WHERE codigo=?""",
        (usuario, ahora, result.get("factura_id"), codigo),
    )
    db.commit()
    registro = {
        "codigo": codigo,
        "usuario": row["usuario"] or "",
        "nro_doc": row["nro_doc"] or "",
        "proveedor": row["proveedor"] or "",
        "monto": row["monto"] or 0,
        "resumen": row["resumen"] or "",
    }
    mail_ok = enviar_alerta(registro, autorizado=True, autorizador=usuario)
    aviso = f"{codigo} autorizado. La compra quedó registrada."
    if mail_ok:
        aviso += " Se envió el correo de autorización."
    return {"ok": True, "msg": aviso, "factura_id": result.get("factura_id"), "mail_ok": mail_ok}


def rechazar_registro(db, codigo: str, usuario: str, motivo: str = "") -> dict:
    if not _es_admin():
        return {"ok": False, "msg": "Solo un administrador puede rechazar."}
    migrar_tabla(db)
    row = db.execute(
        "SELECT estado FROM compras_link WHERE codigo=?", (codigo,)
    ).fetchone()
    if not row:
        return {"ok": False, "msg": "No se encontró esa compra."}
    if row["estado"] == "autorizado":
        return {"ok": False, "msg": f"{codigo} ya está autorizado."}
    if row["estado"] != "pendiente":
        return {"ok": False, "msg": f"{codigo} ya no está pendiente."}
    ahora = core.hoy_chile().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        """UPDATE compras_link
           SET estado='rechazado', rechazado_por=?, rechazado_en=?, rechazo_motivo=?
           WHERE codigo=? AND estado='pendiente'""",
        (usuario, ahora, (motivo or "").strip(), codigo),
    )
    db.commit()
    return {"ok": True, "msg": f"{codigo} rechazado. No se imputó."}


def _empresas_del_usuario(email: str) -> list[dict]:
    email = (email or "").strip()
    if not email:
        return []
    opciones = []
    actual = (session.get("tenant_slug") or "").strip().lower()
    for ten in list_tenants():
        slug = ten["slug"]
        if slug == actual:
            continue
        try:
            user = core.get_user_by_email(email, ten["db"])
        except Exception:
            continue
        if not user:
            continue
        if int(user.get("activo") or 0) != 1:
            continue
        opciones.append({"slug": slug, "nombre": ten.get("nombre") or slug, "user": user})
    return opciones


def _activar(slug: str, user: dict) -> None:
    from rmweb.app import _activate_tenant_session

    _activate_tenant_session(slug, user)
    session["compra_link"] = True
    session["last_activity"] = time.time()


def _contexto_pagina(db, *, error="", aviso="") -> dict:
    lectura = session.get(SESION_LECTURA)
    proveedores = _proveedores(db) if session.get("auth_ok") else []
    sugerido = None
    cliente = {"ok": True, "alerta": "", "leido": "", "rut": "", "empresa": ""}
    if lectura:
        sugerido = sugerir_proveedor(
            lectura.get("proveedor") or "",
            proveedores,
            lectura.get("rut_proveedor") or "",
        )
        cliente = revisar_cliente(db, lectura)
    rubros = ops_cc.list_rubros(db, solo_activos=True) if session.get("auth_ok") else []
    cotizaciones = core.cotizaciones_abiertas(db) if session.get("auth_ok") else []
    ten = get_tenant(session.get("tenant_slug")) or {}
    return {
        "error": error,
        "aviso": aviso,
        "acceso": not session.get("auth_ok"),
        "pendiente": session.get(SESION_PENDIENTE),
        "empresa_actual": ten.get("nombre") or "",
        "usuario_email": session.get("auth_user") or "",
        "empresas_cambio": _empresas_del_usuario(session.get("auth_user") or "")
        if session.get("auth_ok")
        else [],
        "sin_permiso": bool(session.get("auth_ok")) and not _puede_enviar(),
        "clave_gemini_guardada": bool(clave_gemini(db)) if session.get("auth_ok") else False,
        "lectura": lectura,
        "proveedores": proveedores,
        "proveedor_sugerido": sugerido,
        "cliente_ok": bool(cliente.get("ok")),
        "cliente_alerta": cliente.get("alerta") or "",
        "cliente_leido": cliente.get("leido") or "",
        "cliente_rut": cliente.get("rut") or "",
        "rubros": rubros,
        "cotizaciones": cotizaciones,
        "hoy": core.hoy_chile().isoformat(),
        "inactividad_segundos": IDLE_SECONDS,
    }


def register_compra_link_routes(app, login_required):
    @app.context_processor
    def _compra_link_badge():
        if not session.get("auth_ok"):
            return {"compra_link_pendientes": 0}
        try:
            db = core.conn()
            n = contar_pendientes(db)
            db.close()
            return {"compra_link_pendientes": n}
        except Exception:
            return {"compra_link_pendientes": 0}

    @app.route("/compra-link", methods=["GET", "POST"])
    def compra_link():
        error = ""
        aviso = ""
        if request.args.get("inactividad"):
            aviso = "La sesión se cerró por inactividad."
        action = (request.form.get("action") or "").strip()

        if request.method == "POST" and action == "entrar":
            pendiente = session.get(SESION_PENDIENTE) or {}
            if pendiente.get("options") and request.form.get("tenant_slug"):
                slug = (request.form.get("tenant_slug") or "").strip().lower()
                elegido = next(
                    (op for op in pendiente.get("options") or [] if op.get("slug") == slug),
                    None,
                )
                if not elegido:
                    error = "Elija la empresa."
                else:
                    session.pop(SESION_PENDIENTE, None)
                    _activar(slug, elegido["user"])
                    return redirect(url_for("compra_link"))
            else:
                from rmweb.app import _find_login_matches

                email = (request.form.get("email") or "").strip()
                clave = request.form.get("password") or ""
                matches = _find_login_matches(email, clave)
                if not matches:
                    error = "Usuario o clave incorrectos, o periodo de prueba finalizado."
                elif len(matches) == 1:
                    _activar(matches[0]["slug"], matches[0]["user"])
                    return redirect(url_for("compra_link"))
                else:
                    session[SESION_PENDIENTE] = {
                        "options": [
                            {
                                "slug": m["slug"],
                                "nombre": m["nombre"],
                                "user": m["user"],
                            }
                            for m in matches
                        ]
                    }
                    return redirect(url_for("compra_link"))

        if request.method == "POST" and action == "salir":
            session.clear()
            return redirect(url_for("compra_link"))

        if request.method == "POST" and action == "salir_inactividad":
            session.clear()
            return redirect(url_for("compra_link", inactividad=1))

        if request.method == "POST" and action == "actividad":
            if not session.get("auth_ok"):
                return {"ok": False, "error": "session_expired"}, 401
            session["last_activity"] = time.time()
            return {"ok": True}

        if request.method == "POST" and action == "cambiar_empresa":
            if not session.get("auth_ok"):
                return redirect(url_for("compra_link"))
            slug = (request.form.get("tenant_slug") or "").strip().lower()
            opciones = _empresas_del_usuario(session.get("auth_user") or "")
            elegido = next((op for op in opciones if op["slug"] == slug), None)
            if not elegido:
                error = "No puede cambiar a esa empresa."
            else:
                user = elegido["user"]
                _activar(
                    slug,
                    {
                        "usuario": user["usuario"],
                        "nombre": user.get("nombre") or user["usuario"],
                        "tipo": user.get("tipo") or "Consulta",
                        "fecha_expira": (user.get("fecha_expira") or "")[:10],
                    },
                )
                return redirect(url_for("compra_link"))

        db = None
        if session.get("auth_ok"):
            db = core.conn()
            ops.ensure_ops_schema(db)
            ops_cc.ensure_cc_schema(db)
            migrar_tabla(db)

        if request.method == "POST" and session.get("auth_ok") and db is not None:
            if action == "leer_documento":
                result = leer_archivo(db)
                if not result.get("ok"):
                    error = result.get("msg") or "No se pudo leer el documento."
            elif action == "crear_proveedor":
                result = crear_proveedor(db)
                if result.get("ok"):
                    aviso = result.get("msg") or ""
                else:
                    error = result.get("msg") or ""
            elif action == "guardar_lectura":
                result = registrar_pendiente(db)
                if result.get("ok"):
                    aviso = result.get("msg") or ""
                else:
                    error = result.get("msg") or ""
            elif action == "descartar_lectura":
                session.pop(SESION_LECTURA, None)

        if db is None:
            # Página de acceso: no hay tenant todavía.
            ctx = {
                "error": error,
                "aviso": aviso,
                "acceso": True,
                "pendiente": session.get(SESION_PENDIENTE),
                "empresa_actual": "",
                "usuario_email": "",
                "empresas_cambio": [],
                "sin_permiso": False,
                "clave_gemini_guardada": False,
                "lectura": None,
                "proveedores": [],
                "proveedor_sugerido": None,
                "cliente_ok": True,
                "cliente_alerta": "",
                "cliente_leido": "",
                "cliente_rut": "",
                "rubros": [],
                "cotizaciones": [],
                "hoy": core.hoy_chile().isoformat(),
                "inactividad_segundos": IDLE_SECONDS,
            }
            return render_template("compra_link/form.html", **ctx)

        ctx = _contexto_pagina(db, error=error, aviso=aviso)
        db.close()
        return render_template("compra_link/form.html", **ctx)

    @app.route("/admin/api/clave", methods=["POST"])
    @login_required
    def compra_link_clave():
        if not _es_admin():
            flash("Solo un administrador puede guardar la clave de Gemini.", "danger")
            return redirect(url_for("admin", tab="api"))
        db = core.conn()
        result = guardar_clave_gemini(db, request.form.get("clave_gemini") or "")
        db.close()
        flash(result.get("msg") or "", "ok" if result.get("ok") else "danger")
        return redirect(url_for("admin", tab="api"))

    @app.route("/compras/compra-link/<codigo>/autorizar", methods=["POST"])
    @login_required
    def compra_link_autorizar(codigo: str):
        db = core.conn()
        result = autorizar_registro(db, codigo, _usuario())
        db.close()
        flash(result.get("msg") or "", "ok" if result.get("ok") else "danger")
        if result.get("ok") and result.get("factura_id"):
            return redirect(url_for("compras_detalle", fid=result["factura_id"]))
        return redirect(url_for("compras_list"))

    @app.route("/compras/compra-link/<codigo>/rechazar", methods=["POST"])
    @login_required
    def compra_link_rechazar(codigo: str):
        db = core.conn()
        result = rechazar_registro(
            db, codigo, _usuario(), request.form.get("motivo") or ""
        )
        db.close()
        flash(result.get("msg") or "", "ok" if result.get("ok") else "danger")
        return redirect(url_for("compras_list"))
