"""Cada alta de prueba Agrícola crea una base propia y no escribe el demo origen."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "erp_master"))


def _crear_demo_origen(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_meta (clave TEXT PRIMARY KEY, valor TEXT)")
    conn.execute("INSERT INTO schema_meta (clave, valor) VALUES ('demo_datos_v7', '1')")
    conn.execute(
        "INSERT INTO schema_meta (clave, valor) VALUES ('gemini_api_key_compras', 'clave-demo-no-copiar')"
    )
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
            os.environ["ERP_MASTER_DB"] = os.path.join(tmp, "no-master.db")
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
            clave = conn.execute(
                "SELECT valor FROM schema_meta WHERE clave='gemini_api_key_compras'"
            ).fetchone()
            conn.close()
            self.assertEqual(usuarios, [(email,)])
            self.assertEqual(facturas, 0)
            self.assertIsNone(clave)

            origen = sqlite3.connect(demo_db)
            self.assertEqual(origen.execute("SELECT COUNT(*) FROM facturas").fetchone()[0], 1)
            self.assertEqual(
                origen.execute(
                    "SELECT valor FROM schema_meta WHERE clave='gemini_api_key_compras'"
                ).fetchone(),
                ("clave-demo-no-copiar",),
            )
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

    def test_consola_ve_la_prueba_y_copia_solo_su_usuario(self):
        from demo_web.tenants_prueba import (
            asegurar_usuarios_consola,
            crear_tenant_prueba,
            eliminar_tenant_prueba,
            slug_prueba,
        )
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "tenants_prueba_consola",
            os.path.join(ROOT, "erp_master", "erp_master", "tenants_prueba.py"),
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tenants_prueba_consola = mod.tenants_prueba_consola

        with tempfile.TemporaryDirectory() as tmp:
            demo_db = os.path.join(tmp, "erp_demo.db")
            _crear_demo_origen(demo_db)
            conn = sqlite3.connect(demo_db)
            conn.execute(
                "INSERT INTO usuarios (email, password, rol, fecha_expira, invitado_por, modulos) VALUES (?,?,?,?,?,?)",
                ("consola@example.com", "hash-consola", "super_admin", None, "", ""),
            )
            conn.commit()
            conn.close()
            master_db = os.path.join(tmp, "erp_master.db")
            master = sqlite3.connect(master_db)
            master.execute(
                "CREATE TABLE master_usuarios (id INTEGER PRIMARY KEY, email TEXT, activo INTEGER)"
            )
            master.execute(
                "INSERT INTO master_usuarios (email, activo) VALUES (?, 1)",
                ("consola@example.com",),
            )
            master.commit()
            master.close()

            os.environ["ERP_STATUS_DIR"] = tmp
            os.environ["ERP_PRUEBAS_DIR"] = os.path.join(tmp, "pruebas")
            os.environ["ERP_DEMO_DB"] = demo_db
            os.environ["ERP_MASTER_DB"] = master_db
            from demo_web.tenants import reload_tenants

            reload_tenants()
            email = "ensayo-consola@example.com"
            ok, msg, _exp, db_path = crear_tenant_prueba(
                email=email, nombre="Ensayo Consola", telefono="56900000000"
            )
            self.assertTrue(ok, msg)
            asegurar_usuarios_consola(db_path, demo_db)
            prueba = sqlite3.connect(db_path)
            emails = {r[0] for r in prueba.execute("SELECT email FROM usuarios")}
            prueba.close()
            self.assertEqual(emails, {email, "consola@example.com"})
            origen = sqlite3.connect(demo_db)
            self.assertEqual(origen.execute("SELECT COUNT(*) FROM facturas").fetchone()[0], 1)
            origen.close()

            visibles = tenants_prueba_consola()
            self.assertEqual(len(visibles), 1)
            self.assertEqual(visibles[0]["slug"], slug_prueba(email))
            self.assertEqual(visibles[0]["nombre"], "Prueba · Ensayo Consola")
            self.assertTrue(visibles[0]["url_dashboard"])
            eliminar_tenant_prueba(email)


if __name__ == "__main__":
    unittest.main()
