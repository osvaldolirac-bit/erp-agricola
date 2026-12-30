"""Crear un tenant de prueba o inicializar el demo no puede tocar La Concepción."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _crear_lc(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_meta (clave TEXT PRIMARY KEY, valor TEXT)")
    conn.execute("CREATE TABLE facturas (id INTEGER PRIMARY KEY, proveedor TEXT, centro_costo TEXT)")
    conn.execute("INSERT INTO facturas (id, proveedor, centro_costo) VALUES (908, 'TOPAGRO', 'CIRUELOS')")
    conn.execute("CREATE TABLE bitacora (id INTEGER PRIMARY KEY, detalle TEXT)")
    conn.execute("INSERT INTO bitacora (id, detalle) VALUES (4564, 'operacion real')")
    conn.execute("CREATE TABLE prorrateo_cc (centro_costo TEXT)")
    conn.execute("INSERT INTO prorrateo_cc (centro_costo) VALUES ('CIRUELOS')")
    conn.execute("CREATE TABLE usuarios (id INTEGER PRIMARY KEY, email TEXT, password TEXT, rol TEXT)")
    conn.commit()
    conn.close()


def _crear_demo(path: str) -> None:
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
        "INSERT INTO usuarios (email, password, rol) VALUES ('demo@erpmaster.cl', 'x', 'admin_cliente')"
    )
    conn.execute("CREATE TABLE facturas (id INTEGER PRIMARY KEY, concepto TEXT)")
    conn.commit()
    conn.close()


class TenantIsolationTest(unittest.TestCase):
    def test_crear_prueba_no_cambia_lc(self):
        from demo_web.services.db_isolation import huella_db
        from demo_web.tenants import reload_tenants
        from demo_web.tenants_prueba import crear_tenant_prueba, eliminar_tenant_prueba

        with tempfile.TemporaryDirectory() as tmp:
            lc = os.path.join(tmp, "erp_concepcion_v6.db")
            demo = os.path.join(tmp, "erp_demo.db")
            _crear_lc(lc)
            _crear_demo(demo)
            os.environ["ERP_STATUS_DIR"] = tmp
            os.environ["ERP_PRUEBAS_DIR"] = os.path.join(tmp, "pruebas")
            os.environ["ERP_DEMO_DB"] = demo
            os.environ["ERP_LC_DB"] = lc
            os.environ["ERP_MASTER_DB"] = os.path.join(tmp, "no-master.db")
            reload_tenants()
            antes = huella_db(lc)
            ok, msg, _exp, db_path = crear_tenant_prueba(
                email="aislamiento@example.com",
                nombre="Aislamiento",
                telefono="56900000000",
            )
            self.assertTrue(ok, msg)
            self.assertNotEqual(os.path.abspath(db_path), os.path.abspath(lc))
            self.assertEqual(huella_db(lc), antes)
            eliminar_tenant_prueba("aislamiento@example.com")
            self.assertEqual(huella_db(lc), antes)

    def test_no_copia_ni_escribe_sobre_lc(self):
        from demo_web.services.db_isolation import assert_destino_prueba, assert_ruta_demo_segura
        from demo_web.tenants_prueba import _base_limpia

        with tempfile.TemporaryDirectory() as tmp:
            lc = os.path.join(tmp, "lc.db")
            demo = os.path.join(tmp, "demo.db")
            _crear_lc(lc)
            _crear_demo(demo)
            os.environ["ERP_LC_DB"] = lc
            os.environ["ERP_PRUEBAS_DIR"] = os.path.join(tmp, "pruebas")
            with self.assertRaises(RuntimeError):
                assert_ruta_demo_segura(lc, accion="seed")
            with self.assertRaises(RuntimeError):
                assert_destino_prueba(lc)
            with self.assertRaises(RuntimeError):
                _base_limpia(lc, os.path.join(tmp, "pruebas", "x.db"))
            with self.assertRaises(RuntimeError):
                _base_limpia(demo, lc)

    def test_conectar_demo_rechaza_lc(self):
        from demo_web.services.erp_loader import _wrap_conectar_db_demo

        abierto = {"n": 0}

        def original():
            abierto["n"] += 1
            return "ok"

        with tempfile.TemporaryDirectory() as tmp:
            lc = os.path.join(tmp, "lc.db")
            _crear_lc(lc)
            os.environ["ERP_LC_DB"] = lc
            erp = SimpleNamespace(NOMBRE_DB=lc, conectar_db=original)
            _wrap_conectar_db_demo(erp)
            with self.assertRaises(RuntimeError):
                erp.conectar_db()
            self.assertEqual(abierto["n"], 0)

    def test_detecta_seed_sobre_lc(self):
        from demo_web.services.db_isolation import assert_operativas_intactas, huellas_operativas

        with tempfile.TemporaryDirectory() as tmp:
            lc = os.path.join(tmp, "lc.db")
            _crear_lc(lc)
            os.environ["ERP_LC_DB"] = lc
            antes = huellas_operativas()
            conn = sqlite3.connect(lc)
            conn.execute("DELETE FROM facturas")
            conn.execute("INSERT INTO schema_meta (clave, valor) VALUES ('demo_datos_v7', '1')")
            conn.commit()
            conn.close()
            with self.assertRaises(RuntimeError):
                assert_operativas_intactas(antes, accion="ensayo")


if __name__ == "__main__":
    unittest.main()
