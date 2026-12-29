"""Arma una cotización Comercial con Gemini.

El pedido puede venir en texto y hasta en 5 documentos: planos, PDF o fotos.
La IA los revisa para sacar superficies, m2 y cantidades. La propuesta
queda en el formulario de Nueva cotización para revisarla y guardarla.
No aprueba, no crea cuenta por cobrar y no mueve bodega.
La clave es la misma de Administración → API.
"""
from __future__ import annotations

import base64
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from flask import flash, redirect, render_template, request, session, url_for

from rmweb import core
from rmweb.compra_link import clave_gemini

SESION_BORRADOR = "cotizacion_ia_borrador"
MODELOS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.5-flash",
)
MAX_ARCHIVO = 8 * 1024 * 1024
MAX_ARCHIVOS = 5
MAX_TOTAL_ARCHIVOS = 24 * 1024 * 1024
MAX_TEXTO = 12000
TIPOS_VENTA = ("servicio", "producto", "arriendo")
MODELOS_CON_DOCUMENTOS = MODELOS

PROMPT = """Armas una cotización para un ERP comercial chileno.
Responde solo con un JSON, sin texto alrededor.

Usa el pedido escrito y todos los documentos adjuntos: planos, croquis, PDF, fotos o especificaciones.
Revisa cada documento antes de armar los ítems.
Si hay un plano o una lámina con cotas, lee las medidas y calcula las superficies en m2 y los metros lineales.
No cotices una partida de superficie como global con cantidad 1 si el plano permite obtener los m2.
En cada ítem, cantidad es la superficie o la cantidad a cotizar y unidad es m2, ml, m3, un u otra unidad real.
En obs deja la cuenta: recinto, cotas usadas y resultado. Ejemplo: Living 4,20 x 5,10 = 21,42 m2.
Si una medida no está escrita y no se puede leer en el plano, no la inventes: deja cantidad en null y explícalo en dudas.
Si el plano y el pedido no coinciden, usa el plano para las cantidades y anota la diferencia en dudas.
No inventes precios. Si el pedido o el documento no trae un precio, deja precio_unitario en null.
Si el usuario pide precios publicados en sodimac.cl, no inventes esos precios: deja precio_unitario en null y lista cada material nuevo en materiales_sodimac. No pongas ahí retiros, mano de obra ni camiones.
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
  "superficies": [
    {
      "recinto": "",
      "m2": null,
      "detalle": ""
    }
  ],
  "notas": "",
  "dudas": "",
  "materiales_sodimac": [
    {
      "busqueda": ""
    }
  ]
}

titulo es el nombre corto para la barra del PDF.
proyecto es la obra o el lugar.
asunto resume el pedido en una línea.
cliente es el nombre del cliente si aparece. Si no aparece, déjalo vacío.
superficies resume cada recinto o paño leído en los documentos, con sus m2. Si no hay planos ni medidas, deja la lista vacía.
notas son las condiciones comerciales del pedido: validez, alcance, garantía y forma de pago. Si el pedido no trae condiciones, deja notas vacío.
dudas anota lo que no quedó claro, incluidas las medidas que no se pudieron leer. Si todo está claro, déjalo vacío.
materiales_sodimac lleva una búsqueda corta por cada material nuevo cuando el usuario pide precios de sodimac.cl. Si no pidió Sodimac, deja la lista vacía.
"""

PROMPT_CONSULTA = """Respondes una pregunta sobre una cotización ya armada.
Responde solo con un JSON, sin texto alrededor.

No cambies ítems, cantidades, unidades ni precios.
Usa solo los datos de la cotización entregada.
Si la pregunta nombra un ítem, identifícalo. 1.6 significa el ítem 6 cuando no existe un ítem llamado 1.6.
Explica el precio unitario con la cuenta que está en obs: producto, precio publicado, unidad de venta y división.
Si esa cuenta no está en la cotización, dilo. No inventes un precio ni una cuenta.
Responde en español, en un párrafo claro.

JSON:
{
  "respuesta": ""
}
"""

PROMPT_SODIMAC = """Actualizas una cotización con precios publicados en sodimac.cl.
Responde solo con un JSON, sin texto alrededor.

Usa solo los precios de la lista entregada. No inventes precios ni uses precios de memoria.
Conserva los ítems, cantidades, unidades, título, cliente y notas que el usuario no pidió cambiar.
Si el usuario ya dio un precio de mano de obra, retiro, camión u otro servicio, consérvalo.
Para cada material, elige el producto de la lista que corresponde a lo pedido.
precio_unitario es el precio por la unidad del ítem.
Si el ítem está en m2 y Sodimac vende por plancha, rollo, galón u otra unidad, convierte con las medidas o el rendimiento escrito en el nombre del producto. Deja en obs el producto, el precio publicado, la unidad de venta y la cuenta.
Si no puedes convertir sin inventar un rendimiento, usa el precio publicado y la unidad de venta de Sodimac, y explícalo en obs.
Si un material no está en la lista, deja precio_unitario en null y dilo en dudas.
Los montos van en pesos chilenos, sin puntos de miles y sin signo $.
No calcules gastos generales, utilidad ni IVA.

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
  "superficies": [
    {
      "recinto": "",
      "m2": null,
      "detalle": ""
    }
  ],
  "notas": "",
  "dudas": ""
}
"""

SODIMAC_BUSQUEDA = "https://www.sodimac.cl/sodimac-cl/search?Ntt="
MAX_BUSQUEDAS_SODIMAC = 8
MAX_RESULTADOS_SODIMAC = 4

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
    if (blob.startswith(b"RIFF") and blob[8:12] == b"WEBP") or mime == "image/webp" or nombre.endswith(".webp"):
        return "image/webp"
    if blob.startswith(b"\xff\xd8") or mime in {"image/jpeg", "image/jpg"} or nombre.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    return ""


def _pide_sodimac(*textos: str) -> bool:
    return "SODIMAC" in _plano(" ".join(str(texto or "") for texto in textos))


def _es_consulta(pedido: str) -> bool:
    """True si el usuario pregunta y no pide cambiar la cotización."""
    texto = (pedido or "").strip()
    if not texto:
        return False
    plano = _plano(texto)
    cambios = (
        "CAMBIA",
        "ACTUALIZA",
        "AGREGA",
        "QUITA",
        "ELIMINA",
        "IMPUTA",
        "BUSCA PRECIO",
        "APLICA",
    )
    pregunta = "?" in texto or plano.startswith(
        ("COMO ", "POR QUE ", "PORQUE ", "CUAL ", "DONDE ", "EXPLICA", "EXPLICAME", "DE DONDE ")
    ) or "COMO LLEG" in plano or "DE DONDE SALE" in plano
    if not pregunta:
        return False
    if any(cambio in plano for cambio in cambios) and not plano.startswith(
        ("COMO", "POR QUE", "PORQUE", "CUAL", "DONDE", "EXPLICA")
    ):
        return False
    return True


def _numero_item_consulta(pedido: str, total: int) -> int | None:
    texto = pedido or ""
    hallado = re.search(r"\b(\d+)\.(\d+)\b", texto)
    if hallado:
        n = int(hallado.group(2))
        if 1 <= n <= total:
            return n
    hallado = re.search(r"\bITEM\s+(\d+)\b", _plano(texto))
    if hallado:
        n = int(hallado.group(1))
        if 1 <= n <= total:
            return n
    return None


def _respuesta_desde_item(previo: dict, pedido: str) -> str:
    items = [item for item in (previo.get("items") or []) if isinstance(item, dict)]
    n = _numero_item_consulta(pedido, len(items))
    if not n:
        return ""
    item = items[n - 1]
    desc = str(item.get("descripcion") or "").strip()
    unidad = str(item.get("unidad") or "").strip()
    precio = item.get("precio_unitario")
    obs = str(item.get("obs") or "").strip()
    partes = [f"Ítem {n}: {desc}."]
    if precio not in (None, ""):
        partes.append(f"Precio unitario {precio} por {unidad or 'unidad'}.")
    if obs:
        partes.append(obs)
    else:
        partes.append("En la cotización no quedó anotada la cuenta de ese precio.")
    return " ".join(partes)


def _responder_consulta(clave: str, previo: dict, pedido: str) -> str:
    items = []
    for indice, item in enumerate(previo.get("items") or [], 1):
        if not isinstance(item, dict):
            continue
        items.append(
            {
                "item": indice,
                "descripcion": item.get("descripcion"),
                "unidad": item.get("unidad"),
                "cantidad": item.get("cantidad"),
                "precio_unitario": item.get("precio_unitario"),
                "obs": item.get("obs"),
            }
        )
    pedido_modelo = (
        "Cotización actual:\n"
        + json.dumps(
            {
                "titulo": previo.get("titulo"),
                "items": items,
                "aviso": previo.get("aviso"),
            },
            ensure_ascii=False,
        )
        + "\n\nPregunta:\n"
        + pedido
    )
    try:
        crudo = _llamar_gemini(clave, pedido_modelo, [], prompt=PROMPT_CONSULTA)
        respuesta = str(crudo.get("respuesta") or "").strip()
    except Exception:
        respuesta = ""
    if respuesta and not _plano(respuesta).startswith("ACTUALICE"):
        return respuesta
    respaldo = _respuesta_desde_item(previo, pedido)
    if respaldo:
        return respaldo
    raise RuntimeError("No se pudo responder la consulta. El texto se conservó: vuelva a enviarla.")


def _precio_publicado(producto: dict) -> tuple[float | None, str]:
    elegido = None
    for raw in producto.get("prices") or []:
        if not isinstance(raw, dict):
            continue
        tipo = str(raw.get("type") or "").upper()
        if elegido is None or tipo == "NORMAL":
            elegido = raw
            if tipo == "NORMAL":
                break
    if not elegido:
        return None, ""
    valor = elegido.get("priceWithoutFormatting")
    if valor is None:
        valor = _num(elegido.get("price"))
    try:
        precio = float(valor)
    except (TypeError, ValueError):
        return None, ""
    if precio <= 0:
        return None, ""
    return precio, str(elegido.get("unit") or "").strip()


def _buscar_sodimac(consulta: str) -> list[dict]:
    consulta = " ".join((consulta or "").split())
    if not consulta:
        return []
    req = urllib.request.Request(
        SODIMAC_BUSQUEDA + urllib.parse.quote(consulta),
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            "Accept": "text/html",
            "Accept-Language": "es-CL,es;q=0.9",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        html = resp.read().decode("utf-8", "replace")
    marca = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html)
    if not marca:
        return []
    data = json.loads(marca.group(1))
    resultados = (
        ((((data.get("props") or {}).get("pageProps") or {}).get("searchProps") or {}).get("searchData") or {}).get("results")
        or []
    )
    hallados = []
    for raw in resultados:
        if not isinstance(raw, dict):
            continue
        precio, unidad = _precio_publicado(raw)
        nombre = str(raw.get("displayName") or "").strip()
        if not nombre or precio is None:
            continue
        hallados.append(
            {
                "nombre": nombre,
                "marca": str(raw.get("brand") or "").strip(),
                "precio": int(round(precio)),
                "unidad": unidad or "un",
                "sku": str(raw.get("skuId") or raw.get("productId") or "").strip(),
            }
        )
        if len(hallados) >= MAX_RESULTADOS_SODIMAC:
            break
    return hallados


def _consultas_sodimac(crudo: dict) -> list[str]:
    consultas = []
    for raw in crudo.get("materiales_sodimac") or []:
        if isinstance(raw, dict):
            texto = str(raw.get("busqueda") or raw.get("nombre") or "").strip()
        else:
            texto = str(raw or "").strip()
        if texto:
            consultas.append(texto)
    if not consultas:
        for raw in crudo.get("items") or []:
            if not isinstance(raw, dict):
                continue
            desc = str(raw.get("descripcion") or "").strip()
            plano = _plano(desc)
            if not desc:
                continue
            if (
                plano.startswith("RETIRO")
                or "MANO DE OBRA" in plano
                or "ESCOMBRO" in plano
                or "CAMION" in plano
            ):
                continue
            consultas.append(desc)
    vistas = set()
    unicas = []
    for consulta in consultas:
        clave = _plano(consulta)
        if not clave or clave in vistas:
            continue
        vistas.add(clave)
        unicas.append(consulta[:90])
        if len(unicas) >= MAX_BUSQUEDAS_SODIMAC:
            break
    return unicas


def _aplicar_precios_sodimac(clave: str, crudo: dict, pedido: str) -> dict:
    consultas = _consultas_sodimac(crudo)
    hallados = []
    for consulta in consultas:
        try:
            productos = _buscar_sodimac(consulta)
        except Exception:
            productos = []
        hallados.append({"busqueda": consulta, "productos": productos})
    if not any(bloque["productos"] for bloque in hallados):
        dudas = str(crudo.get("dudas") or "").strip()
        extra = "No se pudieron leer precios publicados en sodimac.cl."
        crudo["dudas"] = (dudas + " " + extra).strip()
        return crudo
    pedido_precios = "\n\n".join(
        [
            "Cotización actual:\n"
            + json.dumps(
                {
                    "tipo_venta": crudo.get("tipo_venta"),
                    "titulo": crudo.get("titulo"),
                    "proyecto": crudo.get("proyecto"),
                    "asunto": crudo.get("asunto"),
                    "cliente": crudo.get("cliente"),
                    "validez_dias": crudo.get("validez_dias"),
                    "items": crudo.get("items") or [],
                    "superficies": crudo.get("superficies") or [],
                    "notas": crudo.get("notas"),
                    "dudas": crudo.get("dudas"),
                },
                ensure_ascii=False,
            ),
            "Pedido:\n" + pedido,
            "Precios publicados hoy en sodimac.cl:\n" + json.dumps(hallados, ensure_ascii=False),
            "Devuelve la cotización completa. Imputa el precio unitario de cada material con esa lista.",
        ]
    )
    actualizado = _llamar_gemini(clave, pedido_precios, [], prompt=PROMPT_SODIMAC)
    if not isinstance(actualizado, dict) or not actualizado.get("items"):
        dudas = str(crudo.get("dudas") or "").strip()
        extra = "Se leyeron precios de sodimac.cl, pero no se pudieron imputar."
        crudo["dudas"] = (dudas + " " + extra).strip()
        return crudo
    return actualizado


def _llamar_gemini(
    clave: str,
    pedido: str,
    archivos: list[tuple[str, str, bytes]] | None = None,
    prompt: str | None = None,
) -> dict:
    archivos = archivos or []
    if GEMINI_READER is not None:
        return GEMINI_READER(clave, pedido, archivos)
    partes = [{"text": prompt or PROMPT}]
    if pedido:
        partes.append({"text": "Pedido:\n" + pedido})
    for indice, (nombre, mime, blob) in enumerate(archivos, 1):
        partes.append({"text": f"Documento {indice}: {nombre or 'sin nombre'}"})
        partes.append(
            {
                "inline_data": {
                    "mime_type": mime or "application/pdf",
                    "data": base64.b64encode(blob).decode("ascii"),
                }
            }
        )
    cuerpo = json.dumps({"contents": [{"parts": partes}]}).encode("utf-8")
    ultimo = "Gemini no respondió."
    modelos = MODELOS_CON_DOCUMENTOS if archivos else MODELOS
    espera = 40 if archivos else 30
    inicio = time.time()
    ocupado = False
    for modelo in modelos:
        for intento in range(2):
            if time.time() - inicio > 100:
                break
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
                with urllib.request.urlopen(req, timeout=espera) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    ultimo = "El modelo de Gemini no está disponible."
                    break
                if exc.code in {429, 500, 503}:
                    ocupado = True
                    ultimo = "Gemini está ocupado en este momento. El texto se conservó: vuelva a armar la cotización."
                    if intento == 0:
                        time.sleep(1.5)
                        continue
                    break
                ultimo = f"Gemini rechazó el pedido ({exc.code})."
                break
            except Exception:
                ultimo = "No se pudo conectar con Gemini."
                if intento == 0:
                    time.sleep(1)
                    continue
                break
            partes_resp = (
                (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts"))
                or []
            )
            texto = "".join(str(p.get("text") or "") for p in partes_resp)
            if not texto.strip():
                ultimo = "Gemini no devolvió la cotización."
                break
            return _json_desde_texto(texto)
        if time.time() - inicio > 100:
            break
    if ocupado:
        raise RuntimeError("Gemini está ocupado en este momento. El texto se conservó: vuelva a armar la cotización.")
    raise RuntimeError(ultimo)


def _archivos_del_pedido() -> tuple[list[tuple[str, str, bytes]], str]:
    recibidos = []
    for campo in ("archivos", "archivo"):
        for archivo in request.files.getlist(campo):
            if archivo and archivo.filename:
                recibidos.append(archivo)
    if len(recibidos) > MAX_ARCHIVOS:
        return [], f"Puede subir hasta {MAX_ARCHIVOS} documentos."
    leidos = []
    total = 0
    for archivo in recibidos:
        blob = archivo.read()
        nombre = archivo.filename or "documento"
        if not blob:
            return [], f"El archivo {nombre} llegó vacío."
        if len(blob) > MAX_ARCHIVO:
            return [], f"{nombre} pesa más de 8 MB."
        total += len(blob)
        if total > MAX_TOTAL_ARCHIVOS:
            return [], "Los documentos juntos pesan más de 24 MB."
        mime = _mime_archivo(blob, nombre, archivo.mimetype or "")
        if not mime:
            return [], f"{nombre} no se puede revisar. Use PDF, JPG, PNG o WEBP."
        leidos.append((nombre, mime, blob))
    return leidos, ""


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
        cantidad_faltante = cantidad is None or cantidad <= 0
        if cantidad_faltante:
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
        if cantidad_faltante and "Revisar cantidad" not in obs:
            obs = (obs + " · " if obs else "") + "Revisar cantidad"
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
    superficies = []
    for raw in data.get("superficies") or []:
        if not isinstance(raw, dict):
            continue
        recinto = str(raw.get("recinto") or "").strip()
        m2 = _num(raw.get("m2"))
        detalle = str(raw.get("detalle") or "").strip()
        if not recinto and m2 is None:
            continue
        texto = recinto or "Superficie"
        if m2 is not None:
            texto += f": {m2:.2f} m2".replace(".", ",")
        if detalle:
            texto += f" ({detalle})"
        superficies.append(texto)
    if superficies:
        avisos.append("Superficies leídas: " + "; ".join(superficies) + ".")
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
    archivos_nuevos, error_archivos = _archivos_del_pedido()
    if error_archivos:
        return {"ok": False, "msg": error_archivos}
    previo = tomar_borrador(db)
    documentos_previos = _leer_documentos(db) if previo else []
    if len(documentos_previos) + len(archivos_nuevos) > MAX_ARCHIVOS:
        return {"ok": False, "msg": f"Puede subir hasta {MAX_ARCHIVOS} documentos."}
    archivos = documentos_previos + archivos_nuevos
    if previo:
        if not pedido and not archivos_nuevos:
            return {"ok": False, "msg": "Escriba qué quiere corregir o adjunte otro documento."}
    elif not pedido and not archivos:
        return {"ok": False, "msg": "Escriba el pedido o adjunte hasta 5 documentos."}
    if previo and pedido and not archivos_nuevos and _es_consulta(pedido):
        try:
            respuesta = _responder_consulta(clave, previo, pedido)
        except Exception as exc:
            return {"ok": False, "msg": str(exc) or "No se pudo responder la consulta."}
        data = dict(previo)
        mensajes = list(data.get("mensajes") or [])
        mensajes.append({"rol": "usuario", "texto": pedido, "documentos": []})
        mensajes.append({"rol": "ia", "texto": respuesta, "documentos": []})
        data["mensajes"] = mensajes[-20:]
        data["texto_pendiente"] = ""
        guardar_borrador(data, db)
        return {"ok": True, "msg": "", "consulta": True}
    try:
        cliente_elegido = int(request.form.get("cliente_id") or 0) or None
    except (TypeError, ValueError):
        cliente_elegido = None
    if cliente_elegido is None and previo and previo.get("cliente_elegido"):
        try:
            cliente_elegido = int(previo.get("cliente_elegido")) or None
        except (TypeError, ValueError):
            cliente_elegido = None
    tipo_pedido = (request.form.get("tipo_venta") or "").strip().lower()
    if tipo_pedido not in TIPOS_VENTA and previo:
        tipo_pedido = str(previo.get("tipo_pedido") or previo.get("tipo_venta") or "").strip().lower()
    catalogo = _catalogo(db)
    partes_pedido = []
    if previo:
        partes_pedido.append(
            "Esta es la cotización que ya armaste. El usuario quiere seguir conversando y corregirla."
        )
        partes_pedido.append(
            "Cotización actual:\n"
            + json.dumps(
                {
                    "tipo_venta": previo.get("tipo_venta"),
                    "titulo": previo.get("titulo"),
                    "proyecto": previo.get("proyecto"),
                    "asunto": previo.get("asunto"),
                    "cliente": previo.get("cliente_nombre"),
                    "validez_dias": previo.get("validez_dias"),
                    "items": previo.get("items") or [],
                    "notas": previo.get("notas"),
                },
                ensure_ascii=False,
            )
        )
        if previo.get("pedido"):
            partes_pedido.append("Pedido original:\n" + str(previo.get("pedido")))
        partes_pedido.append(
            "Ajuste pedido ahora:\n" + (pedido or "Revise los documentos nuevos y actualice la cotización.")
        )
        partes_pedido.append(
            "Devuelve la cotización completa. Conserva lo que el usuario no pidió cambiar."
        )
    elif pedido:
        partes_pedido.append(pedido)
    if catalogo:
        nombres = ", ".join(
            f"{p['nombre']} ({p['unidad']}, ${int(float(p['precio'] or 0))})"
            for p in catalogo[:80]
        )
        partes_pedido.append("Catálogo de la empresa:\n" + nombres)
    textos_sodimac = [pedido, str((previo or {}).get("pedido") or "")]
    for mensaje in (previo or {}).get("mensajes") or []:
        if isinstance(mensaje, dict):
            textos_sodimac.append(str(mensaje.get("texto") or ""))
    pide_sodimac = _pide_sodimac(*textos_sodimac)
    if pide_sodimac:
        partes_pedido.append(
            "El usuario pidió precios publicados en sodimac.cl. "
            "No inventes esos precios: deja precio_unitario en null. "
            "En materiales_sodimac lista cada material nuevo con una búsqueda corta para sodimac.cl. "
            "No incluyas retiros, mano de obra ni camiones."
        )
    pedido_modelo = "\n\n".join(partes_pedido).strip()
    try:
        crudo = _llamar_gemini(clave, pedido_modelo, archivos)
        if pide_sodimac:
            crudo = _aplicar_precios_sodimac(clave, crudo, pedido_modelo)
    except Exception as exc:
        return {"ok": False, "msg": str(exc) or "No se pudo armar la cotización."}
    if tipo_pedido in TIPOS_VENTA:
        crudo["tipo_venta"] = tipo_pedido
    condiciones = getattr(core, "CONDICIONES_COTIZACION_DEFECTO", "") or ""
    propuesta = normalizar_propuesta(crudo, catalogo, condiciones)
    propuesta["cliente_id"] = _cliente_id(db, propuesta.get("cliente_nombre") or "", cliente_elegido)
    if not propuesta["items"]:
        return {"ok": False, "msg": "La IA no encontró ítems para cotizar. Precise el pedido."}
    mensajes = list((previo or {}).get("mensajes") or [])
    mensajes.append(
        {
            "rol": "usuario",
            "texto": pedido or "Adjunté documentos para armar la cotización.",
            "documentos": [nombre for nombre, _mime, _blob in archivos_nuevos],
        }
    )
    mensajes.append({"rol": "ia", "texto": _resumen_ia(propuesta), "documentos": []})
    propuesta["pedido"] = str((previo or {}).get("pedido") or pedido)
    propuesta["mensajes"] = mensajes[-20:]
    propuesta["documentos"] = [nombre for nombre, _mime, _blob in archivos]
    propuesta["cliente_elegido"] = cliente_elegido
    propuesta["tipo_pedido"] = tipo_pedido if tipo_pedido in TIPOS_VENTA else ""
    if previo:
        propuesta = _conservar_conversacion(propuesta, previo)
        propuesta["mensajes"] = mensajes[-20:]
        propuesta["documentos"] = [nombre for nombre, _mime, _blob in archivos]
    _guardar_documentos(db, archivos)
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
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS cotizacion_ia_documento (
            usuario TEXT NOT NULL,
            orden INTEGER NOT NULL,
            nombre TEXT NOT NULL,
            mime TEXT NOT NULL,
            contenido BLOB NOT NULL,
            PRIMARY KEY (usuario, orden)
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


def _soltar_borrador_cookie() -> None:
    """Saca el borrador de la cookie. La cotización vive en la base."""
    if SESION_BORRADOR in session:
        session.pop(SESION_BORRADOR, None)
        session.modified = True


def guardar_borrador(propuesta: dict, db=None) -> None:
    data = _payload_valido(propuesta)
    if data is None:
        return
    usuario = _usuario_borrador()
    if usuario and session.get("auth_ok"):
        conn, propia = _abrir_db(db)
        try:
            _escribir_borrador_db(conn, usuario, data)
        finally:
            if propia:
                conn.close()
        _soltar_borrador_cookie()
        return
    session[SESION_BORRADOR] = data
    session.modified = True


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
        if _leer_borrador_db(conn, usuario) is not None:
            _soltar_borrador_cookie()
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
        conn.execute("DELETE FROM cotizacion_ia_documento WHERE usuario=?", (usuario,))
        conn.commit()
    finally:
        if propia:
            conn.close()


def _leer_documentos(db) -> list[tuple[str, str, bytes]]:
    usuario = _usuario_borrador()
    if not usuario:
        return []
    ensure_borrador_schema(db)
    rows = db.execute(
        """
        SELECT nombre, mime, contenido
        FROM cotizacion_ia_documento
        WHERE usuario=?
        ORDER BY orden
        """,
        (usuario,),
    ).fetchall()
    documentos = []
    for row in rows:
        blob = row["contenido"]
        if isinstance(blob, memoryview):
            blob = blob.tobytes()
        documentos.append((row["nombre"], row["mime"], bytes(blob or b"")))
    return documentos


def _guardar_documentos(db, documentos: list[tuple[str, str, bytes]]) -> None:
    usuario = _usuario_borrador()
    if not usuario:
        return
    ensure_borrador_schema(db)
    db.execute("DELETE FROM cotizacion_ia_documento WHERE usuario=?", (usuario,))
    for orden, (nombre, mime, blob) in enumerate(documentos[:MAX_ARCHIVOS], 1):
        db.execute(
            """
            INSERT INTO cotizacion_ia_documento (usuario, orden, nombre, mime, contenido)
            VALUES (?, ?, ?, ?, ?)
            """,
            (usuario, orden, nombre, mime, blob),
        )
    db.commit()


def _resumen_ia(propuesta: dict) -> str:
    titulo = str(propuesta.get("titulo") or "la cotización").strip()
    n_items = len(propuesta.get("items") or [])
    texto = f"Actualicé {titulo} con {n_items} ítem(s)."
    aviso = str(propuesta.get("aviso") or "").strip()
    if aviso:
        texto += " " + aviso
    return texto


def borrador_armado(data: dict | None) -> bool:
    return bool(data and (data.get("items") or data.get("mensajes")))


def texto_para_pantalla(data: dict | None) -> str:
    if not data:
        return ""
    if "texto_pendiente" in data:
        return str(data.get("texto_pendiente") or "")
    if borrador_armado(data):
        return ""
    return str(data.get("pedido") or "")


def guardar_texto_escrito(db=None) -> None:
    """Conserva lo que se está escribiendo en IA, aunque todavía no se arme la cotización."""
    pedido = request.form.get("pedido") or ""
    if len(pedido) > MAX_TEXTO:
        pedido = pedido[:MAX_TEXTO]
    try:
        cliente_elegido = int(request.form.get("cliente_id") or 0) or None
    except (TypeError, ValueError):
        cliente_elegido = None
    tipo_pedido = (request.form.get("tipo_venta") or "").strip().lower()
    if tipo_pedido not in TIPOS_VENTA:
        tipo_pedido = ""
    previo = tomar_borrador(db) or {}
    if borrador_armado(previo):
        previo["texto_pendiente"] = pedido
        if cliente_elegido:
            previo["cliente_elegido"] = cliente_elegido
        if tipo_pedido:
            previo["tipo_pedido"] = tipo_pedido
        guardar_borrador(previo, db)
        return
    if not pedido.strip() and not cliente_elegido and not tipo_pedido:
        if previo:
            limpiar_borrador(db)
        return
    guardar_borrador(
        {
            "pedido": pedido,
            "texto_pendiente": pedido,
            "cliente_elegido": cliente_elegido,
            "tipo_pedido": tipo_pedido,
            "items": [],
        },
        db,
    )


def _conservar_conversacion(propuesta: dict, previo: dict | None) -> dict:
    if not previo:
        return propuesta
    for clave in ("pedido", "mensajes", "documentos", "cliente_elegido", "tipo_pedido"):
        if clave in previo and clave not in propuesta:
            propuesta[clave] = previo[clave]
    return propuesta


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
    propuesta = {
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
    return _conservar_conversacion(propuesta, previo)


def register_cotizacion_ia_routes(app, login_required):
    @app.route("/cotizaciones/ia", methods=["GET", "POST"])
    @login_required
    def cotizacion_ia():
        db = core.conn()
        if request.method == "POST":
            result = armar_desde_pedido(db)
            if not result.get("ok"):
                guardar_texto_escrito(db)
                db.close()
                flash(result.get("msg") or "No se pudo armar la cotización.", "danger")
                return redirect(url_for("cotizacion_ia"))
            db.close()
            if result.get("consulta"):
                flash("La IA respondió la consulta. La cotización no se modificó.", "ok")
            else:
                flash("La IA actualizó la cotización. Puede seguir conversando o revisarla antes de guardar.", "ok")
            return redirect(url_for("cotizacion_ia"))
        ctx = contexto_pagina(db)
        borrador = tomar_borrador(db)
        texto_ia = texto_para_pantalla(borrador)
        db.close()
        return render_template(
            "cotizaciones/ia.html",
            active="cotizacion_ia",
            borrador_ia=borrador if borrador_armado(borrador) else None,
            borrador_texto=borrador,
            texto_ia=texto_ia,
            **ctx,
        )

    @app.post("/cotizaciones/ia/texto")
    @login_required
    def cotizacion_ia_guardar_texto():
        guardar_texto_escrito()
        return {"ok": True}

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
