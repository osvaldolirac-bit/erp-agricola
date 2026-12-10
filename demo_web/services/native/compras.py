from __future__ import annotations

import pandas as pd
from flask import flash, render_template, request, session, url_for

from demo_web.services.demo_loader import bind_user_session, get_demo_module
from demo_web.services.module_runner import redirect_module, store_pdf
from demo_web.services.native._helpers import hoy_demo, parse_date
from demo_web.services.notas_compra import (
    TIPOS_DOCUMENTO,
    ensure_tipo_documento,
    etiqueta_tipo_documento,
    imputar_nota_en_centros,
    listar_facturas_para_nota,
    normalizar_tipo_documento,
    refrescar_estado_por_notas,
    saldo_factura,
)

SECCIONES = [
    ("historial", "HISTORIAL"),
    ("ingreso", "INGRESO"),
    ("caja", "CAJA CHICA"),
]

MODOS_INGRESO = [
    ("gastos", "Gastos varios"),
    ("agro", "Insumos bodega"),
    ("pet", "Petróleo"),
]

SQL_ETIQUETA_TIPO = """
    CASE
        WHEN tipo IN ('Gasto Operacional', 'Gasto Vario') THEN 'Gasto Operacional'
        WHEN tipo IN ('Gasto Operacional Petróleo', 'Gasto Vario Petróleo') THEN 'Gasto Operacional Petróleo'
        WHEN TRIM(COALESCE(concepto, '')) LIKE '[%' THEN 'Insumos'
        ELSE COALESCE(NULLIF(TRIM(tipo), ''), 'Factura')
    END
"""

_CAR_KEY = "compras_car"


def _get_car() -> list[dict]:
    return list(session.get(_CAR_KEY) or [])


def _set_car(car: list[dict]) -> None:
    session[_CAR_KEY] = car
    session.modified = True


def _clear_car() -> None:
    session.pop(_CAR_KEY, None)
    session.modified = True


def _folio_interno(conn, fecha) -> str:
    """N° documento automático cuando la compra se ingresa sin factura oficial (INT-…)."""
    prefijo = f"INT-{str(fecha).replace('-', '')}-"
    n = conn.execute(
        "SELECT COUNT(*) FROM facturas WHERE nro_documento LIKE ? AND nro_documento NOT LIKE '%_P'",
        (prefijo + "%",),
    ).fetchone()[0]
    return f"{prefijo}{int(n) + 1:02d}"


def _es_documento_interno(nro_documento: str | None) -> bool:
    """True si el N° doc es interno (sin factura real), p.ej. INT-20260810-01."""
    doc = (nro_documento or "").strip().upper()
    if not doc:
        return True
    return doc.startswith("INT-") or doc.startswith("INT/")


def _ensure_folio_interno_col(conn) -> None:
    from erp_solo_lectura import conn_en_solo_lectura

    cols = {r[1] for r in conn.execute("PRAGMA table_info(facturas)").fetchall()}
    if "folio_interno" not in cols:
        if conn_en_solo_lectura(conn):
            return
        conn.execute("ALTER TABLE facturas ADD COLUMN folio_interno TEXT DEFAULT ''")
        conn.commit()
    # El correlativo solo aplica a facturas reales: limpiar en documentos INT-…
    if not conn_en_solo_lectura(conn):
        conn.execute(
            """
            UPDATE facturas
            SET folio_interno=''
            WHERE TRIM(COALESCE(folio_interno, '')) != ''
              AND (
                UPPER(TRIM(nro_documento)) LIKE 'INT-%'
                OR UPPER(TRIM(nro_documento)) LIKE 'INT/%'
              )
            """
        )
        conn.commit()


def _siguiente_correlativo_interno(conn, razon_social: str | None = None) -> str:
    """Siguiente correlativo por razón social (solo facturas reales, no INT-)."""
    sql = """
        SELECT MAX(CAST(folio_interno AS INTEGER))
        FROM facturas
        WHERE TRIM(COALESCE(folio_interno, '')) != ''
          AND folio_interno GLOB '[0-9]*'
          AND nro_documento NOT LIKE '%_P'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'INT-%'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'INT/%'
    """
    params: list = []
    if razon_social:
        sql += " AND TRIM(COALESCE(razon_social, '')) = ?"
        params.append(str(razon_social).strip())
    row = conn.execute(sql, params).fetchone()
    return str(int(row[0] or 0) + 1)


def _correlativo_duplicado(conn, folio: str, razon_social: str, exclude_id: int = 0):
    """True si el correlativo ya existe en la misma razón social (puede repetirse entre razones)."""
    return conn.execute(
        """
        SELECT id FROM facturas
        WHERE TRIM(COALESCE(folio_interno,''))=?
          AND TRIM(COALESCE(razon_social,''))=?
          AND id!=?
          AND nro_documento NOT LIKE '%_P'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'INT-%'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'INT/%'
        """,
        (folio, (razon_social or "").strip(), exclude_id),
    ).fetchone()


def _proveedores_options(conn) -> list[dict]:
    from erp_proveedores import etiqueta_proveedor, listar_proveedores

    return [
        {"nombre": p["nombre"], "label": etiqueta_proveedor(p["codigo"], p["nombre"])}
        for p in listar_proveedores(conn, solo_activos=True)
    ]


def _etiqueta_nota(tipo, origen_id, origenes: dict) -> str:
    codigo = str(tipo or "33")
    texto = etiqueta_tipo_documento(codigo)
    if codigo in ("ND", "NC"):
        nro = origenes.get(int(origen_id or 0), "")
        if nro:
            return f"{texto} · {nro}"
    return texto


def _tipo_ingreso() -> str:
    tipo = normalizar_tipo_documento(request.form.get("tipo_documento"))
    if request.form.get("sin_doc") == "1" and tipo == "33":
        return "INT"
    return tipo


def _historial(demo, conn) -> dict:
    _ensure_folio_interno_col(conn)
    ensure_tipo_documento(conn)
    hoy = hoy_demo(demo)
    fi_def = demo._fecha_minima_facturas_compras(conn)
    row_fc = conn.execute(
        "SELECT MAX(fecha_compra) FROM facturas WHERE monto_total > 0 AND nro_documento NOT LIKE '%_P'"
    ).fetchone()
    fmax_db = pd.to_datetime(row_fc[0]).date() if row_fc and row_fc[0] else hoy
    fi = parse_date(request.args.get("desde"), fi_def)
    ff = parse_date(request.args.get("hasta"), max(hoy, fmax_db))
    q = (request.args.get("q") or "").strip()

    sql = f"""
        SELECT id, nro_documento, COALESCE(folio_interno, '') AS folio_interno, proveedor,
               IFNULL(razon_social, 'ERP Demo Agrícola') AS razon_social,
               fecha_compra, fecha_vencimiento, {SQL_ETIQUETA_TIPO} AS tipo,
               COALESCE(NULLIF(TRIM(tipo_gasto), ''), ?) AS tipo_gasto_cc,
               concepto, monto_total,
               COALESCE(tipo_documento, '33') AS tipo_documento,
               COALESCE(factura_origen_id, 0) AS factura_origen_id
        FROM facturas
        WHERE ABS(monto_total) > 0.001 AND nro_documento NOT LIKE '%_P'
          AND fecha_compra BETWEEN ? AND ?
    """
    params: list = [demo.TIPO_GASTO_SIN_CLASIFICAR, str(fi), str(ff)]
    if q:
        sql += (
            " AND (nro_documento LIKE ? OR COALESCE(folio_interno,'') LIKE ? OR proveedor LIKE ? "
            "OR concepto LIKE ? OR IFNULL(razon_social,'') LIKE ?)"
        )
        like = f"%{q}%"
        params.extend([like, like, like, like, like])
    sql += " ORDER BY id DESC"
    df = pd.read_sql_query(sql, conn, params=params)

    origenes = {
        int(i): str(n or "")
        for i, n in conn.execute(
            "SELECT id, nro_documento FROM facturas WHERE IFNULL(nro_documento,'') NOT LIKE '%_P'"
        )
    }
    siguientes_por_razon: dict[str, str] = {}
    rows = []
    for _, r in df.iterrows():
        nro = str(r["nro_documento"] or "").strip()
        tipo_doc = str(r.get("tipo_documento") or "33")
        es_interno = tipo_doc == "INT" or _es_documento_interno(nro)
        folio = "" if es_interno else (r["folio_interno"] or "").strip()
        razon = str(r["razon_social"] or "").strip()
        if razon not in siguientes_por_razon:
            siguientes_por_razon[razon] = _siguiente_correlativo_interno(conn, razon)
        rows.append(
            {
                "id": int(r["id"]),
                "nro_documento": nro,
                "folio_interno": folio,
                "es_doc_interno": es_interno,
                "puede_correlativo": (not es_interno),
                "siguiente_correlativo": siguientes_por_razon.get(razon, ""),
                "proveedor": r["proveedor"],
                "razon_social": r["razon_social"],
                "fecha_compra": str(r["fecha_compra"])[:10],
                "fecha_vencimiento": str(r["fecha_vencimiento"] or r["fecha_compra"])[:10],
                "tipo": r["tipo"],
                "tipo_documento": tipo_doc,
                "tipo_doc": _etiqueta_nota(tipo_doc, r.get("factura_origen_id"), origenes),
                "tipo_gasto_cc": r["tipo_gasto_cc"],
                "concepto": (r["concepto"] or "")[:120],
                "concepto_full": r["concepto"] or "",
                "monto_total": (
                    "-" + demo.f_peso(abs(float(r["monto_total"] or 0)))
                    if float(r["monto_total"] or 0) < 0
                    else demo.f_peso(r["monto_total"])
                ),
                "monto_raw": float(r["monto_total"] or 0),
            }
        )
    pdf_url = None
    if not df.empty:
        df = df.copy()
        df["tipo_doc"] = [
            _etiqueta_nota(t, o, origenes)
            for t, o in zip(df["tipo_documento"], df["factura_origen_id"])
        ]
        df_pdf = df.rename(
            columns={
                "folio_interno": "CORRELATIVO",
                "nro_documento": "N° DOCUMENTO",
                "tipo_doc": "TIPO DOC",
                "proveedor": "PROVEEDOR",
                "razon_social": "RAZÓN SOCIAL",
                "fecha_compra": "FECHA COMPRA",
                "tipo": "TIPO",
                "tipo_gasto_cc": "TIPO GASTO CC",
                "concepto": "DETALLE / CONCEPTO",
                "monto_total": "MONTO BRUTO",
            }
        ).copy()
        cols_pdf = [
            "CORRELATIVO",
            "N° DOCUMENTO",
            "TIPO DOC",
            "PROVEEDOR",
            "RAZÓN SOCIAL",
            "FECHA COMPRA",
            "TIPO",
            "TIPO GASTO CC",
            "DETALLE / CONCEPTO",
            "MONTO BRUTO",
        ]
        cols_pdf = [c for c in cols_pdf if c in df_pdf.columns]
        blob = demo.generar_pdf_blob(
            df_pdf[cols_pdf],
            "HISTORIAL CONSOLIDADO DE COMPRAS",
            campo_suma_forzado="MONTO BRUTO",
        )
        if blob:
            pdf_url = url_for("modules.pdf_download", token=store_pdf(blob, "historial_compras.pdf"))

    es_admin = bool(demo.es_admin()) and not bool(demo.es_solo_lectura())
    factura_edit = None
    factura_opts = []
    if es_admin and rows:
        factura_opts = [
            {
                "id": r["id"],
                "label": f"ID {r['id']} · {r['nro_documento']} · {r['proveedor']} · {r['monto_total']}",
            }
            for r in rows
        ]
        try:
            edit_id = int(request.args.get("factura_id") or rows[0]["id"])
        except ValueError:
            edit_id = rows[0]["id"]
        if edit_id not in {r["id"] for r in rows}:
            edit_id = rows[0]["id"]
        factura_edit = next(r for r in rows if r["id"] == edit_id)
        # normalizar tipo gasto para select
        tg = factura_edit["tipo_gasto_cc"]
        if tg == "Contratistas":
            tg = "Contratistas externos"
        tipos = list(getattr(demo, "TIPOS_GASTO_HISTORIAL_COMPRAS", []) or [])
        sistema = set(getattr(demo, "TIPOS_GASTO_SISTEMA", set()) or set())
        if tg in sistema:
            tg = getattr(demo, "TIPO_GASTO_SIN_CLASIFICAR", "Sin clasificar")
        if tg not in tipos and tipos:
            tg = tipos[0]
        factura_edit = dict(factura_edit)
        factura_edit["tipo_gasto_sel"] = tg

    razones = list(getattr(demo, "RAZONES_SOCIALES_COMPRAS", []) or [])
    tipos_gasto = list(getattr(demo, "TIPOS_GASTO_HISTORIAL_COMPRAS", []) or [])
    proveedores = _proveedores_options(conn) if es_admin else []

    puede_folio = not bool(demo.es_solo_lectura())
    if puede_folio and factura_edit:
        siguiente_corr = factura_edit.get("siguiente_correlativo") or _siguiente_correlativo_interno(
            conn, factura_edit.get("razon_social")
        )
    elif puede_folio:
        siguiente_corr = _siguiente_correlativo_interno(conn)
    else:
        siguiente_corr = ""

    return {
        "historial_rows": rows,
        "filtro_q": q,
        "filtro_desde": fi.isoformat(),
        "filtro_hasta": ff.isoformat(),
        "siguiente_correlativo": siguiente_corr,
        "n_registros": len(rows),
        "pdf_historial_url": pdf_url,
        "es_admin": es_admin,
        "puede_folio": puede_folio,
        "factura_edit": factura_edit,
        "factura_opts": factura_opts,
        "razones_sociales": razones,
        "tipos_gasto_historial": tipos_gasto,
        "tipos_documento": TIPOS_DOCUMENTO,
        "proveedores_hist": proveedores,
    }


def _gather_ingreso(demo, conn) -> dict:
    modo = request.args.get("modo", "gastos")
    if modo not in {k for k, _ in MODOS_INGRESO}:
        modo = "gastos"

    dfi = pd.read_sql_query(
        "SELECT id, producto, familia, COALESCE(unidad_medida, 'kg') AS unidad_medida "
        "FROM inventario ORDER BY producto",
        conn,
    )
    productos = [
        {
            "id": int(r["id"]),
            "label": f"{r['producto']} ({r['unidad_medida']})",
            "producto": r["producto"],
            "um": r["unidad_medida"],
        }
        for _, r in dfi.iterrows()
    ]
    car = _get_car()
    car_rows = [
        {
            "producto": i["n"],
            "cantidad": i["c"],
            "um": i.get("um", demo.DEFAULT_UNIDAD_INSUMO),
            "neto": demo.f_peso(i["p"]),
            "total": demo.f_peso(i["t"]),
        }
        for i in car
    ]
    car_total = sum(i["t"] for i in car)
    proveedores = _proveedores_options(conn)
    ensure_tipo_documento(conn)
    return {
        "modo_ingreso": modo,
        "modos_ingreso": MODOS_INGRESO,
        "proveedores": proveedores,
        "sin_proveedores": not proveedores,
        "productos": productos,
        "familias": demo.listar_familias_producto(conn),
        "unidades": demo.UNIDADES_MEDIDA_INSUMO,
        "razones_sociales": demo.RAZONES_SOCIALES_COMPRAS,
        "tipos_gasto": demo.TIPOS_GASTO_ALTA,
        "centros_costo": demo.CENTROS_COSTO,
        "car_rows": car_rows,
        "car_total_bruto": demo.f_peso(car_total * 1.19) if car else "",
        "car_count": len(car),
        "hoy": hoy_demo(demo).isoformat(),
        "tipos_documento": TIPOS_DOCUMENTO,
        "facturas_nota": listar_facturas_para_nota(conn),
    }


def _caja_chica(demo, conn, user_email: str) -> dict:
    from erp_caja_chica import (
        _fechas_rango_movimientos,
        _slug_archivo,
        _titulo_pdf_caja_chica,
        dataframe_libro_mayor,
        listar_encargados,
        migrar_caja_chica,
    )

    migrar_caja_chica(conn)
    enc = listar_encargados(conn, solo_activos=True)
    if enc.empty:
        return {"caja_vacia": True, "caja_rows": [], "saldo_cierre": demo.f_peso(0)}

    opciones = {"": "Todos los encargados"}
    enc_list = []
    for _, r in enc.iterrows():
        eid = str(int(r["id"]))
        opciones[eid] = r["nombre"]
        enc_list.append({"id": int(r["id"]), "nombre": r["nombre"]})

    enc_raw = request.args.get("encargado", "")
    enc_id = int(enc_raw) if enc_raw.isdigit() else None
    fmin, fmax = _fechas_rango_movimientos(conn, enc_id, hoy=hoy_demo(demo))
    fi = parse_date(request.args.get("desde"), fmin)
    ff = parse_date(request.args.get("hasta"), max(fmax, fi))
    q = (request.args.get("q") or "").strip()

    df_lm, _ = dataframe_libro_mayor(
        conn, enc_id, fecha_desde=fi, fecha_hasta=ff, q_buscar=q,
    )
    saldo = float(df_lm["SALDO"].iloc[-1]) if not df_lm.empty else 0.0
    rows = []
    for _, r in df_lm.iterrows():
        rows.append(
            {
                "fecha": r["FECHA"],
                "encargado": r.get("ENCARGADO", ""),
                "documento": r["DOCUMENTO"],
                "proveedor": r["PROVEEDOR"],
                "debe": demo.f_peso(r["DEBE"]) if r["DEBE"] else "",
                "haber": demo.f_peso(r["HABER"]) if r["HABER"] else "",
                "saldo": demo.f_peso(r["SALDO"]),
            }
        )

    pdf_encargados = []
    ids_pdf = [enc_id] if enc_id else [e["id"] for e in enc_list]
    for eid in ids_pdf:
        nom = next((e["nombre"] for e in enc_list if e["id"] == eid), "Encargado")
        df_pdf, _ = dataframe_libro_mayor(
            conn, eid, fecha_desde=fi, fecha_hasta=ff, q_buscar=q,
        )
        if df_pdf.empty:
            continue
        df_pdf = df_pdf.drop(columns=["ENCARGADO"], errors="ignore")
        titulo = _titulo_pdf_caja_chica(nom, fi, ff)
        blob = demo.generar_pdf_blob(df_pdf, titulo, incluir_precios=False)
        if not blob:
            continue
        slug = _slug_archivo(nom)
        pdf_encargados.append(
            {
                "id": eid,
                "nombre": nom,
                "url": url_for(
                    "modules.pdf_download",
                    token=store_pdf(blob, f"caja_chica_{slug}.pdf"),
                ),
                "rows": len(df_pdf),
            }
        )

    return {
        "caja_vacia": False,
        "encargados": opciones,
        "encargados_list": enc_list,
        "encargado_sel": enc_raw,
        "caja_rows": rows,
        "caja_pdf_encargados": pdf_encargados,
        "saldo_cierre": demo.f_peso(saldo),
        "filtro_q": q,
        "filtro_desde": fi.isoformat(),
        "filtro_hasta": ff.isoformat(),
        "show_encargado_col": enc_id is None and rows and rows[0].get("encargado"),
        "hoy": hoy_demo(demo).isoformat(),
    }


def _post_add_car(demo) -> dict:
    modo_prod = request.form.get("modo_prod", "existente")
    try:
        cant = float(request.form.get("cantidad") or 0)
        neto = float(request.form.get("neto") or 0)
    except ValueError:
        return {"ok": False, "msg": "Cantidad o neto inválidos."}
    if cant <= 0 or neto <= 0:
        return {"ok": False, "msg": "Cantidad y neto deben ser mayores a cero."}

    car = _get_car()
    if modo_prod == "existente":
        pid_raw = request.form.get("producto_id") or ""
        if not pid_raw.isdigit():
            return {"ok": False, "msg": "Seleccione un insumo de bodega."}
        pid = int(pid_raw)
        row = None
        demo_mod = get_demo_module()
        conn = demo_mod.conectar_db()
        try:
            row = conn.execute(
                "SELECT producto, COALESCE(unidad_medida, ?) FROM inventario WHERE id=?",
                (demo_mod.DEFAULT_UNIDAD_INSUMO, pid),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return {"ok": False, "msg": "Producto no encontrado."}
        car.append(
            {
                "id": pid,
                "n": row[0],
                "c": cant,
                "p": neto,
                "t": cant * neto,
                "nuevo": False,
                "um": row[1],
            }
        )
    else:
        nom = (request.form.get("prod_nuevo") or "").strip()
        if not nom:
            return {"ok": False, "msg": "Ingrese el nombre del producto nuevo."}
        car.append(
            {
                "id": None,
                "n": nom,
                "familia": request.form.get("familia") or "OTROS",
                "c": cant,
                "p": neto,
                "t": cant * neto,
                "nuevo": True,
                "um": request.form.get("um") or demo.DEFAULT_UNIDAD_INSUMO,
            }
        )
    _set_car(car)
    return {"ok": True, "msg": "Ítem agregado al carro."}


def _post_save_nota(demo, conn) -> dict:
    """ND suma y NC resta, siempre sobre una factura ya registrada."""
    ensure_tipo_documento(conn)
    tipo = _tipo_ingreso()
    if tipo not in ("ND", "NC"):
        return {"ok": False, "msg": "Elija nota de débito o nota de crédito."}
    nro = (request.form.get("nro_doc") or "").strip()
    if not nro:
        return {"ok": False, "msg": "Ingrese el número de la nota."}
    try:
        origen_id = int(request.form.get("factura_origen_id") or 0)
        monto = float(request.form.get("monto") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "msg": "Factura o monto inválido."}
    if origen_id <= 0:
        return {"ok": False, "msg": "Elija la factura ya registrada."}
    if monto <= 0:
        return {"ok": False, "msg": "El monto debe ser mayor a cero."}
    fe = request.form.get("fecha_emision") or str(hoy_demo(demo))
    fv = request.form.get("fecha_vence") or fe
    origen = conn.execute(
        """
        SELECT id, nro_documento, proveedor, COALESCE(razon_social, ''),
               COALESCE(tipo_gasto, ''), monto_total, COALESCE(monto_pagado, 0),
               COALESCE(estado, ''), COALESCE(tipo_documento, '33')
        FROM facturas
        WHERE id=? AND IFNULL(nro_documento, '') NOT LIKE '%_P'
        """,
        (origen_id,),
    ).fetchone()
    if not origen:
        return {"ok": False, "msg": "La factura elegida no está registrada."}
    origen_nro = str(origen[1] or "").strip()
    if str(origen[8] or "33") != "33" or _es_documento_interno(origen_nro):
        return {"ok": False, "msg": "La nota solo se asigna a una factura."}
    prov = str(origen[2] or "").strip()
    razones = list(getattr(demo, "RAZONES_SOCIALES_COMPRAS", []) or [])
    razon = str(origen[3] or "").strip() or (razones[0] if razones else "")
    tipo_gasto = str(origen[4] or "").strip() or "Sin clasificar"
    saldo = saldo_factura(conn, origen_id, origen[5], origen[6])
    if tipo == "NC" and monto > saldo + 0.01:
        return {
            "ok": False,
            "msg": (
                f"La nota de crédito no puede superar el saldo de la factura {origen_nro} "
                f"({demo.f_peso(max(saldo, 0))})."
            ),
        }
    repetida = conn.execute(
        """
        SELECT 1 FROM facturas
        WHERE nro_documento=? AND proveedor=? AND IFNULL(nro_documento, '') NOT LIKE '%_P'
        """,
        (nro, prov),
    ).fetchone()
    if repetida:
        return {"ok": False, "msg": "Ya existe un documento con ese número para este proveedor."}
    concepto = (request.form.get("concepto") or "").strip() or f"{tipo} factura {origen_nro}"
    signo = -1 if tipo == "NC" else 1
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            INSERT INTO facturas (
                nro_documento, proveedor, fecha_compra, fecha_vencimiento, monto_total,
                tipo, concepto, razon_social, tipo_gasto, estado, tipo_documento, factura_origen_id
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                nro, prov, fe, fv, signo * monto, "Gasto Operacional", concepto,
                razon, tipo_gasto, "Pendiente" if tipo == "ND" else "Aplicada", tipo, origen_id,
            ),
        )
        imputar_nota_en_centros(
            conn,
            origen_nro=origen_nro,
            proveedor=prov,
            nota_nro=nro,
            monto_abs=monto,
            signo=signo,
            fecha=fe,
            vence=fv,
            concepto=concepto,
            razon=razon,
            tipo_gasto=tipo_gasto,
            tipo_doc=tipo,
            origen_monto=float(origen[5] or 0),
        )
        refrescar_estado_por_notas(conn, origen_id)
        conn.commit()
    except Exception as exc:
        conn.rollback()
        return {"ok": False, "msg": f"No se pudo guardar la nota: {exc}"}
    if tipo == "NC":
        msg = f"NC {nro} restó {demo.f_peso(monto)} a la factura {origen_nro}."
    else:
        msg = (
            f"ND {nro} quedó ligada a la factura {origen_nro} "
            f"y por pagar aparte en tesorería ({demo.f_peso(monto)})."
        )
    demo.registrar_accion("COMPRA", msg)
    return {"ok": True, "msg": msg}


def _post_save_agro(demo, conn) -> dict:
    from erp_inventario_ia import poblar_ingredientes_inventario

    ensure_tipo_documento(conn)
    if _tipo_ingreso() in ("ND", "NC"):
        return _post_save_nota(demo, conn)
    tipo_doc = _tipo_ingreso()
    nro = (request.form.get("nro_doc") or "").strip()
    if nro.upper() == "AUTOGENERADO":
        nro = ""
    prov = (request.form.get("proveedor") or "").strip()
    fe = request.form.get("fecha_emision") or str(hoy_demo(demo))
    fv = request.form.get("fecha_vence") or str(hoy_demo(demo))
    car = _get_car()
    if tipo_doc == "INT" and not nro:
        nro = _folio_interno(conn, fe)
    if not nro or not prov:
        return {"ok": False, "msg": "Proveedor y número de documento son obligatorios."}
    if not car:
        return {"ok": False, "msg": "Agregue al menos un ítem al carro."}

    desglose = [f"{i['c']} {i.get('um', demo.DEFAULT_UNIDAD_INSUMO)} x {i['n']}" for i in car]
    concepto = "[" + ", ".join(desglose) + "]"
    total_bruto = sum(i["t"] for i in car) * 1.19
    razon = request.form.get("razon_social") or demo.RAZONES_SOCIALES_COMPRAS[0]
    tipo_gasto = (request.form.get("tipo_gasto") or "Agroquímicos").strip() or "Agroquímicos"
    conn.execute(
        """INSERT INTO facturas
           (nro_documento, proveedor, fecha_compra, fecha_vencimiento, monto_total, concepto, razon_social, tipo_gasto, tipo_documento)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (nro, prov, fe, fv, total_bruto, concepto, razon, tipo_gasto, tipo_doc),
    )
    for i in car:
        if i.get("nuevo") or i.get("id") is None:
            cur_ins = conn.execute(
                "INSERT INTO inventario (producto, familia, stock, precio_medio, unidad_medida) VALUES (?,?,?,?,?)",
                (i["n"], i.get("familia", "OTROS"), i["c"], i["p"], i.get("um", demo.DEFAULT_UNIDAD_INSUMO)),
            )
            poblar_ingredientes_inventario(conn, cur_ins.lastrowid)
        else:
            cur = conn.execute("SELECT stock, precio_medio FROM inventario WHERE id=?", (i["id"],)).fetchone()
            npmp = ((cur[0] * cur[1]) + (i["c"] * i["p"])) / (cur[0] + i["c"]) if (cur[0] + i["c"]) > 0 else i["p"]
            conn.execute(
                "UPDATE inventario SET stock = stock + ?, precio_medio = ? WHERE id = ?",
                (i["c"], npmp, i["id"]),
            )
    conn.commit()
    _clear_car()
    demo.registrar_accion("COMPRA", nro)
    return {"ok": True, "msg": f"Factura {nro} guardada. Stock y PMP actualizados."}


def _post_save_gastos(demo, conn) -> dict:
    ensure_tipo_documento(conn)
    if _tipo_ingreso() in ("ND", "NC"):
        return _post_save_nota(demo, conn)
    tipo_doc = _tipo_ingreso()
    prov = (request.form.get("proveedor") or "").strip()
    fe = request.form.get("fecha_emision") or str(hoy_demo(demo))
    fv = request.form.get("fecha_vence") or str(hoy_demo(demo))
    sin_doc = tipo_doc == "INT" or request.form.get("sin_doc") == "1"
    nro = (request.form.get("nro_doc") or "").strip()
    razon = request.form.get("razon_social") or demo.RAZONES_SOCIALES_COMPRAS[0]
    concepto = (request.form.get("concepto") or "").strip()
    tipo_gasto = request.form.get("tipo_gasto") or demo.TIPOS_GASTO_ALTA[0]
    iva_bruto = request.form.get("iva_bruto") == "1"
    try:
        mt = float(request.form.get("monto") or 0)
    except ValueError:
        return {"ok": False, "msg": "Monto inválido."}
    selcc = [c for c in demo.CENTROS_COSTO if request.form.get(f"cc_{c}") == "1"]

    if not prov:
        return {"ok": False, "msg": "El proveedor es obligatorio."}
    if not sin_doc and not nro:
        return {"ok": False, "msg": "Ingrese el número de documento."}
    if mt <= 0:
        return {"ok": False, "msg": "El monto debe ser mayor a cero."}
    if not selcc:
        return {"ok": False, "msg": "Seleccione al menos un centro de costo."}

    ng = _folio_interno(conn, fe) if sin_doc else nro
    imp = mt if iva_bruto else mt / 1.19
    conn.execute(
        """INSERT INTO facturas (nro_documento, proveedor, fecha_compra, fecha_vencimiento, monto_total,
           tipo, concepto, razon_social, tipo_gasto, tipo_documento) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (ng, prov, fe, fv, mt, "Gasto Operacional", concepto, razon, tipo_gasto, "INT" if sin_doc else tipo_doc),
    )
    for c in selcc:
        conn.execute(
            """INSERT INTO facturas (nro_documento, proveedor, fecha_compra, fecha_vencimiento, monto_total,
               tipo, centro_costo, monto_imputado, concepto, razon_social, tipo_gasto, tipo_documento)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ng + "_P", prov, fe, fv, 0, "Gasto Operacional", c.upper(), imp / len(selcc), concepto, razon, tipo_gasto,
                "INT" if sin_doc else tipo_doc,
            ),
        )
    conn.commit()
    demo.registrar_accion("GASTO", ng)
    return {"ok": True, "msg": f"Gasto registrado bajo folio {ng}."}


def _post_save_petroleo(demo, conn) -> dict:
    ensure_tipo_documento(conn)
    if _tipo_ingreso() in ("ND", "NC"):
        return _post_save_nota(demo, conn)
    tipo_doc = _tipo_ingreso()
    prov = (request.form.get("proveedor") or "").strip()
    fe = request.form.get("fecha_emision") or str(hoy_demo(demo))
    fv = request.form.get("fecha_vence") or str(hoy_demo(demo))
    sin_doc = tipo_doc == "INT" or request.form.get("sin_doc") == "1"
    nro = (request.form.get("nro_doc") or "").strip()
    razon = request.form.get("razon_social") or demo.RAZONES_SOCIALES_COMPRAS[0]
    concepto = (request.form.get("concepto") or "").strip()
    try:
        litros = float(request.form.get("litros") or 0)
        mt = float(request.form.get("monto") or 0)
    except ValueError:
        return {"ok": False, "msg": "Litros o monto inválidos."}

    if not prov:
        return {"ok": False, "msg": "El proveedor es obligatorio."}
    if not sin_doc and not nro:
        return {"ok": False, "msg": "Ingrese el número de documento."}
    if mt <= 0:
        return {"ok": False, "msg": "El total debe ser mayor a cero."}
    if litros <= 0:
        return {"ok": False, "msg": "Ingrese los litros cargados al estanque."}

    ng = _folio_interno(conn, fe) if sin_doc else nro
    conn.execute(
        """INSERT INTO facturas (nro_documento, proveedor, fecha_compra, fecha_vencimiento, monto_total,
           tipo, concepto, razon_social, tipo_gasto, tipo_documento) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (ng, prov, fe, fv, mt, "Gasto Operacional Petróleo", concepto, razon, "Petróleo", "INT" if sin_doc else tipo_doc),
    )
    conn.execute(
        "INSERT INTO petroleo (tipo, litros, proveedor, monto_total_compra, fecha) VALUES (?,?,?,?,?)",
        ("Carga", litros, prov, mt, fe),
    )
    demo._recalcular_imputacion_salidas_petroleo(conn)
    conn.commit()
    demo.registrar_accion("GASTO PETROLEO", ng)
    demo.registrar_accion("PETROLEO", f"Carga {litros}L — {ng}")
    return {"ok": True, "msg": f"Compra petróleo {ng}: {demo.f_decimal(litros)} L al estanque."}


def _post_caja_mov(demo, conn, user_email: str) -> dict:
    enc_id = int(request.form.get("encargado_id") or 0)
    fecha = request.form.get("fecha") or str(hoy_demo(demo))
    tipo = request.form.get("tipo_mov") or "egreso"
    documento = (request.form.get("documento") or "").strip()
    proveedor = (request.form.get("proveedor") or "").strip()
    try:
        monto = float(request.form.get("monto") or 0)
    except ValueError:
        return {"ok": False, "msg": "Monto inválido."}

    if not enc_id:
        return {"ok": False, "msg": "Seleccione encargado."}
    if not documento:
        return {"ok": False, "msg": "Ingrese el documento."}
    if tipo == "egreso" and not proveedor:
        return {"ok": False, "msg": "Ingrese el proveedor o detalle del egreso."}
    if monto <= 0:
        return {"ok": False, "msg": "El monto debe ser mayor a cero."}

    debe = monto if tipo == "egreso" else 0.0
    haber = monto if tipo == "ingreso" else 0.0
    detalle = proveedor if tipo == "egreso" else documento
    f_reg = demo.hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """INSERT INTO caja_chica_movimientos
           (encargado_id, fecha, detalle, documento, proveedor, debe, haber, usuario, fecha_registro)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            enc_id, fecha, detalle, documento, proveedor if tipo == "egreso" else "",
            debe, haber, user_email, f_reg,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT nombre FROM encargados_compras WHERE id=?", (enc_id,)).fetchone()
    nom = row[0] if row else str(enc_id)
    etiqueta = f"{documento} — {proveedor}" if tipo == "egreso" else documento
    demo.registrar_accion("CAJA CHICA", f"{nom}: {etiqueta} ${int(monto):,}")
    return {"ok": True, "msg": "Movimiento de caja chica registrado."}



def _post_asignar_folio_interno(demo, conn) -> dict:
    """Registra correlativo solo en documentos con N° de factura real (no INT-…)."""
    if demo.es_solo_lectura():
        return {"ok": False, "msg": "Modo solo lectura: no puede asignar correlativo."}
    _ensure_folio_interno_col(conn)
    try:
        fid = int(request.form.get("factura_id") or 0)
    except ValueError:
        fid = 0
    ensure_tipo_documento(conn)
    fila = conn.execute(
        "SELECT id, nro_documento, COALESCE(folio_interno, ''), "
        "TRIM(COALESCE(razon_social, '')), COALESCE(tipo_documento, '33') "
        "FROM facturas WHERE id=? AND nro_documento NOT LIKE '%_P'",
        (fid,),
    ).fetchone()
    if not fila:
        return {"ok": False, "msg": "Documento no encontrado."}

    doc = str(fila[1] or "").strip()
    if _es_documento_interno(doc) or str(fila[4] or "") == "INT":
        return {
            "ok": False,
            "msg": "El correlativo solo aplica a documentos con N° de factura real (no internos INT-…).",
        }
    folio_old = str(fila[2] or "").strip()
    razon = str(fila[3] or "").strip()
    folio_new = (request.form.get("folio_interno") or "").strip()
    if not folio_new:
        return {"ok": False, "msg": "Ingrese el correlativo."}

    # Unicidad por razón social: el mismo número puede repetirse entre razones (mismo mes u otro).
    if _correlativo_duplicado(conn, folio_new, razon, fid):
        return {
            "ok": False,
            "msg": f"El correlativo {folio_new} ya está usado en otra factura de esta razón social.",
        }

    conn.execute("UPDATE facturas SET folio_interno=? WHERE id=?", (folio_new, fid))
    conn.commit()
    demo.registrar_accion(
        "COMPRA",
        f"Correlativo ID {fid} (factura {doc} · {razon or '—'}): {folio_old or '—'} → {folio_new}",
    )
    return {
        "ok": True,
        "msg": f"Correlativo registrado: {folio_new}.",
    }


def _post_corregir_factura(demo, conn) -> dict:
    if demo.es_solo_lectura():
        return {"ok": False, "msg": "Modo solo lectura: no puede editar documentos."}
    if not demo.es_admin():
        return {"ok": False, "msg": "Solo administradores pueden editar documentos."}
    clave = (request.form.get("clave_maestra") or "").strip()
    if clave != getattr(demo, "CLAVE_MAESTRA", ""):
        return {"ok": False, "msg": "Clave maestra incorrecta."}
    ensure_tipo_documento(conn)
    try:
        fid = int(request.form.get("factura_id") or 0)
    except ValueError:
        fid = 0
    fila = conn.execute(
        "SELECT id, nro_documento, proveedor, fecha_compra, fecha_vencimiento, monto_total, "
        "concepto, tipo, razon_social, tipo_gasto, COALESCE(contratista_id, 0) "
        "FROM facturas WHERE id=? AND nro_documento NOT LIKE '%_P'",
        (fid,),
    ).fetchone()
    if not fila:
        return {"ok": False, "msg": "Documento no encontrado."}

    doc_old = str(fila[1] or "")
    prov_old = str(fila[2] or "")
    monto_old = float(fila[5] or 0)
    doc_new = (request.form.get("nro_documento") or "").strip()
    prov_new = (request.form.get("proveedor") or "").strip()
    nrazon = (request.form.get("razon_social") or "").strip()
    nconcepto = (request.form.get("concepto") or "").strip()
    nfe = (request.form.get("fecha_compra") or "").strip()
    nfv = (request.form.get("fecha_vencimiento") or nfe).strip()
    ntipo_gasto = (request.form.get("tipo_gasto") or "").strip()
    try:
        nmonto = float(request.form.get("monto_total") or 0)
    except ValueError:
        return {"ok": False, "msg": "Monto inválido."}
    if not doc_new or not prov_new:
        return {"ok": False, "msg": "Proveedor y N° documento son obligatorios."}
    if nmonto <= 0:
        return {"ok": False, "msg": "El monto bruto debe ser superior a $0."}

    razones = list(getattr(demo, "RAZONES_SOCIALES_COMPRAS", []) or [])
    if nrazon not in razones and razones:
        nrazon = razones[0]
    tg_guardar = demo.tipo_gasto_canonico_contratista(ntipo_gasto)
    if int(fila[10] or 0) != 0:
        tg_guardar = "Contratistas"

    _ensure_folio_interno_col(conn)
    tipo_row = conn.execute(
        "SELECT COALESCE(tipo_documento, '33'), COALESCE(factura_origen_id, 0) FROM facturas WHERE id=?",
        (fid,),
    ).fetchone()
    tipo_actual = str(tipo_row[0] if tipo_row else "33")
    origen_nota = int(tipo_row[1] or 0) if tipo_row else 0
    tipo_nuevo = normalizar_tipo_documento(request.form.get("tipo_documento") or tipo_actual)
    if tipo_actual in ("ND", "NC"):
        tipo_nuevo = tipo_actual
    elif tipo_nuevo in ("ND", "NC"):
        return {
            "ok": False,
            "msg": "Para una nota de crédito o débito use Ingreso y asígnela a una factura.",
        }
    if _es_documento_interno(doc_new):
        tipo_nuevo = "INT"
    folio_new = (request.form.get("folio_interno") or "").strip()
    if tipo_nuevo == "INT" or _es_documento_interno(doc_new):
        folio_new = ""
    elif folio_new and _correlativo_duplicado(conn, folio_new, nrazon, fid):
        return {
            "ok": False,
            "msg": f"El correlativo {folio_new} ya está usado en otra factura de esta razón social.",
        }

    if tipo_actual in ("ND", "NC"):
        firmado = -abs(nmonto) if tipo_actual == "NC" else abs(nmonto)
        conn.execute(
            "UPDATE facturas SET nro_documento=?, folio_interno=?, proveedor=?, fecha_compra=?, "
            "fecha_vencimiento=?, monto_total=?, concepto=?, razon_social=?, tipo_gasto=?, tipo_documento=? "
            "WHERE id=?",
            (doc_new, folio_new, prov_new, nfe, nfv, firmado, nconcepto, nrazon, tg_guardar, tipo_actual, fid),
        )
        if abs(monto_old) > 0.01:
            factor = firmado / monto_old
            conn.execute(
                """
                UPDATE facturas
                SET nro_documento=?, proveedor=?, fecha_compra=?, fecha_vencimiento=?,
                    concepto=?, razon_social=?, tipo_gasto=?, tipo_documento=?,
                    monto_imputado = COALESCE(monto_imputado, 0) * ?
                WHERE nro_documento=? AND proveedor=?
                """,
                (
                    doc_new + "_P", prov_new, nfe, nfv, nconcepto, nrazon, tg_guardar, tipo_actual, factor,
                    doc_old + "_P", prov_old,
                ),
            )
        if origen_nota:
            refrescar_estado_por_notas(conn, origen_nota)
        conn.commit()
        demo.registrar_accion("COMPRA", f"Corrección {tipo_actual} {doc_new}")
        return {"ok": True, "msg": "Nota actualizada."}

    conn.execute(
        "UPDATE facturas SET nro_documento=?, folio_interno=?, proveedor=?, fecha_compra=?, fecha_vencimiento=?, "
        "monto_total=?, concepto=?, razon_social=?, tipo_gasto=?, tipo_documento=? WHERE id=?",
        (doc_new, folio_new, prov_new, nfe, nfv, nmonto, nconcepto, nrazon, tg_guardar, tipo_nuevo, fid),
    )
    demo._actualizar_tipo_gasto_factura(conn, doc_new, prov_new, tg_guardar)
    n_imp = demo._sincronizar_imputaciones_p_factura(
        conn,
        doc_old,
        prov_old,
        doc_new,
        prov_new,
        monto_old,
        nmonto,
        nfe,
        nfv,
        nconcepto,
        nrazon,
        tg_guardar,
    )
    conn.execute(
        "UPDATE facturas SET tipo_documento=? WHERE nro_documento=? AND proveedor=?",
        (tipo_nuevo, doc_new + "_P", prov_new),
    )
    conn.commit()
    det = f"Corrección ID {fid} — {doc_new} — {nrazon}"
    if n_imp:
        det += f" | {n_imp} imputación(es) _P"
    demo.registrar_accion("COMPRA", det)
    msg = "Documento actualizado."
    if n_imp:
        msg += f" Se actualizaron {n_imp} imputación(es) en centros de costo."
    return {"ok": True, "msg": msg}


def _post_eliminar_factura(demo, conn) -> dict:
    if demo.es_solo_lectura():
        return {"ok": False, "msg": "Modo solo lectura: no puede eliminar documentos."}
    if not demo.es_admin():
        return {"ok": False, "msg": "Solo administradores pueden eliminar documentos."}
    clave = (request.form.get("clave_maestra") or "").strip()
    if clave != getattr(demo, "CLAVE_MAESTRA", ""):
        return {"ok": False, "msg": "Clave maestra incorrecta."}
    try:
        fid = int(request.form.get("factura_id") or 0)
    except ValueError:
        fid = 0
    ensure_tipo_documento(conn)
    fila = conn.execute(
        "SELECT id, nro_documento, proveedor, COALESCE(tipo_documento, '33'), "
        "COALESCE(factura_origen_id, 0) FROM facturas WHERE id=? AND nro_documento NOT LIKE '%_P'",
        (fid,),
    ).fetchone()
    if not fila:
        return {"ok": False, "msg": "Documento no encontrado."}
    doc, prov = str(fila[1] or ""), str(fila[2] or "")
    tipo_doc = str(fila[3] or "33")
    origen_id = int(fila[4] or 0)
    if tipo_doc not in ("ND", "NC"):
        hijas = conn.execute(
            """
            SELECT COUNT(*) FROM facturas
            WHERE factura_origen_id=? AND tipo_documento IN ('ND', 'NC')
              AND IFNULL(nro_documento, '') NOT LIKE '%_P'
            """,
            (fid,),
        ).fetchone()[0]
        if hijas:
            return {
                "ok": False,
                "msg": "Esta factura tiene notas de crédito o débito. Elimínelas primero.",
            }
    conn.execute("DELETE FROM facturas WHERE id=?", (fid,))
    conn.execute(
        "DELETE FROM facturas WHERE nro_documento=? AND proveedor=?",
        (doc + "_P", prov),
    )
    if origen_id:
        refrescar_estado_por_notas(conn, origen_id)
    conn.commit()
    demo.registrar_accion("BORRADO", doc)
    return {"ok": True, "msg": f"Documento {doc} eliminado."}


def gather_compras(user_email: str, user_rol: str) -> dict:
    demo = get_demo_module()
    bind_user_session(user_email, user_rol)
    sec = request.args.get("sec", "historial")
    if sec not in {k for k, _ in SECCIONES}:
        sec = "historial"

    conn = demo.conectar_db()
    try:
        demo._migrar_tipo_gasto_operacional(conn)
        ctx: dict = {"secciones": SECCIONES, "sec_activa": sec}
        if sec == "historial":
            ctx.update(_historial(demo, conn))
        elif sec == "ingreso":
            ctx.update(_gather_ingreso(demo, conn))
        elif sec == "caja":
            ctx.update(_caja_chica(demo, conn, user_email))
        return ctx
    finally:
        conn.close()


def view(user_email: str, user_rol: str):
    demo = get_demo_module()
    bind_user_session(user_email, user_rol)

    sec = request.args.get("sec", "historial")
    modo = request.args.get("modo") or request.form.get("modo", "gastos")

    if request.method == "POST":
        action = request.form.get("action", "")
        conn = demo.conectar_db()
        try:
            demo._migrar_tipo_gasto_operacional(conn)
            result: dict | None = None
            if action == "add_car":
                result = _post_add_car(demo)
            elif action == "undo_car":
                car = _get_car()
                if car:
                    car.pop()
                    _set_car(car)
                    result = {"ok": True, "msg": "Último ítem removido del carro."}
                else:
                    result = {"ok": False, "msg": "El carro está vacío."}
            elif action == "save_agro":
                result = _post_save_agro(demo, conn)
            elif action == "save_gastos":
                result = _post_save_gastos(demo, conn)
            elif action == "save_petroleo":
                result = _post_save_petroleo(demo, conn)
            elif action == "save_nota":
                result = _post_save_nota(demo, conn)
            elif action == "caja_mov":
                result = _post_caja_mov(demo, conn, user_email)
            elif action == "asignar_folio_interno":
                result = _post_asignar_folio_interno(demo, conn)
            elif action == "corregir_factura":
                result = _post_corregir_factura(demo, conn)
            elif action == "eliminar_factura":
                result = _post_eliminar_factura(demo, conn)

            if result:
                flash(result["msg"], "success" if result["ok"] else "danger")
                extra = {"sec": sec}
                if sec == "ingreso":
                    extra["modo"] = modo
                if action == "caja_mov":
                    extra["encargado"] = request.form.get("encargado_id", "")
                if action in {"corregir_factura", "eliminar_factura", "asignar_folio_interno"}:
                    extra["sec"] = "historial"
                    for k in ("q", "desde", "hasta"):
                        v = (request.form.get(k) or "").strip()
                        if v:
                            extra[k] = v
                    if action == "corregir_factura" and result.get("ok"):
                        fid = (request.form.get("factura_id") or "").strip()
                        if fid:
                            extra["factura_id"] = fid
                return redirect_module("compras", **extra)
        finally:
            conn.close()

    ctx = gather_compras(user_email, user_rol)
    return render_template(
        "modules/compras.html",
        page_title="Compras",
        active_key="Compras",
        title="📦 Compras e historial",
        **ctx,
    )
