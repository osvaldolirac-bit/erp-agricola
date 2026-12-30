"""El tenant de prueba no aparece en Cambiar empresa para el dueño."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class PruebaSinCambioEmpresaTest(unittest.TestCase):
    def test_dueno_no_ve_el_tenant_de_prueba(self):
        from demo_web.auth.tenant_access import (
            other_tenant_switch_options,
            tenant_visible_en_cambio,
        )

        with tempfile.TemporaryDirectory() as tmp:
            os.environ["ERP_STATUS_DIR"] = tmp
            registro = {
                "prueba-abc": {
                    "email": "invitado@example.com",
                    "nombre": "Juan Perez Maquena",
                }
            }
            with open(os.path.join(tmp, "tenants_prueba_agricola.json"), "w", encoding="utf-8") as fh:
                json.dump(registro, fh)

            self.assertFalse(
                tenant_visible_en_cambio("osvaldolira@laconcepcion.cl", "prueba-abc")
            )
            self.assertTrue(
                tenant_visible_en_cambio("invitado@example.com", "prueba-abc")
            )
            self.assertTrue(
                tenant_visible_en_cambio("osvaldolira@laconcepcion.cl", "concepcion")
            )

            accessible = [
                {"slug": "concepcion", "nombre": "La Concepción"},
                {"slug": "espino", "nombre": "El Espino"},
                {"slug": "demo", "nombre": "Demo"},
                {"slug": "prueba-abc", "nombre": "Prueba · Juan Perez Maquena"},
            ]
            opts = other_tenant_switch_options(
                accessible, "concepcion", "osvaldolira@laconcepcion.cl"
            )
            self.assertEqual([t["slug"] for t in opts], ["espino", "demo"])

            propios = other_tenant_switch_options(
                [{"slug": "prueba-abc", "nombre": "Prueba"}],
                "prueba-abc",
                "invitado@example.com",
            )
            self.assertEqual(propios, [])


if __name__ == "__main__":
    unittest.main()
