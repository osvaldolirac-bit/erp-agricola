"""Crear, renombrar y borrar centros de costo del demo sin tocar otras bases."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from demo_web.services.centros_demo import (  # noqa: E402
    CENTROS_DEMO_DEFAULT,
    aplicar_centros_tenant,
    capturar_defaults_demo,
    crear_centro,
    eliminar_centro,
    leer_catalogo,
    renombrar_centro,
    tenant_edita_centros,
)


def _erp():
    erp = SimpleNamespace(
        CENTROS_COSTO=list(CENTROS_DEMO_DEFAULT),
        CUARTELES_OFICIALES=list(CENTROS_DEMO_DEFAULT),
        CUARTELES_PRORRATEO=[c for c in CENTROS_DEMO_DEFAULT if c != "CAMPO B"],
        PRORRATEO_CC_DEFAULT={"CUARTEL A": 10},
        PRORRATEO_RRHH={"CUARTEL A": 1},
        GAP_ESPECIE_CUARTELES={"ESPECIE 1": ["CUARTEL A", "CUARTEL B"], "ESPECIE 2": ["CUARTEL C"]},
        MAPEO_CUARTELES_LEGACY={"OTROS": "CUARTEL F"},
    )

    def cuarteles_gap_especie(especie):
        return list(erp.GAP_ESPECIE_CUARTELES.get(especie, [])) + ["CUARTEL F"]

    erp.cuarteles_gap_especie = cuarteles_gap_especie
    capturar_defaults_demo(erp)
    return erp


def _db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_meta (clave TEXT PRIMARY KEY, valor TEXT)")
    conn.execute("CREATE TABLE facturas (id INTEGER PRIMARY KEY, centro_costo TEXT)")
    conn.execute("CREATE TABLE libro_campo (id INTEGER PRIMARY KEY, sector TEXT)")
    conn.execute(
        "CREATE TABLE prorrateo_cc (centro_costo TEXT PRIMARY KEY, porcentaje REAL, superficie_ha REAL)"
    )
    conn.execute("INSERT INTO prorrateo_cc VALUES ('CUARTEL A', 10, 10)")
    conn.execute("INSERT INTO facturas (centro_costo) VALUES ('CUARTEL A')")
    conn.commit()
    conn.close()


class CentrosDemoTest(unittest.TestCase):
    def test_solo_demo_y_prueba(self):
        self.assertTrue(tenant_edita_centros("demo"))
        self.assertTrue(tenant_edita_centros("prueba-abc"))
        self.assertFalse(tenant_edita_centros("concepcion"))
        self.assertFalse(tenant_edita_centros("espino"))
        self.assertFalse(tenant_edita_centros("globalgap"))

    def test_crear_renombrar_y_bloquear_borrado_con_uso(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "demo.db")
            _db(path)
            conn = sqlite3.connect(path)
            creado = crear_centro(conn, "cuartel g")
            self.assertTrue(creado["ok"], creado)
            self.assertIn("CUARTEL G", leer_catalogo(conn)["centros"])

            bloqueado = eliminar_centro(conn, "CUARTEL A", confirmado=True)
            self.assertFalse(bloqueado["ok"])

            ren = renombrar_centro(conn, "CUARTEL A", "PARRON NORTE")
            self.assertTrue(ren["ok"], ren)
            factura = conn.execute("SELECT centro_costo FROM facturas").fetchone()[0]
            self.assertEqual(factura, "PARRON NORTE")
            self.assertIn("PARRON NORTE", leer_catalogo(conn)["centros"])
            self.assertNotIn("CUARTEL A", leer_catalogo(conn)["centros"])

            vacio = eliminar_centro(conn, "CUARTEL G", confirmado=True)
            self.assertTrue(vacio["ok"], vacio)
            self.assertNotIn("CUARTEL G", leer_catalogo(conn)["centros"])
            conn.close()

    def test_catalogo_no_se_filtra_a_otro_tenant(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo_db = os.path.join(tmp, "demo.db")
            otra_db = os.path.join(tmp, "otra.db")
            _db(demo_db)
            _db(otra_db)
            conn = sqlite3.connect(demo_db)
            self.assertTrue(crear_centro(conn, "LOTE NUEVO")["ok"])
            conn.close()

            erp = _erp()
            aplicar_centros_tenant(erp, {"slug": "demo", "erp_app": "demo", "db": demo_db})
            self.assertIn("LOTE NUEVO", erp.CENTROS_COSTO)

            aplicar_centros_tenant(erp, {"slug": "prueba-ffff", "erp_app": "demo", "db": otra_db})
            self.assertNotIn("LOTE NUEVO", erp.CENTROS_COSTO)
            self.assertEqual(erp.CENTROS_COSTO, CENTROS_DEMO_DEFAULT)

            aplicar_centros_tenant(erp, {"slug": "globalgap", "erp_app": "demo", "db": otra_db})
            self.assertEqual(erp.CENTROS_COSTO, CENTROS_DEMO_DEFAULT)


if __name__ == "__main__":
    unittest.main()
