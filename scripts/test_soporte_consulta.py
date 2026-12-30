"""El administrador del tenant de prueba puede abrir una consulta de soporte."""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class SoporteConsultaTest(unittest.TestCase):
    def test_admin_del_tenant_puede_consultar(self):
        with open(
            os.path.join(ROOT, "demo_web", "services", "native", "soporte.py"),
            encoding="utf-8",
        ) as fh:
            soporte = fh.read()
        with open(
            os.path.join(ROOT, "demo_web", "templates", "modules", "soporte.html"),
            encoding="utf-8",
        ) as fh:
            html = fh.read()
        self.assertNotIn("Como administrador, gestione y responda tickets", soporte)
        self.assertNotIn("if demo.es_admin():", soporte)
        self.assertIn("Enviar ticket", html)
        self.assertIn("Describa el problema", html)
        self.assertNotIn("{% if es_admin %}", html)


if __name__ == "__main__":
    unittest.main()
