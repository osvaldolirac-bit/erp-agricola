"""Tipo de documento de compras: factura, ND, NC, boleta e interno.

La nota de débito suma y la de crédito resta, y ambas quedan asignadas
a una factura ya registrada. No mueven stock ni petróleo.
"""
from __future__ import annotations

TIPOS_DOCUMENTO = (
    ("33", "Factura (33)"),
    ("ND", "ND"),
    ("NC", "NC"),
    ("BOLETA", "Boleta"),
    ("INT", "Documento interno"),
)
ETIQUETA_TIPO_DOCUMENTO = dict(TIPOS_DOCUMENTO)
TIPOS_NOTA = ("ND", "NC")


def etiqueta_tipo_documento(codigo: str | None) -> str:
    return ETIQUETA_TIPO_DOCUMENTO.get((codigo or "33").strip(), "Factura (33)")


def normalizar_tipo_documento(valor: str | None) -> str:
    codigo = (valor or "33").strip().upper()
    if codigo in ("FACTURA", "FACTURA (33)"):
        return "33"
    if codigo in ETIQUETA_TIPO_DOCUMENTO:
        return codigo
    return "33"


def ensure_tipo_documento(conn) -> None:
    """Crea las columnas y clasifica lo ya guardado, una sola vez."""
    try:
        from erp_solo_lectura import conn_en_solo_lectura

        if conn_en_solo_lectura(conn):
            return
    except Exception:
        pass
    cols = {r[1] for r in conn.execute("PRAGMA table_info(facturas)").fetchall()}
    if "tipo_documento" not in cols:
        conn.execute("ALTER TABLE facturas ADD COLUMN tipo_documento TEXT DEFAULT '33'")
    if "factura_origen_id" not in cols:
        conn.execute("ALTER TABLE facturas ADD COLUMN factura_origen_id INTEGER")
    conn.execute("CREATE TABLE IF NOT EXISTS schema_meta (clave TEXT PRIMARY KEY, valor TEXT)")
    if conn.execute("SELECT 1 FROM schema_meta WHERE clave='tipo_documento_v1'").fetchone():
        return
    conn.execute(
        """
        UPDATE facturas
        SET tipo_documento='INT'
        WHERE UPPER(TRIM(nro_documento)) LIKE 'INT-%'
           OR UPPER(TRIM(nro_documento)) LIKE 'INT/%'
           OR UPPER(TRIM(nro_documento)) LIKE 'CONTR-%'
           OR UPPER(TRIM(nro_documento)) LIKE 'CONTR/%'
        """
    )
    conn.execute(
        """
        UPDATE facturas
        SET tipo_documento='33'
        WHERE TRIM(COALESCE(tipo_documento, '')) = ''
        """
    )
    conn.execute("INSERT INTO schema_meta (clave, valor) VALUES ('tipo_documento_v1', '1')")
    conn.commit()


def suma_notas(conn, factura_id: int) -> float:
    """ND en positivo y NC en negativo, ya guardadas sobre esa factura."""
    row = conn.execute(
        """
        SELECT COALESCE(SUM(monto_total), 0)
        FROM facturas
        WHERE factura_origen_id=?
          AND tipo_documento IN ('ND', 'NC')
          AND IFNULL(nro_documento, '') NOT LIKE '%_P'
        """,
        (int(factura_id),),
    ).fetchone()
    return float(row[0] or 0)


def monto_efectivo(conn, factura_id: int, monto_total) -> float:
    return float(monto_total or 0) + suma_notas(conn, int(factura_id))


def saldo_factura(conn, factura_id: int, monto_total, monto_pagado) -> float:
    return monto_efectivo(conn, factura_id, monto_total) - float(monto_pagado or 0)


def ajustar_montos_df(conn, df):
    """Suma ND y resta NC al monto de cada factura. Quita las notas como deuda propia."""
    if df is None or getattr(df, "empty", True) or "id" not in getattr(df, "columns", []):
        return df
    df = df.copy()
    if "tipo_documento" in df.columns:
        df = df[~df["tipo_documento"].fillna("33").isin(list(TIPOS_NOTA))].copy()
    if df.empty:
        return df
    ids = [int(i) for i in df["id"].tolist()]
    marcas = ",".join("?" * len(ids))
    ajustes = {
        int(origen): float(total or 0)
        for origen, total in conn.execute(
            f"""
            SELECT factura_origen_id, COALESCE(SUM(monto_total), 0)
            FROM facturas
            WHERE tipo_documento IN ('ND', 'NC')
              AND IFNULL(nro_documento, '') NOT LIKE '%_P'
              AND factura_origen_id IN ({marcas})
            GROUP BY factura_origen_id
            """,
            ids,
        )
    }
    df["monto_total"] = [
        float(monto or 0) + ajustes.get(int(fid), 0.0)
        for fid, monto in zip(df["id"], df["monto_total"])
    ]
    return df


def sql_excluir_notas(alias: str = "") -> str:
    col = f"{alias}.tipo_documento" if alias else "tipo_documento"
    return f" AND COALESCE({col}, '33') NOT IN ('ND', 'NC')"


def listar_facturas_para_nota(conn) -> list[dict]:
    ensure_tipo_documento(conn)
    rows = conn.execute(
        """
        SELECT id, nro_documento, proveedor, fecha_compra, monto_total,
               COALESCE(monto_pagado, 0)
        FROM facturas
        WHERE IFNULL(nro_documento, '') NOT LIKE '%_P'
          AND ABS(COALESCE(monto_total, 0)) > 0.001
          AND COALESCE(tipo_documento, '33') = '33'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'INT-%'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'INT/%'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'CONTR-%'
          AND UPPER(TRIM(nro_documento)) NOT LIKE 'CONTR/%'
        ORDER BY fecha_compra DESC, id DESC
        """
    ).fetchall()
    ajustes = {
        int(origen): float(total or 0)
        for origen, total in conn.execute(
            """
            SELECT factura_origen_id, COALESCE(SUM(monto_total), 0)
            FROM facturas
            WHERE tipo_documento IN ('ND', 'NC')
              AND IFNULL(nro_documento, '') NOT LIKE '%_P'
              AND factura_origen_id IS NOT NULL
            GROUP BY factura_origen_id
            """
        )
    }
    salida = []
    for fid, nro, prov, fecha, monto, pagado in rows:
        saldo = round(float(monto or 0) - float(pagado or 0) + ajustes.get(int(fid), 0.0), 2)
        fecha_txt = str(fecha or "")[:10]
        salida.append(
            {
                "id": int(fid),
                "nro": str(nro or "").strip(),
                "proveedor": str(prov or "").strip(),
                "fecha": fecha_txt,
                "saldo": saldo,
                "label": (
                    f"{str(nro or '').strip()} · {str(prov or '').strip()} · {fecha_txt} · "
                    f"saldo {int(round(saldo)):,}"
                ).replace(",", "."),
            }
        )
    return salida


def imputar_nota_en_centros(
    conn,
    *,
    origen_nro: str,
    proveedor: str,
    nota_nro: str,
    monto_abs: float,
    signo: int,
    fecha: str,
    vence: str,
    concepto: str,
    razon: str,
    tipo_gasto: str,
    tipo_doc: str,
    origen_monto: float,
) -> None:
    """Reparte la nota en los mismos centros y la misma proporción de la factura."""
    if abs(float(origen_monto or 0)) < 0.01:
        return
    filas = conn.execute(
        """
        SELECT centro_costo, monto_imputado
        FROM facturas
        WHERE nro_documento=? AND proveedor=?
          AND ABS(COALESCE(monto_imputado, 0)) > 0.01
        """,
        (f"{origen_nro}_P", proveedor),
    ).fetchall()
    for centro, imputado in filas:
        parte = signo * abs(float(monto_abs)) * (float(imputado or 0) / float(origen_monto))
        conn.execute(
            """
            INSERT INTO facturas (
                nro_documento, proveedor, fecha_compra, fecha_vencimiento, monto_total,
                tipo, centro_costo, monto_imputado, concepto, razon_social, tipo_gasto,
                tipo_documento, factura_origen_id
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                f"{nota_nro}_P",
                proveedor,
                fecha,
                vence,
                0,
                "Gasto Operacional",
                str(centro or "").upper(),
                parte,
                concepto,
                razon,
                tipo_gasto,
                tipo_doc,
                None,
            ),
        )


def refrescar_estado_por_notas(conn, factura_id: int) -> None:
    row = conn.execute(
        """
        SELECT monto_total, COALESCE(monto_pagado, 0), COALESCE(estado, '')
        FROM facturas WHERE id=?
        """,
        (int(factura_id),),
    ).fetchone()
    if not row:
        return
    saldo = saldo_factura(conn, int(factura_id), row[0], row[1])
    estado = str(row[2] or "")
    if saldo > 0.01 and estado == "Pagado":
        conn.execute("UPDATE facturas SET estado='Pendiente' WHERE id=?", (int(factura_id),))
    elif saldo <= 0.01 and estado == "Pendiente":
        conn.execute("UPDATE facturas SET estado='Pagado' WHERE id=?", (int(factura_id),))
