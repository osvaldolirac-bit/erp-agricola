"""Lector de boletas y facturas para Compras.

La foto se lee con Gemini. La clave queda en schema_meta del tenant.
El guardado reutiliza el ingreso actual de gastos, insumos y petróleo.
"""
from __future__ import annotations

import base64
import json
import re

import requests
from flask import request, session

CLAVE_META = "gemini_api_key_compras"
SESION_LECTURA = "compras_lectura"
MODELOS = ("gemini-3.5-flash-lite", "gemini-flash-latest")
MAX_FOTO = 8 * 1024 * 1024

PROMPT = """Lee la foto de este documento chileno (boleta o factura) y responde solo con un JSON, sin texto alrededor.

No inventes datos. Si un campo no se lee, déjalo vacío o null.
Los montos van en pesos chilenos, sin puntos de miles y sin signo $.
Las fechas van como AAAA-MM-DD.
El RUT va con puntos y guion, por ejemplo 76.123.456-7.

Clasifica la compra en uno de estos tres tipos:
- "gastos": gasto general, servicio, repuesto, ferretería u otro gasto que no es insumo de bodega ni petróleo.
- "insumos": productos químicos, fertilizantes, agroquímicos u otros insumos que entran a bodega.
- "petroleo": compra de petróleo, diésel o combustible.

Si el documento muestra litros de combustible, ponlos en "litros". Si no, null.
En las líneas, precio_unitario y total van netos, sin IVA.

JSON:
{
  "tipo_documento": "factura" | "boleta" | "otro",
  "numero": "",
  "fecha_emision": "",
  "proveedor": "",
  "rut_proveedor": "",
  "razon_social_comprador": "",
  "neto": null,
  "iva": null,
  "total": null,
  "litros": null,
  "tipo_compra": "gastos" | "insumos" | "petroleo",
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


def _meta(conn, clave: str) -> str:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_meta (clave TEXT PRIMARY KEY, valor TEXT)"
    )
    row = conn.execute(
        "SELECT valor FROM schema_meta WHERE clave=?", (clave,)
    ).fetchone()
    if not row:
        return ""
    return str(row[0] or "").strip()


def clave_guardada(conn) -> str:
    return _meta(conn, CLAVE_META)


def guardar_clave(conn, clave: str) -> dict:
    clave = (clave or "").strip()
    if len(clave) < 20:
        return {"ok": False, "msg": "La clave de Gemini se ve incompleta."}
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_meta (clave TEXT PRIMARY KEY, valor TEXT)"
    )
    conn.execute(
        "INSERT INTO schema_meta (clave, valor) VALUES (?, ?) "
        "ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
        (CLAVE_META, clave),
    )
    conn.commit()
    return {"ok": True, "msg": "Clave de Gemini guardada."}


def secciones_para(admin: bool) -> list[tuple[str, str]]:
    secs = [
        ("historial", "HISTORIAL"),
        ("ingreso", "INGRESO"),
        ("caja", "CAJA CHICA"),
        ("lector", "LECTOR"),
    ]
    if admin:
        secs.append(("config", "CONFIGURACIÓN"))
    return secs


def contexto_config(conn, admin: bool) -> dict:
    clave = clave_guardada(conn) if admin else ""
    return {
        "es_admin": admin,
        "clave_gemini_guardada": bool(clave),
        "clave_gemini_final": clave[-4:] if len(clave) >= 4 else "",
    }


def _norm(texto: str) -> str:
    return " ".join((texto or "").upper().split())


def sugerir_proveedor(leido: str, proveedores: list[dict]) -> str:
    objetivo = _norm(leido)
    if not objetivo:
        return ""
    exactos = [p["nombre"] for p in proveedores if _norm(p.get("nombre")) == objetivo]
    if len(exactos) == 1:
        return exactos[0]
    parciales = [
        p["nombre"]
        for p in proveedores
        if objetivo in _norm(p.get("nombre")) or _norm(p.get("nombre")) in objetivo
    ]
    if len(parciales) == 1:
        return parciales[0]
    return ""


def _match_producto(conn, nombre: str) -> tuple[int | None, str]:
    try:
        from demo_web.services.espino_compras_kardex import match_producto_id

        pid = match_producto_id(conn, nombre)
    except Exception:
        row = conn.execute(
            "SELECT id FROM inventario WHERE UPPER(TRIM(producto))=?",
            ((nombre or "").upper().strip(),),
        ).fetchone()
        pid = int(row[0]) if row else None
    if not pid:
        return None, ""
    row = conn.execute(
        "SELECT producto, COALESCE(unidad_medida, '') FROM inventario WHERE id=?",
        (pid,),
    ).fetchone()
    if not row:
        return pid, ""
    return pid, str(row[0] or "")


def enriquecer_lectura(conn, lectura: dict) -> dict:
    data = dict(lectura or {})
    lineas = []
    for ln in data.get("lineas") or []:
        item = dict(ln)
        pid, nombre = _match_producto(conn, item.get("descripcion") or "")
        item["producto_id"] = pid
        item["producto_bodega"] = nombre
        if not item.get("precio_unitario") and item.get("total") and item.get("cantidad"):
            try:
                item["precio_unitario"] = float(item["total"]) / float(item["cantidad"])
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        lineas.append(item)
    data["lineas"] = lineas
    return data


def contexto_lector(demo, conn) -> dict:
    from demo_web.services.native._helpers import hoy_demo

    lectura = session.get(SESION_LECTURA) or None
    if lectura:
        lectura = enriquecer_lectura(conn, lectura)
    proveedores = []
    try:
        from demo_web.services.native.compras import _proveedores_options

        proveedores = _proveedores_options(conn)
    except Exception:
        proveedores = []
    razones = list(getattr(demo, "RAZONES_SOCIALES_COMPRAS", []) or [])
    try:
        from demo_web.services.tenant_scope import razones_sociales_compras

        razones = razones_sociales_compras(demo)
    except Exception:
        pass
    centros = list(getattr(demo, "CENTROS_COSTO", []) or [])
    try:
        from demo_web.services.tenant_scope import centros_costo

        centros = centros_costo(demo)
    except Exception:
        pass
    productos = []
    try:
        for row in conn.execute(
            "SELECT producto FROM inventario ORDER BY producto"
        ).fetchall():
            productos.append(str(row[0] or ""))
    except Exception:
        productos = []
    sugerido = ""
    razon_sug = razones[0] if razones else ""
    if lectura:
        sugerido = sugerir_proveedor(lectura.get("proveedor") or "", proveedores)
        razon_sug = _razon_sugerida(lectura, razones)
    monto = None
    if lectura:
        monto = lectura.get("total")
        if monto is None:
            monto = lectura.get("neto")
    return {
        "clave_gemini_guardada": bool(clave_guardada(conn)),
        "lectura": lectura,
        "proveedores": proveedores,
        "proveedor_sugerido": sugerido,
        "razon_sugerida": razon_sug,
        "razones_sociales": razones,
        "tipos_gasto": list(getattr(demo, "TIPOS_GASTO_ALTA", []) or []),
        "centros_costo": centros,
        "productos_bodega": productos,
        "monto_sugerido": monto,
        "hoy": hoy_demo(demo).isoformat(),
        "tipos_documento_lector": (("33", "Factura (33)"), ("39", "Boleta (39)")),
        "es_admin": bool(demo.es_admin()) and not bool(demo.es_solo_lectura()),
    }


def _json_desde_texto(texto: str) -> dict:
    raw = (texto or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw).strip()
        raw = re.sub(r"```$", "", raw).strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("La lectura no devolvió un documento.")
    return data


def _llamar_gemini(clave: str, mime: str, foto: bytes) -> dict:
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": PROMPT},
                    {
                        "inline_data": {
                            "mime_type": mime,
                            "data": base64.b64encode(foto).decode("ascii"),
                        }
                    },
                ]
            }
        ]
    }
    ultimo = "Gemini no respondió."
    for modelo in MODELOS:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{modelo}:generateContent"
        )
        try:
            resp = requests.post(
                url,
                params={"key": clave},
                json=payload,
                timeout=35,
            )
        except requests.RequestException:
            ultimo = "No se pudo conectar con Gemini."
            continue
        if resp.status_code == 404:
            ultimo = "El modelo de Gemini no está disponible."
            continue
        if resp.status_code >= 400:
            ultimo = f"Gemini rechazó la lectura ({resp.status_code})."
            continue
        cuerpo = resp.json()
        partes = (
            (((cuerpo.get("candidates") or [{}])[0].get("content") or {}).get("parts"))
            or []
        )
        texto = "".join(str(p.get("text") or "") for p in partes)
        if not texto.strip():
            ultimo = "Gemini no devolvió datos del documento."
            continue
        return _json_desde_texto(texto)
    raise RuntimeError(ultimo)


def _fecha_iso(valor) -> str:
    texto = str(valor or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto):
        return texto
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", texto)
    if m:
        d, mes, y = m.groups()
        return f"{y}-{int(mes):02d}-{int(d):02d}"
    return ""


def _num(valor):
    if valor is None or valor == "":
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def normalizar_lectura(data: dict) -> dict:
    tipo = str(data.get("tipo_compra") or "gastos").strip().lower()
    if tipo not in {"gastos", "insumos", "petroleo"}:
        tipo = "gastos"
    doc = str(data.get("tipo_documento") or "").strip().lower()
    if doc == "boleta":
        codigo = "39"
    elif doc == "factura":
        codigo = "33"
    else:
        codigo = "33"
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
                "unidad": str(ln.get("unidad") or "").strip(),
                "precio_unitario": _num(ln.get("precio_unitario")),
                "total": _num(ln.get("total")),
            }
        )
    return {
        "tipo_documento": codigo,
        "numero": str(data.get("numero") or "").strip(),
        "fecha_emision": _fecha_iso(data.get("fecha_emision")),
        "proveedor": str(data.get("proveedor") or "").strip(),
        "rut_proveedor": str(data.get("rut_proveedor") or "").strip(),
        "razon_social_comprador": str(data.get("razon_social_comprador") or "").strip(),
        "neto": _num(data.get("neto")),
        "iva": _num(data.get("iva")),
        "total": _num(data.get("total")),
        "litros": _num(data.get("litros")),
        "tipo_compra": tipo,
        "concepto": str(data.get("concepto") or "").strip(),
        "lineas": lineas,
        "dudas": str(data.get("dudas") or "").strip(),
    }


def _jpeg_para_gemini(blob: bytes) -> bytes:
    """Achica la foto del celular y la deja en JPEG para que la lectura no se quede pegada."""
    import io

    from PIL import Image

    try:
        imagen = Image.open(io.BytesIO(blob))
        imagen = imagen.convert("RGB")
        imagen.thumbnail((1600, 1600))
        salida = io.BytesIO()
        imagen.save(salida, format="JPEG", quality=75)
        return salida.getvalue()
    except Exception as exc:
        if blob[:3] == b"\xff\xd8\xff":
            return blob
        raise RuntimeError("No se pudo abrir la foto. Sáquela de nuevo.") from exc


def leer_foto(conn) -> dict:
    clave = clave_guardada(conn)
    if not clave:
        return {
            "ok": False,
            "msg": "Falta la clave de Gemini. Un administrador la guarda en Configuración.",
        }
    foto = request.files.get("foto")
    if not foto or not foto.filename:
        return {"ok": False, "msg": "Saque o elija la foto del documento."}
    blob = foto.read()
    if not blob:
        return {"ok": False, "msg": "La foto llegó vacía."}
    if len(blob) > MAX_FOTO:
        return {"ok": False, "msg": "La foto pesa demasiado. Sáquela de nuevo."}
    try:
        blob = _jpeg_para_gemini(blob)
        data = normalizar_lectura(_llamar_gemini(clave, "image/jpeg", blob))
    except Exception as exc:
        msg = str(exc) or "No se pudo leer el documento."
        if clave and clave in msg:
            msg = "No se pudo leer el documento."
        return {"ok": False, "msg": msg}
    session[SESION_LECTURA] = enriquecer_lectura(conn, data)
    session.modified = True
    return {"ok": True, "msg": "Documento leído. Revise los datos antes de guardar."}


def _razon_sugerida(lectura: dict, razones: list[str]) -> str:
    texto = (lectura.get("razon_social_comprador") or "").strip().lower()
    if not texto:
        return razones[0] if razones else ""
    for razon in razones:
        if razon.lower() in texto or texto in razon.lower():
            return razon
    if "carlos" in texto:
        for razon in razones:
            if "carlos" in razon.lower():
                return razon
    if "concep" in texto:
        for razon in razones:
            if "concep" in razon.lower():
                return razon
    return razones[0] if razones else ""


def preparar_guardado(demo, conn) -> dict | None:
    """Deja el carro de insumos listo. None si el tipo no es insumos."""
    tipo = (request.form.get("tipo_compra") or "").strip()
    if tipo != "insumos":
        return None
    from demo_web.services.native.compras import _set_car

    try:
        n = int(request.form.get("n_lineas") or 0)
    except ValueError:
        n = 0
    car = []
    for i in range(n):
        nombre = (request.form.get(f"linea_nombre_{i}") or "").strip()
        if not nombre:
            continue
        try:
            cant = float(request.form.get(f"linea_cant_{i}") or 0)
            neto = float(request.form.get(f"linea_neto_{i}") or 0)
        except ValueError:
            return {"ok": False, "msg": "Cantidad o precio de una línea no es válido."}
        if cant <= 0 or neto <= 0:
            return {"ok": False, "msg": "Cada insumo necesita cantidad y precio neto."}
        pid, nombre_bodega = _match_producto(conn, nombre)
        if nombre_bodega:
            nombre = nombre_bodega
        unidad = (request.form.get(f"linea_um_{i}") or "").strip() or getattr(
            demo, "DEFAULT_UNIDAD_INSUMO", "kg"
        )
        car.append(
            {
                "id": pid,
                "n": nombre,
                "c": cant,
                "p": neto,
                "t": cant * neto,
                "nuevo": pid is None,
                "um": unidad,
                "familia": "OTROS",
                "ingrediente_activo": "",
            }
        )
    if not car:
        return {"ok": False, "msg": "Agregue al menos un insumo leído."}
    _set_car(car)
    return {"ok": True, "msg": ""}


def limpiar_lectura() -> None:
    session.pop(SESION_LECTURA, None)
    session.modified = True


def url_lector_publico() -> str:
    import os

    from flask import current_app

    base = (
        os.environ.get("ERP_PUBLIC_BASE_URL")
        or current_app.config.get("ERP_PUBLIC_BASE_URL")
        or "https://erpmaster.cl"
    ).rstrip("/")
    prefix = (current_app.config.get("APPLICATION_ROOT") or "/agricola").rstrip("/")
    return f"{base}{prefix}/lector-compras"


def manifest_lector(start_url: str, icon_url: str) -> dict:
    return {
        "name": "Lector de compras",
        "short_name": "Lector",
        "start_url": start_url,
        "scope": start_url.split("?")[0],
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#0d6efd",
        "icons": [
            {"src": icon_url, "sizes": "192x192", "type": "image/png"},
            {"src": icon_url, "sizes": "512x512", "type": "image/png"},
        ],
    }


SW_LECTOR = """self.addEventListener('install', (e) => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => {});
"""
