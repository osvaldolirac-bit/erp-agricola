"""Lector de boletas y facturas para Compras.

La foto se lee con Gemini. La clave queda en schema_meta del tenant.
Compra Link deja la compra pendiente hasta que un administrador la autoriza.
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

PROMPT = """Lee este documento chileno (boleta o factura), en foto o PDF, y responde solo con un JSON, sin texto alrededor.

No inventes datos. Si un campo no se lee, déjalo vacío o null.
Los montos van en pesos chilenos, sin puntos de miles y sin signo $.
Las fechas van como AAAA-MM-DD.
fecha_emision es la fecha del documento.
fecha_vencimiento es la fecha de vencimiento o de pago impresa en el documento. Si no aparece, déjala vacía. No copies la fecha de emisión.
El RUT va con puntos y guion, por ejemplo 76.123.456-7.
razon_social_comprador es el cliente o receptor del documento, no el proveedor.
rut_comprador es el RUT del cliente o receptor. Si no aparece, déjalo vacío.

Clasifica la compra en uno de estos tres tipos:
- "gastos": gasto general, servicio, repuesto, ferretería u otro gasto que no es insumo de bodega ni petróleo.
- "insumos": productos químicos, fertilizantes, agroquímicos u otros insumos que entran a bodega. Si las líneas son fertilizante, pesticida o agroquímico, usa insumos.
- "petroleo": compra de petróleo, diésel o combustible.

Si el documento muestra litros de combustible, ponlos en "litros". Si no, null.
En las líneas, precio_unitario y total van netos, sin IVA.

JSON:
{
  "tipo_documento": "factura" | "boleta" | "otro",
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
        ("lector", "COMPRA LINK"),
    ]
    return secs


def contexto_config(conn, admin: bool) -> dict:
    clave = clave_guardada(conn) if admin else ""
    return {
        "es_admin": admin,
        "clave_gemini_guardada": bool(clave),
        "clave_gemini_final": clave[-4:] if len(clave) >= 4 else "",
    }


def _norm(texto: str) -> str:
    import unicodedata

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


def sugerir_proveedor(leido: str, proveedores: list[dict], rut: str = "") -> str:
    clave_rut = _rut_clave(rut)
    if len(clave_rut) >= 7:
        por_rut = [
            p["nombre"]
            for p in proveedores
            if _rut_clave(p.get("rut") or "") == clave_rut
        ]
        if len(por_rut) == 1:
            return por_rut[0]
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


def _proveedores_con_rut(conn, proveedores: list[dict]) -> list[dict]:
    ruts = {}
    try:
        for nombre, rut in conn.execute(
            "SELECT nombre, COALESCE(rut, '') FROM maestra_proveedores"
        ):
            ruts[str(nombre or "")] = str(rut or "")
    except Exception:
        ruts = {}
    out = []
    for p in proveedores:
        item = dict(p)
        item["rut"] = ruts.get(p.get("nombre") or "", "")
        out.append(item)
    return out


_STOP_PRODUCTO = {
    "SL", "LT", "KG", "CC", "ML", "UN", "GR", "DE", "DEL", "LA", "EL",
    "LOS", "LAS", "CON", "PARA", "POR", "THE",
}


def _tokens_producto(nombre: str) -> set[str]:
    tokens = set()
    for tok in _norm(nombre).split():
        if tok in _STOP_PRODUCTO or tok.isdigit() or len(tok) < 4:
            continue
        tokens.add(tok)
    return tokens


def _candidatos_producto(conn, nombre: str, limite: int = 8) -> list[dict]:
    """Productos de bodega que se parecen al nombre leído en el documento."""
    consulta = _norm(nombre)
    if not consulta:
        return []
    tokens = _tokens_producto(nombre)
    try:
        rows = conn.execute(
            """SELECT id, producto, COALESCE(stock, 0), COALESCE(unidad_medida, '')
               FROM inventario ORDER BY producto"""
        ).fetchall()
    except Exception:
        return []
    hallados = []
    for row in rows:
        producto = str(row[1] or "").strip()
        plano = _norm(producto)
        if not plano:
            continue
        exacto = plano == consulta
        contiene = consulta in plano or plano in consulta
        comunes = tokens & _tokens_producto(producto)
        if not (exacto or contiene or comunes):
            continue
        try:
            stock_txt = f"{float(row[2] or 0):.2f}".rstrip("0").rstrip(".")
        except (TypeError, ValueError):
            stock_txt = str(row[2] or "0")
        hallados.append(
            {
                "id": int(row[0]),
                "producto": producto,
                "stock": stock_txt,
                "unidad": str(row[3] or ""),
                "exacto": exacto,
            }
        )
    hallados.sort(key=lambda item: (not item["exacto"], item["producto"]))
    return hallados[:limite]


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
        candidatos = _candidatos_producto(conn, item.get("descripcion") or "")
        item["candidatos"] = candidatos
        exactos = [c for c in candidatos if c.get("exacto")]
        item["producto_id"] = exactos[0]["id"] if len(exactos) == 1 else None
        item["producto_bodega"] = exactos[0]["producto"] if len(exactos) == 1 else ""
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

        proveedores = _proveedores_con_rut(conn, _proveedores_options(conn))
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
        sugerido = sugerir_proveedor(
            lectura.get("proveedor") or "",
            proveedores,
            lectura.get("rut_proveedor") or "",
        )
        razon_sug = _razon_sugerida(lectura, razones)
    cliente = revisar_cliente(lectura) if lectura else {
        "ok": True,
        "alerta": "",
        "empresa": "",
        "leido": "",
        "rut": "",
    }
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
        "proveedor_en_bd": bool(sugerido),
        "razon_sugerida": razon_sug,
        "razones_sociales": razones,
        "cliente_ok": bool(cliente.get("ok")),
        "cliente_alerta": cliente.get("alerta") or "",
        "cliente_empresa": cliente.get("empresa") or "",
        "cliente_leido": cliente.get("leido") or "",
        "cliente_rut": cliente.get("rut") or "",
        "tipos_gasto": list(getattr(demo, "TIPOS_GASTO_ALTA", []) or []),
        "centros_costo": centros,
        "productos_bodega": productos,
        "monto_sugerido": monto,
        "hoy": hoy_demo(demo).isoformat(),
        "tipos_documento_lector": (("33", "Factura (33)"), ("39", "Boleta (39)")),
        "es_admin": bool(demo.es_admin()) and not bool(demo.es_solo_lectura()),
        "compra_link_registros": listar_registros(conn),
        "compra_link_pendientes": contar_pendientes(conn),
        "compra_link_puede_autorizar": bool(demo.es_admin()) and not bool(demo.es_solo_lectura()),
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


def _completar_montos(neto, iva, total, lineas: list[dict]):
    """Completa el monto que falte cuando los otros dos ya están leídos."""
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
    neto, iva, total = _completar_montos(
        _num(data.get("neto")),
        _num(data.get("iva")),
        _num(data.get("total")),
        lineas,
    )
    return {
        "tipo_documento": codigo,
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


def _es_pdf(blob: bytes, nombre: str = "", mime: str = "") -> bool:
    if blob[:4] == b"%PDF":
        return True
    nombre = (nombre or "").lower()
    mime = (mime or "").lower()
    return nombre.endswith(".pdf") or mime == "application/pdf"


def leer_foto(conn) -> dict:
    clave = clave_guardada(conn)
    if not clave:
        return {
            "ok": False,
            "msg": "Falta la clave de Gemini. Un administrador la guarda en Administración → API.",
        }
    foto = request.files.get("foto")
    if not foto or not foto.filename:
        return {"ok": False, "msg": "Saque una foto o elija una foto o un PDF."}
    blob = foto.read()
    if not blob:
        return {"ok": False, "msg": "El archivo llegó vacío."}
    if len(blob) > MAX_FOTO:
        return {"ok": False, "msg": "El archivo pesa demasiado. Elija uno más liviano."}
    try:
        if _es_pdf(blob, foto.filename or "", foto.mimetype or ""):
            if blob[:4] != b"%PDF":
                return {"ok": False, "msg": "No se pudo abrir el PDF. Elija otro archivo."}
            data = normalizar_lectura(_llamar_gemini(clave, "application/pdf", blob))
        else:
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


def _slug_compra() -> str:
    try:
        from demo_web.services.tenant_scope import tenant_slug

        slug = tenant_slug()
        if slug:
            return slug
    except Exception:
        pass
    return (session.get("tenant_slug") or "").strip().lower()


def _clientes_empresa(slug: str) -> list[dict]:
    if slug == "espino":
        return [
            {
                "razon": "El Espino",
                "rut": "773524475",
                "claves": ("ESPINO",),
            }
        ]
    if slug in {"concepcion", "lc"}:
        return [
            {
                "razon": "La Concepción",
                "rut": "760568139",
                "claves": ("CONCEPCION",),
            },
            {
                "razon": "Carlos Lira",
                "rut": "40176861",
                "claves": ("CARLOS LIRA",),
            },
        ]
    return [
        {
            "razon": "ERP Demo Agrícola",
            "rut": "",
            "claves": ("DEMO AGRICOLA", "ERP DEMO"),
        }
    ]


def _nombre_empresa(slug: str) -> str:
    if slug == "espino":
        return "El Espino"
    if slug in {"concepcion", "lc"}:
        return "La Concepción"
    return "DEMO Agrícola"


def _cliente_coincide(nombre: str, rut: str, clientes: list[dict]) -> dict | None:
    clave_rut = _rut_clave(rut)
    if len(clave_rut) >= 7:
        for cliente in clientes:
            if cliente.get("rut") and cliente["rut"] == clave_rut:
                return cliente
        # Un RUT conocido de otra empresa no se asimila por el nombre.
        conocidos = {"760568139", "40176861", "773524475"}
        if clave_rut in conocidos:
            return None
    texto = _norm(nombre)
    if not texto:
        return None
    for cliente in clientes:
        if any(clave in texto for clave in cliente.get("claves") or ()):
            return cliente
        if _norm(cliente.get("razon") or "") and _norm(cliente.get("razon") or "") in texto:
            return cliente
    return None


def revisar_cliente(lectura: dict | None) -> dict:
    slug = _slug_compra()
    empresa = _nombre_empresa(slug)
    clientes = _clientes_empresa(slug)
    nombre = str((lectura or {}).get("razon_social_comprador") or "").strip()
    rut = str((lectura or {}).get("rut_comprador") or "").strip()
    if not nombre and not rut:
        return {
            "ok": False,
            "empresa": empresa,
            "leido": "",
            "rut": "",
            "alerta": (
                f"No se leyó el cliente del documento. "
                f"Revise si corresponde a {empresa}. ¿Quiere seguir con la compra?"
            ),
        }
    if _cliente_coincide(nombre, rut, clientes):
        return {"ok": True, "empresa": empresa, "leido": nombre, "rut": rut, "alerta": ""}
    leido = nombre or "sin nombre"
    if rut:
        leido = f"{leido} · {rut}"
    return {
        "ok": False,
        "empresa": empresa,
        "leido": nombre,
        "rut": rut,
        "alerta": (
            f"El cliente del documento ({leido}) no corresponde a los datos de {empresa}. "
            f"¿Quiere seguir con la compra?"
        ),
    }


def _razon_sugerida(lectura: dict, razones: list[str]) -> str:
    hallado = _cliente_coincide(
        lectura.get("razon_social_comprador") or "",
        lectura.get("rut_comprador") or "",
        _clientes_empresa(_slug_compra()),
    )
    if hallado:
        for razon in razones:
            if _norm(razon) == _norm(hallado.get("razon") or ""):
                return razon
        return hallado.get("razon") or (razones[0] if razones else "")
    texto = (lectura.get("razon_social_comprador") or "").strip().lower()
    if not texto:
        return razones[0] if razones else ""
    for razon in razones:
        if razon.lower() in texto or texto in razon.lower():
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
        eleccion = (request.form.get(f"linea_eleccion_{i}") or "").strip()
        if eleccion == "nuevo":
            if request.form.get(f"linea_crear_{i}") != "1":
                return {
                    "ok": False,
                    "msg": f"Confirme si desea crear el producto nuevo {nombre}.",
                }
            pid = None
        elif eleccion.isdigit():
            row = conn.execute(
                "SELECT id, producto FROM inventario WHERE id=?",
                (int(eleccion),),
            ).fetchone()
            if not row:
                return {"ok": False, "msg": "El producto elegido ya no está en bodega."}
            pid = int(row[0])
            nombre = str(row[1] or nombre)
        else:
            return {
                "ok": False,
                "msg": f"Indique si {nombre} coincide con un producto de bodega o confirme crear uno nuevo.",
            }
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
        "name": "Compra Link",
        "short_name": "Compra Link",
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


def migrar_tabla(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS compras_link (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo TEXT UNIQUE NOT NULL,
            creado_en TEXT NOT NULL,
            usuario TEXT NOT NULL,
            estado TEXT NOT NULL DEFAULT 'pendiente',
            tipo_compra TEXT,
            nro_doc TEXT,
            proveedor TEXT,
            monto REAL,
            litros REAL,
            concepto TEXT,
            razon_social TEXT,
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
    cols = {r[1] for r in conn.execute("PRAGMA table_info(compras_link)").fetchall()}
    if "factura_id" not in cols:
        conn.execute("ALTER TABLE compras_link ADD COLUMN factura_id INTEGER")
    conn.commit()


def _siguiente_codigo(conn) -> str:
    row = conn.execute(
        "SELECT codigo FROM compras_link WHERE codigo LIKE 'COM-%' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    n = 0
    if row and row[0]:
        try:
            n = int(str(row[0]).split("-", 1)[1])
        except (IndexError, ValueError):
            n = 0
    return f"COM-{n + 1:04d}"


def _payload_formulario(tipo: str | None = None) -> list[list[str]]:
    """Guarda el formulario. En insumos y petróleo no arrastra el tipo de gasto oculto."""
    pares = []
    omitir_gasto = tipo in {"insumos", "petroleo"}
    for clave in request.form:
        if clave == "action":
            continue
        if omitir_gasto and (clave in {"tipo_gasto", "imputacion"} or clave.startswith("cc_")):
            continue
        for valor in request.form.getlist(clave):
            pares.append([clave, valor])
    return pares


def _monto_formulario(tipo: str) -> float:
    try:
        total = float(request.form.get("monto") or request.form.get("total") or 0)
    except ValueError:
        total = 0.0
    if total > 0:
        return total
    if tipo != "insumos":
        return 0.0
    try:
        n = int(request.form.get("n_lineas") or 0)
    except ValueError:
        n = 0
    neto = 0.0
    for i in range(n):
        try:
            cant = float(request.form.get(f"linea_cant_{i}") or 0)
            precio = float(request.form.get(f"linea_neto_{i}") or 0)
        except ValueError:
            continue
        neto += cant * precio
    return round(neto * 1.19, 2)


def _resumen_formulario(demo, tipo: str) -> str:
    if tipo == "gastos":
        from demo_web.services.tenant_scope import centros_costo

        ccs = [c for c in centros_costo(demo) if request.form.get(f"cc_{c}") == "1"]
        imputa = (request.form.get("imputacion") or "").strip()
        partes = []
        if ccs:
            partes.append(", ".join(ccs))
        if imputa:
            partes.append("imputa " + imputa)
        return " · ".join(partes)
    if tipo == "petroleo":
        return f"{request.form.get('litros') or '0'} L"
    try:
        n = int(request.form.get("n_lineas") or 0)
    except ValueError:
        n = 0
    nombres = []
    for i in range(n):
        nombre = (request.form.get(f"linea_nombre_{i}") or "").strip()
        if nombre:
            nombres.append(nombre)
    return ", ".join(nombres)


def _tipo_proveedor_lectura(tipo_compra: str) -> str:
    if tipo_compra == "insumos":
        return "Insumos"
    if tipo_compra == "petroleo":
        return "Combustible"
    return "Proveedor"


def _usar_proveedor_en_lectura(nombre: str, rut: str) -> None:
    lectura = dict(session.get(SESION_LECTURA) or {})
    lectura["proveedor"] = nombre
    if rut:
        lectura["rut_proveedor"] = rut
    session[SESION_LECTURA] = lectura


def crear_proveedor_desde_lectura(demo, conn) -> dict:
    """Crea el proveedor leído en el documento. Lo puede hacer quien registra la compra."""
    if demo.es_solo_lectura():
        return {"ok": False, "msg": "Modo solo lectura: no puede crear proveedores."}
    lectura = session.get(SESION_LECTURA) or {}
    if not lectura:
        return {"ok": False, "msg": "No hay un documento leído. Vuelva a subir la foto."}
    from erp_proveedores import (
        _nombre_en_maestra,
        _normalizar_texto,
        generar_codigo_proveedor,
        migrar_maestra_proveedores,
    )
    from erp_rut import validar_rut_campo

    migrar_maestra_proveedores(conn)
    nom = _normalizar_texto(
        request.form.get("nombre_proveedor") or lectura.get("proveedor") or ""
    )
    if not nom:
        return {"ok": False, "msg": "El documento no trae el nombre del proveedor."}
    rut_raw = (request.form.get("rut_proveedor") or lectura.get("rut_proveedor") or "").strip()
    ok_rut, msg_rut, rut_fmt = validar_rut_campo(rut_raw, obligatorio=True)
    if not ok_rut:
        return {"ok": False, "msg": msg_rut}

    try:
        from demo_web.services.native.compras import _proveedores_options

        maestros = _proveedores_con_rut(conn, _proveedores_options(conn))
    except Exception:
        maestros = []
    clave = _rut_clave(rut_fmt)
    por_rut = [
        p for p in maestros if clave and _rut_clave(p.get("rut") or "") == clave
    ]
    if len(por_rut) == 1:
        _usar_proveedor_en_lectura(por_rut[0]["nombre"], rut_fmt)
        return {
            "ok": True,
            "msg": f"El RUT ya pertenece a {por_rut[0]['nombre']}. Se usará ese proveedor.",
        }
    existente = sugerir_proveedor(nom, maestros, rut_fmt)
    if not existente:
        ya = _nombre_en_maestra(conn, nom)
        existente = str(ya) if ya else ""
    if existente:
        _usar_proveedor_en_lectura(existente, rut_fmt)
        return {"ok": True, "msg": f"El proveedor ya está en la base: {existente}."}

    tipo = _tipo_proveedor_lectura(str(lectura.get("tipo_compra") or ""))
    cod = generar_codigo_proveedor(conn)
    orden = conn.execute(
        "SELECT COALESCE(MAX(orden), -1) + 1 FROM maestra_proveedores"
    ).fetchone()[0]
    conn.execute(
        """INSERT INTO maestra_proveedores
           (codigo, nombre, rut, contacto, email, telefono, celular, direccion,
            tipo, activo, mail_pago, whatsapp_pago, orden, notas)
           VALUES (?, ?, ?, '', '', '', '', '', ?, 1, 0, 0, ?, '')""",
        (cod, nom, rut_fmt.strip(), tipo, orden),
    )
    conn.commit()
    try:
        demo.registrar_accion("MAESTRA PROV", f"Compra Link: {cod} — {nom}")
    except Exception:
        pass
    _usar_proveedor_en_lectura(nom, rut_fmt)
    return {
        "ok": True,
        "msg": f"Proveedor creado: {cod} — {nom}. Ya puede enviar la compra.",
    }


def validar_para_pendiente(demo, conn) -> dict | None:
    """Revisa el formulario sin imputar stock, estanque, CC ni Tesorería."""
    tipo = (request.form.get("tipo_compra") or "gastos").strip()
    if tipo not in {"gastos", "insumos", "petroleo"}:
        tipo = "gastos"
    prov = (request.form.get("proveedor") or "").strip()
    nro = (request.form.get("nro_doc") or "").strip()
    if not prov:
        return {"ok": False, "msg": "El proveedor es obligatorio."}
    try:
        from demo_web.services.native.compras import _proveedores_options

        maestros = _proveedores_con_rut(conn, _proveedores_options(conn))
    except Exception:
        maestros = []
    if not any(_norm(p.get("nombre")) == _norm(prov) for p in maestros):
        return {
            "ok": False,
            "msg": "El proveedor no está en la base. Créelo con los datos del documento antes de enviar.",
        }
    if not nro:
        return {"ok": False, "msg": "Ingrese el número de documento."}
    cliente = revisar_cliente(session.get(SESION_LECTURA) or {})
    if not cliente.get("ok") and request.form.get("confirmar_cliente") != "1":
        return {
            "ok": False,
            "msg": cliente.get("alerta") or "El cliente del documento no corresponde. Confirme si quiere seguir.",
        }
    try:
        total = float(request.form.get("monto") or request.form.get("total") or 0)
    except ValueError:
        return {"ok": False, "msg": "Total inválido."}
    if total <= 0:
        return {"ok": False, "msg": "El total debe ser mayor a cero."}
    if tipo == "insumos":
        prep = preparar_guardado(demo, conn)
        from demo_web.services.native.compras import _clear_car

        _clear_car()
        if prep and not prep.get("ok"):
            return prep
    elif tipo == "petroleo":
        try:
            litros = float(request.form.get("litros") or 0)
            monto = float(request.form.get("monto") or 0)
        except ValueError:
            return {"ok": False, "msg": "Litros o monto inválidos."}
        if monto <= 0:
            return {"ok": False, "msg": "El total debe ser mayor a cero."}
        if litros <= 0:
            return {"ok": False, "msg": "Ingrese los litros cargados al estanque."}
    else:
        from demo_web.services.tenant_scope import centros_costo

        try:
            monto = float(request.form.get("monto") or 0)
        except ValueError:
            return {"ok": False, "msg": "Monto inválido."}
        if monto <= 0:
            return {"ok": False, "msg": "El monto debe ser mayor a cero."}
        if not [c for c in centros_costo(demo) if request.form.get(f"cc_{c}") == "1"]:
            return {"ok": False, "msg": "Seleccione al menos un centro de costo."}
        if (request.form.get("imputacion") or "").strip().lower() not in {"bruto", "neto"}:
            return {"ok": False, "msg": "Elija Imputa bruto o Imputa neto."}
    migrar_tabla(conn)
    dup = conn.execute(
        """SELECT codigo FROM compras_link
           WHERE estado='pendiente' AND nro_doc=? AND proveedor=?
           ORDER BY id DESC LIMIT 1""",
        (nro, prov),
    ).fetchone()
    if dup:
        return {
            "ok": False,
            "msg": f"El documento {nro} de {prov} ya está pendiente en {dup[0]}.",
        }
    ya = conn.execute(
        """SELECT 1 FROM facturas
           WHERE nro_documento=? AND proveedor=? LIMIT 1""",
        (nro, prov),
    ).fetchone()
    if ya:
        return {"ok": False, "msg": f"El documento {nro} de {prov} ya está en Compras."}
    return None


def _destinatarios_alerta(conn) -> list[str]:
    """Administradores del tenant y el correo receptor de su servidor."""
    dest: list[str] = []
    vistos: set[str] = set()

    def _agregar(correo: str) -> None:
        correo = (correo or "").strip()
        clave = correo.lower()
        if correo and "@" in correo and clave not in vistos:
            vistos.add(clave)
            dest.append(correo)

    try:
        rows = conn.execute(
            """SELECT email FROM usuarios
               WHERE LOWER(COALESCE(rol, '')) IN ('admin', 'super_admin', 'admin_cliente')
               ORDER BY email"""
        ).fetchall()
        for row in rows:
            _agregar(str(row[0] or ""))
    except Exception:
        pass
    from demo_web.services.demo_loader import get_demo_module

    demo = get_demo_module()
    conf = None
    if hasattr(demo, "_conf_smtp_prod"):
        conf = demo._conf_smtp_prod()
    elif hasattr(demo, "_conf_smtp_demo"):
        conf = demo._conf_smtp_demo()
    _agregar(str((conf or {}).get("receptor_admin") or ""))
    return dest


def enviar_alerta(conn, registro: dict) -> bool:
    from demo_web.services.demo_loader import get_demo_module

    demo = get_demo_module()
    if not hasattr(demo, "_enviar_correo_html"):
        return False
    try:
        from erp_correo_html import html_esc, plantilla_correo_html
    except Exception:
        return False
    dest = _destinatarios_alerta(conn)
    if not dest:
        return False
    codigo = registro.get("codigo") or ""
    interior = f"""
        <p style="color:#1F2933;line-height:1.55;margin:0 0 12px;">
          Se registró una compra desde <b>Compra Link</b>. Un administrador debe
          <b>autorizarla</b> en Compras → Compra Link para imputarla.
        </p>
        <div style="background:#E8F5E9;border:1px solid #A5D6A7;border-radius:10px;padding:16px 18px;">
          <p style="margin:6px 0;"><b>Código:</b> {html_esc(codigo)}</p>
          <p style="margin:6px 0;"><b>Usuario:</b> {html_esc(registro.get('usuario', ''))}</p>
          <p style="margin:6px 0;"><b>Tipo:</b> {html_esc(registro.get('tipo_txt', ''))}</p>
          <p style="margin:6px 0;"><b>Documento:</b> {html_esc(registro.get('nro_doc', ''))}</p>
          <p style="margin:6px 0;"><b>Proveedor:</b> {html_esc(registro.get('proveedor', ''))}</p>
          <p style="margin:6px 0;"><b>Monto:</b> {html_esc(registro.get('monto_txt', ''))}</p>
          <p style="margin:6px 0;"><b>Detalle:</b> {html_esc(registro.get('resumen', ''))}</p>
        </div>
    """
    nombre = str(getattr(demo, "NOMBRE_ERP", None) or "ERP Agrícola")
    cuerpo = plantilla_correo_html(
        "vencimiento",
        f"{codigo} — Compra Link",
        interior,
        nombre_erp=nombre,
        pie="Registro vía Compra Link. Pendiente de autorización. Todavía no imputa.",
    )
    asunto = f"{nombre} | {codigo} | Compra Link | {registro.get('proveedor', '')[:30]}"
    return bool(demo._enviar_correo_html(asunto, cuerpo, dest))


def enviar_alerta_autorizacion(conn, registro: dict, usuario: str) -> bool:
    from demo_web.services.demo_loader import get_demo_module

    demo = get_demo_module()
    if not hasattr(demo, "_enviar_correo_html"):
        return False
    try:
        from erp_correo_html import html_esc, plantilla_correo_html
    except Exception:
        return False
    dest = _destinatarios_alerta(conn)
    if not dest:
        return False
    codigo = registro.get("codigo") or ""
    interior = f"""
        <p style="color:#1F2933;line-height:1.55;margin:0 0 12px;">
          Un administrador <b>autorizó</b> la compra de <b>Compra Link</b>
          y quedó imputada en Compras.
        </p>
        <div style="background:#E8F5E9;border:1px solid #A5D6A7;border-radius:10px;padding:16px 18px;">
          <p style="margin:6px 0;"><b>Código:</b> {html_esc(codigo)}</p>
          <p style="margin:6px 0;"><b>Enviada por:</b> {html_esc(registro.get('usuario', ''))}</p>
          <p style="margin:6px 0;"><b>Autorizada por:</b> {html_esc(usuario)}</p>
          <p style="margin:6px 0;"><b>Tipo:</b> {html_esc(registro.get('tipo_txt', ''))}</p>
          <p style="margin:6px 0;"><b>Documento:</b> {html_esc(registro.get('nro_doc', ''))}</p>
          <p style="margin:6px 0;"><b>Proveedor:</b> {html_esc(registro.get('proveedor', ''))}</p>
          <p style="margin:6px 0;"><b>Monto:</b> {html_esc(registro.get('monto_txt', ''))}</p>
          <p style="margin:6px 0;"><b>Detalle:</b> {html_esc(registro.get('resumen', ''))}</p>
        </div>
    """
    nombre = str(getattr(demo, "NOMBRE_ERP", None) or "ERP Agrícola")
    cuerpo = plantilla_correo_html(
        "vencimiento",
        f"{codigo} — Compra Link autorizada",
        interior,
        nombre_erp=nombre,
        pie="Compra Link autorizada e imputada en Compras.",
    )
    asunto = f"{nombre} | {codigo} autorizado | Compra Link | {registro.get('proveedor', '')[:30]}"
    return bool(demo._enviar_correo_html(asunto, cuerpo, dest))


def registrar_pendiente(demo, conn) -> dict:
    if demo.es_solo_lectura():
        return {"ok": False, "msg": "Modo solo lectura: no puede guardar compras."}
    error = validar_para_pendiente(demo, conn)
    if error:
        return error
    tipo = (request.form.get("tipo_compra") or "gastos").strip()
    if tipo not in {"gastos", "insumos", "petroleo"}:
        tipo = "gastos"
    usuario = (session.get("email") or "").strip() or "usuario"
    fh = demo.hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    nro = (request.form.get("nro_doc") or "").strip()
    prov = (request.form.get("proveedor") or "").strip()
    monto = _monto_formulario(tipo)
    try:
        litros = float(request.form.get("litros") or 0)
    except ValueError:
        litros = 0.0
    resumen = _resumen_formulario(demo, tipo)
    payload = json.dumps(_payload_formulario(tipo), ensure_ascii=False)
    migrar_tabla(conn)
    conn.execute("BEGIN IMMEDIATE")
    codigo = _siguiente_codigo(conn)
    conn.execute(
        """INSERT INTO compras_link
           (codigo, creado_en, usuario, estado, tipo_compra, nro_doc, proveedor,
            monto, litros, concepto, razon_social, resumen, payload)
           VALUES (?,?,?,'pendiente',?,?,?,?,?,?,?,?,?)""",
        (
            codigo,
            fh,
            usuario,
            tipo,
            nro,
            prov,
            monto,
            litros,
            (request.form.get("concepto") or "").strip(),
            (request.form.get("razon_social") or "").strip(),
            resumen,
            payload,
        ),
    )
    conn.commit()
    tipo_txt = {"gastos": "Gastos varios", "insumos": "Insumos bodega", "petroleo": "Petróleo"}[tipo]
    monto_txt = demo.f_decimal(monto) if hasattr(demo, "f_decimal") else str(monto)
    registro = {
        "codigo": codigo,
        "usuario": usuario,
        "tipo_txt": tipo_txt,
        "nro_doc": nro,
        "proveedor": prov,
        "monto_txt": monto_txt,
        "resumen": resumen,
    }
    mail_ok = enviar_alerta(conn, registro)
    try:
        det = f"Link | {codigo} | {tipo_txt} | {nro} | {prov}" + (
            " | mail OK" if mail_ok else ""
        )
        conn.execute(
            "INSERT INTO bitacora (usuario, accion, detalle, fecha_hora) VALUES (?,?,?,?)",
            (usuario, "COMPRA LINK", det, fh),
        )
        conn.commit()
    except Exception:
        pass
    limpiar_lectura()
    aviso = f"{codigo} quedó pendiente. Un administrador debe autorizarla en Compras → Compra Link."
    if mail_ok:
        aviso += " Se avisó al administrador."
    return {"ok": True, "msg": aviso, "codigo": codigo, "mail_ok": mail_ok}


def listar_registros(conn, limite: int = 40) -> list[dict]:
    migrar_tabla(conn)
    rows = conn.execute(
        """SELECT codigo, creado_en, usuario, estado, tipo_compra, nro_doc, proveedor,
                  monto, litros, concepto, razon_social, resumen,
                  autorizado_por, rechazado_por, rechazo_motivo
           FROM compras_link
           ORDER BY CASE estado WHEN 'pendiente' THEN 0 ELSE 1 END, id DESC
           LIMIT ?""",
        (limite,),
    ).fetchall()
    tipos = {"gastos": "Gastos varios", "insumos": "Insumos bodega", "petroleo": "Petróleo"}
    out = []
    for r in rows:
        estado = str(r[3] or "pendiente")
        out.append(
            {
                "codigo": r[0],
                "creado_en": r[1] or "",
                "usuario": r[2] or "",
                "estado": estado,
                "pendiente": estado == "pendiente",
                "rechazado": estado == "rechazado",
                "autorizado": estado == "autorizado",
                "tipo_compra": r[4] or "",
                "tipo_txt": tipos.get(r[4] or "", r[4] or ""),
                "nro_doc": r[5] or "",
                "proveedor": r[6] or "",
                "monto": r[7] or 0,
                "litros": r[8] or 0,
                "concepto": r[9] or "",
                "razon_social": r[10] or "",
                "resumen": r[11] or "",
                "autorizado_por": r[12] or "",
                "rechazado_por": r[13] or "",
                "rechazo_motivo": r[14] or "",
            }
        )
    return out


def contar_pendientes(conn) -> int:
    migrar_tabla(conn)
    row = conn.execute(
        "SELECT COUNT(*) FROM compras_link WHERE estado='pendiente'"
    ).fetchone()
    return int(row[0] or 0) if row else 0


def _factura_imputada(conn, nro: str, proveedor: str) -> int | None:
    nro = (nro or "").strip()
    proveedor = (proveedor or "").strip()
    if not nro or not proveedor:
        return None
    row = conn.execute(
        """SELECT id FROM facturas
           WHERE TRIM(COALESCE(nro_documento, '')) = ?
             AND TRIM(COALESCE(proveedor, '')) = ?
             AND IFNULL(nro_documento, '') NOT LIKE '%_P'
           ORDER BY id DESC LIMIT 1""",
        (nro, proveedor),
    ).fetchone()
    return int(row[0]) if row else None


def origenes_compra_link(conn) -> dict:
    """Facturas imputadas desde Compra Link y el usuario que las envió."""
    migrar_tabla(conn)
    por_id: dict[int, str] = {}
    por_doc: dict[tuple[str, str], str] = {}
    rows = conn.execute(
        """SELECT factura_id, nro_doc, proveedor, usuario
           FROM compras_link
           WHERE estado='autorizado'"""
    ).fetchall()
    for factura_id, nro, proveedor, usuario in rows:
        quien = str(usuario or "").strip()
        if factura_id:
            por_id[int(factura_id)] = quien
        clave = (str(nro or "").strip(), str(proveedor or "").strip().lower())
        if clave[0] and clave[1]:
            por_doc[clave] = quien
    return {"por_id": por_id, "por_doc": por_doc}


def usuario_compra_link(origenes: dict, factura_id: int, nro: str, proveedor: str) -> str | None:
    por_id = origenes.get("por_id") or {}
    if int(factura_id or 0) in por_id:
        return str(por_id[int(factura_id)] or "")
    clave = ((nro or "").strip(), (proveedor or "").strip().lower())
    por_doc = origenes.get("por_doc") or {}
    if clave[0] and clave in por_doc:
        return str(por_doc[clave] or "")
    return None


def imputar_formulario(demo, conn, payload: list) -> dict:
    from flask import current_app
    from werkzeug.datastructures import MultiDict

    from demo_web.services.native import compras as compras_mod

    pares = [(str(k), str(v)) for k, v in payload]
    tipo_payload = ""
    for clave, valor in pares:
        if clave == "tipo_compra":
            tipo_payload = valor.strip()
    if tipo_payload == "insumos":
        pares = [(k, v) for k, v in pares if k != "tipo_gasto"]
        pares.append(("tipo_gasto", "Agroquímicos"))
    data = MultiDict(pares)
    previa = {clave: session.get(clave) for clave in list(session.keys())}
    with current_app.test_request_context("/", method="POST", data=data):
        for clave, valor in previa.items():
            session[clave] = valor
        session.modified = True
        tipo = (data.get("tipo_compra") or "gastos").strip()
        if tipo == "insumos":
            prep = preparar_guardado(demo, conn)
            if prep and not prep.get("ok"):
                return prep
            return compras_mod._post_save_agro(demo, conn)
        if tipo == "petroleo":
            return compras_mod._post_save_petroleo(demo, conn)
        return compras_mod._post_save_gastos(demo, conn)


def autorizar_registro(demo, conn, codigo: str, usuario: str) -> dict:
    if not demo.es_admin() or demo.es_solo_lectura():
        return {"ok": False, "msg": "Solo el administrador puede autorizar."}
    codigo = (codigo or "").strip()
    usuario = (usuario or "").strip() or "admin"
    if not codigo:
        return {"ok": False, "msg": "Código inválido."}
    migrar_tabla(conn)
    row = conn.execute(
        "SELECT estado, payload, nro_doc, proveedor FROM compras_link WHERE codigo=?",
        (codigo,),
    ).fetchone()
    if not row:
        return {"ok": False, "msg": f"No se encontró {codigo}."}
    estado = str(row[0] or "pendiente")
    if estado == "autorizado":
        return {"ok": False, "msg": f"{codigo} ya está autorizado."}
    if estado == "rechazado":
        return {"ok": False, "msg": f"{codigo} está rechazado."}
    if estado != "pendiente":
        return {"ok": False, "msg": f"{codigo} no está pendiente."}
    try:
        payload = json.loads(row[1] or "[]")
    except json.JSONDecodeError:
        return {"ok": False, "msg": f"{codigo} no tiene datos para imputar."}
    fh = demo.hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """UPDATE compras_link SET estado='autorizando'
           WHERE codigo=? AND estado='pendiente'""",
        (codigo,),
    )
    conn.commit()
    if cur.rowcount != 1:
        return {"ok": False, "msg": f"{codigo} ya no está pendiente."}
    try:
        result = imputar_formulario(demo, conn, payload)
    except Exception as exc:
        conn.execute(
            "UPDATE compras_link SET estado='pendiente' WHERE codigo=? AND estado='autorizando'",
            (codigo,),
        )
        conn.commit()
        return {"ok": False, "msg": f"No se pudo autorizar {codigo}: {exc}"}
    if not result or not result.get("ok"):
        conn.execute(
            "UPDATE compras_link SET estado='pendiente' WHERE codigo=? AND estado='autorizando'",
            (codigo,),
        )
        conn.commit()
        return result or {"ok": False, "msg": f"No se pudo imputar {codigo}."}
    factura_id = _factura_imputada(conn, str(row[2] or ""), str(row[3] or ""))
    conn.execute(
        """UPDATE compras_link
           SET estado='autorizado', autorizado_por=?, autorizado_en=?, factura_id=?
           WHERE codigo=?""",
        (usuario, fh, factura_id, codigo),
    )
    conn.commit()
    tipos = {"gastos": "Gastos varios", "insumos": "Insumos bodega", "petroleo": "Petróleo"}
    fila = conn.execute(
        """SELECT usuario, tipo_compra, nro_doc, proveedor, monto, resumen
           FROM compras_link WHERE codigo=?""",
        (codigo,),
    ).fetchone()
    monto = float(fila[4] or 0) if fila else 0
    registro = {
        "codigo": codigo,
        "usuario": (fila[0] if fila else "") or "",
        "tipo_txt": tipos.get((fila[1] if fila else "") or "", (fila[1] if fila else "") or ""),
        "nro_doc": (fila[2] if fila else "") or "",
        "proveedor": (fila[3] if fila else "") or "",
        "monto_txt": demo.f_decimal(monto) if hasattr(demo, "f_decimal") else str(monto),
        "resumen": (fila[5] if fila else "") or "",
    }
    mail_ok = enviar_alerta_autorizacion(conn, registro, usuario)
    try:
        det = codigo + (" | mail OK" if mail_ok else "")
        conn.execute(
            "INSERT INTO bitacora (usuario, accion, detalle, fecha_hora) VALUES (?,?,?,?)",
            (usuario, "COMPRA LINK AUTORIZAR", det, fh),
        )
        conn.commit()
    except Exception:
        pass
    aviso = f"{codigo} autorizado. {result.get('msg') or 'Compra imputada.'}"
    if mail_ok:
        aviso += " Se envió el correo de autorización."
    return {"ok": True, "msg": aviso, "mail_ok": mail_ok}


def rechazar_registro(demo, conn, codigo: str, usuario: str, motivo: str = "") -> dict:
    if not demo.es_admin() or demo.es_solo_lectura():
        return {"ok": False, "msg": "Solo el administrador puede rechazar."}
    codigo = (codigo or "").strip()
    usuario = (usuario or "").strip() or "admin"
    motivo = (motivo or "").strip()[:200]
    if not codigo:
        return {"ok": False, "msg": "Código inválido."}
    migrar_tabla(conn)
    row = conn.execute(
        "SELECT estado FROM compras_link WHERE codigo=?",
        (codigo,),
    ).fetchone()
    if not row:
        return {"ok": False, "msg": f"No se encontró {codigo}."}
    estado = str(row[0] or "pendiente")
    if estado == "autorizado":
        return {"ok": False, "msg": f"{codigo} ya está autorizado."}
    if estado == "rechazado":
        return {"ok": False, "msg": f"{codigo} ya está rechazado."}
    if estado != "pendiente":
        return {"ok": False, "msg": f"{codigo} no está pendiente."}
    fh = demo.hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """UPDATE compras_link
           SET estado='rechazado', rechazado_por=?, rechazado_en=?, rechazo_motivo=?
           WHERE codigo=? AND estado='pendiente'""",
        (usuario, fh, motivo, codigo),
    )
    conn.commit()
    try:
        conn.execute(
            "INSERT INTO bitacora (usuario, accion, detalle, fecha_hora) VALUES (?,?,?,?)",
            (usuario, "COMPRA LINK RECHAZAR", codigo, fh),
        )
        conn.commit()
    except Exception:
        pass
    return {"ok": True, "msg": f"{codigo} rechazado. No se imputó la compra."}
