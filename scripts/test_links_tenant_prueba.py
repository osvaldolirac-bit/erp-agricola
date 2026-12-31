"""Los links públicos de un tenant de prueba no abren La Concepción."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from demo_web.services.public_link_tenant import agregar_tenant_url, slug_link_publico  # noqa: E402
from demo_web.tenants_prueba import renovar_tokens_publicos  # noqa: E402


class LinksTenantPruebaTest(unittest.TestCase):
    def test_link_sin_tenant_sigue_en_concepcion(self):
        self.assertEqual(slug_link_publico(""), "concepcion")
        self.assertEqual(slug_link_publico(None), "concepcion")

    def test_link_de_prueba_conserva_su_slug(self):
        self.assertEqual(slug_link_publico("prueba-1ce7a30da9"), "prueba-1ce7a30da9")
        self.assertEqual(slug_link_publico("demo"), "demo")

    def test_url_de_prueba_lleva_el_tenant(self):
        from flask import Flask

        app = Flask(__name__)
        with app.test_request_context("/"):
            from flask import g

            g.tenant_slug = "prueba-abc"
            url = agregar_tenant_url("https://erpmaster.cl/agricola/registro-riego?t=abc")
        self.assertIn("tenant=prueba-abc", url)

    def test_url_de_concepcion_no_cambia(self):
        from flask import Flask, g

        app = Flask(__name__)
        with app.test_request_context("/"):
            g.tenant_slug = "concepcion"
            url = agregar_tenant_url("https://erpmaster.cl/agricola/salida-petroleo?t=abc")
        self.assertNotIn("tenant=", url)

    def test_tokens_de_prueba_no_copian_el_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["ERP_PRUEBAS_DIR"] = tmp
            db = os.path.join(tmp, "prueba-test.db")
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE schema_meta (clave TEXT PRIMARY KEY, valor TEXT)")
            conn.execute(
                "INSERT INTO schema_meta (clave, valor) VALUES (?, ?)",
                ("registro_riego_token_v1", "token-demo-copiado"),
            )
            conn.commit()
            conn.close()
            renovar_tokens_publicos(db)
            conn = sqlite3.connect(db)
            nuevo = conn.execute(
                "SELECT valor FROM schema_meta WHERE clave='registro_riego_token_v1'"
            ).fetchone()[0]
            conn.close()
            self.assertNotEqual(nuevo, "token-demo-copiado")
            self.assertTrue(nuevo)


if __name__ == "__main__":
    unittest.main()
