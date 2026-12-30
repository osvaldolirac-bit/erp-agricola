"""El seed demo no puede apuntar ni abrir las bases de La Concepción o El Espino."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from demo_web.services import erp_loader  # noqa: E402


class SeedGuardTest(unittest.TestCase):
    def test_rutas_operativas(self):
        self.assertTrue(erp_loader.es_db_operativa("/root/erp_concepcion_v6.db"))
        self.assertTrue(erp_loader.es_db_operativa("/root/espino/erp_espino.db"))
        self.assertFalse(erp_loader.es_db_operativa("/root/demo/erp_demo.db"))
        self.assertFalse(erp_loader.es_db_operativa("/root/globalgap/erp_globalgap.db"))
        self.assertFalse(erp_loader.es_db_operativa(""))

    def test_demo_no_puede_apuntar_a_lc(self):
        with self.assertRaises(RuntimeError):
            erp_loader.assert_demo_no_abre_db_operativa("demo", "/root/erp_concepcion_v6.db")
        erp_loader.assert_demo_no_abre_db_operativa("demo", "/root/demo/erp_demo.db")
        erp_loader.assert_demo_no_abre_db_operativa("concepcion", "/root/erp_concepcion_v6.db")

    def test_conectar_demo_rechaza_base_lc(self):
        abierto = {"n": 0}

        def original():
            abierto["n"] += 1
            return "ok"

        erp = SimpleNamespace(__name__="app_demo", NOMBRE_DB="/root/erp_concepcion_v6.db", conectar_db=original)
        erp_loader._wrap_conectar_db_demo(erp)
        with self.assertRaises(RuntimeError):
            erp.conectar_db()
        self.assertEqual(abierto["n"], 0)

        erp.NOMBRE_DB = "/root/demo/erp_demo.db"
        self.assertEqual(erp.conectar_db(), "ok")
        self.assertEqual(abierto["n"], 1)

    def test_init_omite_tenant_demo_con_base_operativa(self):
        llamados = []

        def fake_module(slug):
            llamados.append(slug)
            return SimpleNamespace(NOMBRE_DB="/root/demo/erp_demo.db", inicializar_db=lambda: llamados.append("init"))

        tenants = [
            {"slug": "demo", "erp_app": "demo", "db": "/root/erp_concepcion_v6.db"},
            {"slug": "globalgap", "erp_app": "demo", "db": "/root/globalgap/erp_globalgap.db"},
        ]
        with patch.object(erp_loader, "list_tenants", return_value=tenants), patch.object(
            erp_loader, "get_erp_module_for", side_effect=fake_module
        ):
            erp_loader.init_erp_db()
        self.assertEqual(llamados, ["globalgap", "init"])


if __name__ == "__main__":
    unittest.main()
