"""Catálogo de centros de costo del DEMO Agrícola y de cada tenant de prueba.

Demo y prueba comparten el módulo app_demo. El catálogo vive en la base del
tenant y se reaplica en cada petición para que un cambio no se filtre a otro.
La Concepción, El Espino y GlobalGAP no usan este catálogo.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

META_CLAVE = "centros_costo_demo_v1"
NOMBRE_MAX = 40
_NOMBRE_OK = re.compile(r"^[A-Z0-9ÁÉÍÓÚÑÜ][A-Z0-9ÁÉÍÓÚÑÜ \-]{0,38}[A-Z0-9ÁÉÍÓÚÑÜ]$|^[A-Z0-9ÁÉÍÓÚÑÜ]$")

CENTROS_DEMO_DEFAULT = [
    "CUARTEL A",
    "CUARTEL B",
    "CUARTEL C",
    "CUARTEL D",
    "CUARTEL E",
    "CAMPO B",
    "CUARTEL F",
]
EXCLUIDOS_PRORRATEO_DEFAULT = ["CAMPO B"]
GAP_DEFAULT = {
    "ESPECIE 1": ["CUARTEL A", "CUARTEL B"],
    "ESPECIE 2": ["CUARTEL C"],
}
GAP_EXTRA_DEFAULT = ["CUARTEL F"]

# Movimientos que impiden borrar el centro. El renombre sí los actualiza.
REFS_OPERATIVAS = (
    ("facturas", "centro_costo"),
    ("movimientos", "centro_costo"),
    ("petroleo", "centro_costo"),
    ("ajustes_costos", "centro_costo"),
    ("libro_campo", "sector"),
    ("costos_mano_obra", "centro_costo"),
    ("gantt_proyectos", "centro_costo"),
    ("gap_nc", "cuartel"),
    ("gap_cosecha", "cuartel"),
    ("asignacion_faena_diaria", "centro_costo"),
    ("riego", "huerto"),
    ("riego_bitacora", "huerto"),
    ("petroleo_bitacora", "huerto"),
)
REFS_CONFIG = (
    ("prorrateo_cc", "centro_costo"),
    ("riego_config_cc", "centro_costo"),
    ("costos_ppto_temporada", "centro_costo"),
    ("costos_kg_estimado_temporada", "centro_costo"),
    ("flujo_ingresos_cc", "centro_costo"),
)


def tenant_edita_centros(slug: str | None) -> bool:
    wanted = str(slug or "").strip().lower()
    return wanted == "demo" or wanted.startswith("prueba-")


def normalizar_nombre(raw: str | None) -> str:
    texto = " ".join(str(raw or "").strip().upper().split())
    return texto


def nombre_valido(nombre: str) -> bool:
    if not nombre or len(nombre) > NOMBRE_MAX:
        return False
    return bool(_NOMBRE_OK.match(nombre))


def _tabla_existe(conn: sqlite3.Connection, tabla: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (tabla,),
    ).fetchone()
    return bool(row)


def _columnas(conn: sqlite3.Connection, tabla: str) -> set[str]:
    if not _tabla_existe(conn, tabla):
        return set()
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({tabla})")}


def _ensure_meta(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_meta (clave TEXT PRIMARY KEY, valor TEXT)"
    )


def catalogo_default(erp: Any | None = None) -> dict[str, Any]:
    centros = list(CENTROS_DEMO_DEFAULT)
    excluidos = list(EXCLUIDOS_PRORRATEO_DEFAULT)
    gap = {k: list(v) for k, v in GAP_DEFAULT.items()}
    gap_extra = list(GAP_EXTRA_DEFAULT)
    mapeo = {}
    if erp is not None:
        capturado = getattr(erp, "_CC_DEMO_DEFAULTS", None)
        if isinstance(capturado, dict):
            centros = list(capturado.get("centros") or centros)
            excluidos = list(capturado.get("excluidos") or excluidos)
            gap = {k: list(v) for k, v in (capturado.get("gap") or gap).items()}
            gap_extra = list(capturado.get("gap_extra") or gap_extra)
            mapeo = dict(capturado.get("mapeo") or {})
    return {
        "centros": centros,
        "excluidos_prorrateo": excluidos,
        "gap": gap,
        "gap_extra": gap_extra,
        "mapeo": mapeo,
    }


def capturar_defaults_demo(erp: Any) -> None:
    if getattr(erp, "_CC_DEMO_DEFAULTS", None) is not None:
        return
    centros = list(getattr(erp, "CENTROS_COSTO", None) or CENTROS_DEMO_DEFAULT)
    prorrateo = set(getattr(erp, "CUARTELES_PRORRATEO", None) or [])
    excluidos = [c for c in centros if prorrateo and c not in prorrateo]
    if not excluidos:
        excluidos = [c for c in EXCLUIDOS_PRORRATEO_DEFAULT if c in centros]
    gap_src = getattr(erp, "GAP_ESPECIE_CUARTELES", None) or GAP_DEFAULT
    gap = {str(k): list(v) for k, v in dict(gap_src).items()}
    extra = []
    if hasattr(erp, "cuarteles_gap_especie"):
        try:
            vistos = {c for vals in gap.values() for c in vals}
            for especie in gap:
                for cc in erp.cuarteles_gap_especie(especie):
                    if cc not in vistos and cc not in extra:
                        extra.append(cc)
        except Exception:
            extra = list(GAP_EXTRA_DEFAULT)
    if not extra:
        extra = [c for c in GAP_EXTRA_DEFAULT if c in centros]
    mapeo = dict(getattr(erp, "MAPEO_CUARTELES_LEGACY", None) or {})
    erp._CC_DEMO_DEFAULTS = {
        "centros": centros,
        "excluidos": excluidos,
        "gap": gap,
        "gap_extra": extra,
        "mapeo": mapeo,
        "prorrateo_default": dict(getattr(erp, "PRORRATEO_CC_DEFAULT", None) or {}),
        "prorrateo_rrhh": dict(getattr(erp, "PRORRATEO_RRHH", None) or {}),
    }


def _leer_guardado(conn: sqlite3.Connection) -> dict[str, Any] | None:
    if not _tabla_existe(conn, "schema_meta"):
        return None
    row = conn.execute(
        "SELECT valor FROM schema_meta WHERE clave=?",
        (META_CLAVE,),
    ).fetchone()
    if not row or not row[0]:
        return None
    try:
        data = json.loads(row[0])
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    centros = [normalizar_nombre(c) for c in (data.get("centros") or [])]
    centros = [c for c in centros if nombre_valido(c)]
    if not centros:
        return None
    # únicos, conservando orden
    vistos: set[str] = set()
    limpios = []
    for cc in centros:
        if cc not in vistos:
            vistos.add(cc)
            limpios.append(cc)
    excluidos = [
        normalizar_nombre(c)
        for c in (data.get("excluidos_prorrateo") or [])
        if normalizar_nombre(c) in vistos
    ]
    gap_in = data.get("gap") if isinstance(data.get("gap"), dict) else {}
    gap = {}
    for especie, lista in gap_in.items():
        gap[str(especie)] = [c for c in (lista or []) if c in vistos]
    gap_extra = [c for c in (data.get("gap_extra") or []) if c in vistos]
    mapeo = data.get("mapeo") if isinstance(data.get("mapeo"), dict) else {}
    return {
        "centros": limpios,
        "excluidos_prorrateo": excluidos,
        "gap": gap,
        "gap_extra": gap_extra,
        "mapeo": {str(k): str(v) for k, v in mapeo.items()},
    }


def leer_catalogo(conn: sqlite3.Connection, erp: Any | None = None) -> dict[str, Any]:
    guardado = _leer_guardado(conn)
    if guardado:
        base = catalogo_default(erp)
        if not guardado.get("gap"):
            guardado["gap"] = base["gap"]
        if not guardado.get("gap_extra"):
            guardado["gap_extra"] = [c for c in base["gap_extra"] if c in guardado["centros"]]
        if not guardado.get("mapeo"):
            guardado["mapeo"] = base["mapeo"]
        return guardado
    return catalogo_default(erp)


def guardar_catalogo(conn: sqlite3.Connection, catalogo: dict[str, Any]) -> None:
    _ensure_meta(conn)
    conn.execute(
        "INSERT OR REPLACE INTO schema_meta (clave, valor) VALUES (?, ?)",
        (META_CLAVE, json.dumps(catalogo, ensure_ascii=False)),
    )


def borrar_catalogo(conn: sqlite3.Connection) -> None:
    if _tabla_existe(conn, "schema_meta"):
        conn.execute("DELETE FROM schema_meta WHERE clave=?", (META_CLAVE,))


def aplicar_catalogo(erp: Any, catalogo: dict[str, Any]) -> None:
    centros = list(catalogo.get("centros") or [])
    if not centros:
        return
    excluidos = set(catalogo.get("excluidos_prorrateo") or [])
    erp.CENTROS_COSTO = list(centros)
    erp.CUARTELES_OFICIALES = list(centros)
    erp.CUARTELES_PRORRATEO = [c for c in centros if c not in excluidos]
    defaults = getattr(erp, "_CC_DEMO_DEFAULTS", None) or {}
    pct_base = dict(defaults.get("prorrateo_default") or getattr(erp, "PRORRATEO_CC_DEFAULT", {}) or {})
    erp.PRORRATEO_CC_DEFAULT = {
        cc: float(pct_base.get(cc, 0) or 0) for cc in erp.CUARTELES_PRORRATEO
    }
    rrhh_base = dict(defaults.get("prorrateo_rrhh") or getattr(erp, "PRORRATEO_RRHH", {}) or {})
    pesos = {cc: float(rrhh_base.get(cc, 0) or 0) for cc in erp.CUARTELES_PRORRATEO}
    total = sum(v for v in pesos.values() if v > 0)
    if total > 0:
        erp.PRORRATEO_RRHH = {k: v / total for k, v in pesos.items() if v > 0}
    elif erp.CUARTELES_PRORRATEO:
        n = len(erp.CUARTELES_PRORRATEO)
        erp.PRORRATEO_RRHH = {cc: 1 / n for cc in erp.CUARTELES_PRORRATEO}
    gap = catalogo.get("gap") or {}
    if gap:
        erp.GAP_ESPECIE_CUARTELES = {str(k): list(v) for k, v in gap.items()}
    erp.GAP_CUARTEL_GENERAL = list(catalogo.get("gap_extra") or [])
    mapeo = catalogo.get("mapeo") or {}
    if mapeo and hasattr(erp, "MAPEO_CUARTELES_LEGACY"):
        erp.MAPEO_CUARTELES_LEGACY = dict(mapeo)
    excl = list(catalogo.get("excluidos_prorrateo") or [])
    erp.CENTRO_CAMPO_B = excl[0] if excl else (centros[-1] if centros else "CAMPO B")


def restaurar_defaults_demo(erp: Any) -> None:
    capturar_defaults_demo(erp)
    aplicar_catalogo(erp, catalogo_default(erp))


def aplicar_centros_tenant(erp: Any, tenant: dict[str, Any] | None) -> None:
    # Solo app_demo. La Concepción y El Espino usan otro módulo y otras listas.
    if str((tenant or {}).get("erp_app") or "") != "demo":
        return
    if not hasattr(erp, "GAP_ESPECIE_CUARTELES"):
        return
    capturar_defaults_demo(erp)
    slug = str((tenant or {}).get("slug") or "").strip().lower()
    if not tenant_edita_centros(slug):
        restaurar_defaults_demo(erp)
        return
    db_path = str((tenant or {}).get("db") or getattr(erp, "NOMBRE_DB", "") or "")
    if not db_path:
        restaurar_defaults_demo(erp)
        return
    try:
        conn = sqlite3.connect(db_path)
        try:
            catalogo = leer_catalogo(conn, erp)
        finally:
            conn.close()
    except Exception:
        catalogo = catalogo_default(erp)
    aplicar_catalogo(erp, catalogo)


def _contar_ref(conn: sqlite3.Connection, tabla: str, columna: str, nombre: str) -> int:
    cols = _columnas(conn, tabla)
    if columna not in cols:
        return 0
    row = conn.execute(
        f"SELECT COUNT(*) FROM {tabla} WHERE UPPER(TRIM(COALESCE({columna}, '')))=?",
        (nombre,),
    ).fetchone()
    return int(row[0] or 0)


def usos_operativos(conn: sqlite3.Connection, nombre: str, catalogo: dict[str, Any]) -> int:
    total = 0
    for tabla, columna in REFS_OPERATIVAS:
        total += _contar_ref(conn, tabla, columna, nombre)
    if _tabla_existe(conn, "compras_link"):
        cols = _columnas(conn, "compras_link")
        for col in ("payload", "resumen", "concepto"):
            if col in cols:
                row = conn.execute(
                    f"SELECT COUNT(*) FROM compras_link WHERE UPPER(COALESCE({col}, '')) LIKE ?",
                    (f"%{nombre}%",),
                ).fetchone()
                total += int(row[0] or 0)
    excluidos = set(catalogo.get("excluidos_prorrateo") or [])
    if nombre in excluidos and _tabla_existe(conn, "gastos_campob"):
        row = conn.execute("SELECT COUNT(*) FROM gastos_campob").fetchone()
        total += int(row[0] or 0)
    return total


def _reemplazar_refs(conn: sqlite3.Connection, anterior: str, nuevo: str) -> None:
    for tabla, columna in REFS_OPERATIVAS + REFS_CONFIG:
        cols = _columnas(conn, tabla)
        if columna not in cols:
            continue
        conn.execute(
            f"UPDATE {tabla} SET {columna}=? WHERE UPPER(TRIM(COALESCE({columna}, '')))=?",
            (nuevo, anterior),
        )
    if _tabla_existe(conn, "compras_link"):
        cols = _columnas(conn, "compras_link")
        for col in ("payload", "resumen", "concepto"):
            if col not in cols:
                continue
            rows = conn.execute(
                f"SELECT id, {col} FROM compras_link WHERE UPPER(COALESCE({col}, '')) LIKE ?",
                (f"%{anterior}%",),
            ).fetchall()
            for rid, valor in rows:
                texto = str(valor or "")
                actualizado = texto.replace(anterior, nuevo)
                if anterior != anterior.title():
                    actualizado = actualizado.replace(anterior.title(), nuevo)
                if actualizado != texto:
                    conn.execute(
                        f"UPDATE compras_link SET {col}=? WHERE id=?",
                        (actualizado, rid),
                    )


def _renombrar_en_catalogo(catalogo: dict[str, Any], anterior: str, nuevo: str) -> None:
    catalogo["centros"] = [nuevo if c == anterior else c for c in catalogo["centros"]]
    catalogo["excluidos_prorrateo"] = [
        nuevo if c == anterior else c for c in catalogo.get("excluidos_prorrateo") or []
    ]
    gap = {}
    for especie, lista in (catalogo.get("gap") or {}).items():
        gap[especie] = [nuevo if c == anterior else c for c in lista]
    catalogo["gap"] = gap
    catalogo["gap_extra"] = [
        nuevo if c == anterior else c for c in catalogo.get("gap_extra") or []
    ]
    mapeo = {}
    for origen, destino in (catalogo.get("mapeo") or {}).items():
        mapeo[origen] = nuevo if destino == anterior else destino
    catalogo["mapeo"] = mapeo


def crear_centro(conn: sqlite3.Connection, nombre_raw: str, erp: Any | None = None) -> dict[str, Any]:
    nombre = normalizar_nombre(nombre_raw)
    if not nombre_valido(nombre):
        return {
            "ok": False,
            "msg": "El nombre admite letras, números, espacios y guion, hasta 40 caracteres.",
        }
    catalogo = leer_catalogo(conn, erp)
    if nombre in catalogo["centros"]:
        return {"ok": False, "msg": f"Ya existe el centro de costo «{nombre}»."}
    catalogo["centros"].append(nombre)
    guardar_catalogo(conn, catalogo)
    if _tabla_existe(conn, "prorrateo_cc") and "centro_costo" in _columnas(conn, "prorrateo_cc"):
        conn.execute(
            "INSERT OR IGNORE INTO prorrateo_cc (centro_costo, porcentaje, superficie_ha) VALUES (?,?,?)",
            (nombre, 0, 0),
        )
    conn.commit()
    return {"ok": True, "msg": f"Centro de costo «{nombre}» creado.", "nombre": nombre}


def renombrar_centro(
    conn: sqlite3.Connection,
    actual_raw: str,
    nuevo_raw: str,
    erp: Any | None = None,
) -> dict[str, Any]:
    actual = normalizar_nombre(actual_raw)
    nuevo = normalizar_nombre(nuevo_raw)
    if not actual:
        return {"ok": False, "msg": "Seleccione el centro de costo."}
    if not nombre_valido(nuevo):
        return {
            "ok": False,
            "msg": "El nombre admite letras, números, espacios y guion, hasta 40 caracteres.",
        }
    catalogo = leer_catalogo(conn, erp)
    if actual not in catalogo["centros"]:
        return {"ok": False, "msg": f"No existe el centro de costo «{actual}»."}
    if nuevo == actual:
        return {"ok": False, "msg": "El nombre no cambió."}
    if nuevo in catalogo["centros"]:
        return {"ok": False, "msg": f"Ya existe el centro de costo «{nuevo}»."}
    _renombrar_en_catalogo(catalogo, actual, nuevo)
    _reemplazar_refs(conn, actual, nuevo)
    guardar_catalogo(conn, catalogo)
    conn.commit()
    return {
        "ok": True,
        "msg": f"Centro de costo renombrado: {actual} → {nuevo}.",
        "nombre": nuevo,
    }


def eliminar_centro(
    conn: sqlite3.Connection,
    nombre_raw: str,
    erp: Any | None = None,
    confirmado: bool = False,
) -> dict[str, Any]:
    nombre = normalizar_nombre(nombre_raw)
    if not nombre:
        return {"ok": False, "msg": "Seleccione el centro de costo."}
    if not confirmado:
        return {"ok": False, "msg": "Debe confirmar la eliminación."}
    catalogo = leer_catalogo(conn, erp)
    if nombre not in catalogo["centros"]:
        return {"ok": False, "msg": f"No existe el centro de costo «{nombre}»."}
    if len(catalogo["centros"]) <= 1:
        return {"ok": False, "msg": "Debe quedar al menos un centro de costo."}
    usos = usos_operativos(conn, nombre, catalogo)
    if usos:
        return {
            "ok": False,
            "msg": (
                f"No se puede eliminar «{nombre}»: hay {usos} registro(s) operativos. "
                "Renómbrelo o deje esos movimientos en otro centro."
            ),
        }
    catalogo["centros"] = [c for c in catalogo["centros"] if c != nombre]
    catalogo["excluidos_prorrateo"] = [
        c for c in catalogo.get("excluidos_prorrateo") or [] if c != nombre
    ]
    catalogo["gap"] = {
        especie: [c for c in lista if c != nombre]
        for especie, lista in (catalogo.get("gap") or {}).items()
    }
    catalogo["gap_extra"] = [c for c in catalogo.get("gap_extra") or [] if c != nombre]
    catalogo["mapeo"] = {
        origen: destino
        for origen, destino in (catalogo.get("mapeo") or {}).items()
        if destino != nombre
    }
    for tabla, columna in REFS_CONFIG:
        cols = _columnas(conn, tabla)
        if columna not in cols:
            continue
        conn.execute(
            f"DELETE FROM {tabla} WHERE UPPER(TRIM(COALESCE({columna}, '')))=?",
            (nombre,),
        )
    guardar_catalogo(conn, catalogo)
    conn.commit()
    return {"ok": True, "msg": f"Centro de costo «{nombre}» eliminado."}
