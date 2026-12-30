"""LC recupera Administración y no muestra Soporte. Los tenant demo sí lo muestran."""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from demo_web.auth.decorators import ajustar_menu_tenant, tenant_demo_con_soporte  # noqa: E402
from demo_web.services.erp_compat import patch_erp_module  # noqa: E402


class _Erp:
    ROLES_USUARIO = ("admin", "operador", "certificacion", "lector")

    def es_admin(self):
        return False


class MenuTenantTest(unittest.TestCase):
    def test_lc_admin_ve_administracion_sin_soporte(self):
        opts = {
            "🏠 DASHBOARD": "DASHBOARD",
            "🎫 SOPORTE": "Soporte",
            "📖 MANUAL": "Manual",
        }
        menu = ajustar_menu_tenant(opts, "concepcion", "admin")
        self.assertIn("Administracion", menu.values())
        self.assertNotIn("Soporte", menu.values())

    def test_lc_operador_tampoco_ve_soporte(self):
        opts = {"🏠 DASHBOARD": "DASHBOARD", "🎫 SOPORTE": "Soporte"}
        menu = ajustar_menu_tenant(opts, "concepcion", "operador")
        self.assertNotIn("Soporte", menu.values())
        self.assertNotIn("Administracion", menu.values())

    def test_prueba_y_demo_muestran_soporte(self):
        opts = {"🏠 DASHBOARD": "DASHBOARD", "⚙️ ADMINISTRACIÓN": "Administracion"}
        for slug in ("demo", "prueba-1ce7a30da9", "prueba-futuro"):
            self.assertTrue(tenant_demo_con_soporte(slug))
            menu = ajustar_menu_tenant(opts, slug, "admin_cliente")
            self.assertIn("Soporte", menu.values())
            self.assertIn("Administracion", menu.values())

    def test_rol_demo_en_lc_queda_como_admin(self):
        erp = _Erp()
        patch_erp_module(erp, "concepcion")
        self.assertEqual(erp.normalizar_rol_usuario("super_admin"), "admin")
        self.assertEqual(erp.normalizar_rol_usuario("admin_cliente"), "admin")
        self.assertEqual(erp.normalizar_rol_usuario("admin"), "admin")
        self.assertEqual(erp.normalizar_rol_usuario("operador"), "operador")


if __name__ == "__main__":
    unittest.main()
