"""Cada alta de prueba Agrícola crea una base propia y no escribe el demo origen."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _crear_demo_origen(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_meta (clave TEXT PRIMARY KEY, valor TEXT)")
    conn.execute("INSERT INTO schema_meta (clave, valor) VALUES ('demo_datos_v7', '1')")
    conn.execute(
        """CREATE TABLE usuarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE,
            password TEXT,
            rol TEXT,
            fecha_expira TEXT,
            invitado_por TEXT,
            modulos TEXT
        )"""
    )
    conn.execute(
        "INSERT INTO usuarios (email, password, rol, fecha_expira, invitado_por, modulos) VALUES (?,?,?,?,?,?)",
        ("demo@erpmaster.cl", "x", "admin_cliente", None, "", ""),
    )
    conn.execute("CREATE TABLE facturas (id INTEGER PRIMARY KEY, concepto TEXT)")
    conn.execute("INSERT INTO facturas (concepto) VALUES ('dato ficticio')")
    conn.commit()
    conn.close()


class TenantPruebaAgricolaTest(unittest.TestCase):
    def test_crea_base_propia_y_no_toca_el_demo(self):
        from demo_web.tenants import get_tenant, list_tenants, reload_tenants
        from demo_web.tenants_prueba import crear_tenant_prueba, eliminar_tenant_prueba, slug_prueba

        with tempfile.TemporaryDirectory() as tmp:
            demo_db = os.path.join(tmp, "erp_demo.db")
            _crear_demo_origen(demo_db)
            os.environ["ERP_STATUS_DIR"] = tmp
            os.environ["ERP_PRUEBAS_DIR"] = os.path.join(tmp, "pruebas")
            os.environ["ERP_DEMO_DB"] = demo_db
            reload_tenants()

            antes = os.path.getmtime(demo_db)
            email = "ensayo-prueba@example.com"
            ok, msg, exp, db_path = crear_tenant_prueba(
                email=email,
                nombre="Ensayo",
                telefono="56900000000",
            )
            self.assertTrue(ok, msg)
            self.assertTrue(exp)
            self.assertTrue(os.path.isfile(db_path))
            self.assertNotEqual(os.path.abspath(db_path), os.path.abspath(demo_db))

            conn = sqlite3.connect(db_path)
            usuarios = conn.execute("SELECT email FROM usuarios").fetchall()
            facturas = conn.execute("SELECT COUNT(*) FROM facturas").fetchone()[0]
            conn.close()
            self.assertEqual(usuarios, [(email,)])
            self.assertEqual(facturas, 0)

            origen = sqlite3.connect(demo_db)
            self.assertEqual(origen.execute("SELECT COUNT(*) FROM facturas").fetchone()[0], 1)
            self.assertEqual(
                origen.execute("SELECT email FROM usuarios").fetchall(),
                [("demo@erpmaster.cl",)],
            )
            origen.close()
            self.assertEqual(os.path.getmtime(demo_db), antes)

            slug = slug_prueba(email)
            self.assertEqual((get_tenant(slug) or {}).get("db"), db_path)
            self.assertIn(slug, [t["slug"] for t in list_tenants()])

            eliminar_tenant_prueba(email)
            self.assertFalse(os.path.isfile(db_path))
            self.assertIsNone(get_tenant(slug))


if __name__ == "__main__":
    unittest.main()
