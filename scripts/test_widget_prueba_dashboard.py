"""El Dashboard de un tenant de prueba muestra los días restantes."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class WidgetPruebaDashboardTest(unittest.TestCase):
    def test_dias_restantes_y_widget_del_tenant(self):
        from flask import Flask

        from demo_web.demo_probar import dias_restantes_prueba, hoy_chile
        from demo_web.services.widget_prueba import contexto_widget_prueba
        from demo_web.tenants_prueba import fecha_expira_de_slug

        hoy = hoy_chile()
        vence = (hoy + timedelta(days=30)).isoformat()
        self.assertEqual(dias_restantes_prueba(vence, hoy), 30)
        self.assertEqual(dias_restantes_prueba(hoy.isoformat(), hoy), 0)
        self.assertIsNone(dias_restantes_prueba(""))

        with tempfile.TemporaryDirectory() as tmp:
            os.environ["ERP_STATUS_DIR"] = tmp
            registro = {
                "prueba-abc": {
                    "fecha_expira": vence,
                    "db": os.path.join(tmp, "prueba.db"),
                }
            }
            with open(os.path.join(tmp, "tenants_prueba_agricola.json"), "w", encoding="utf-8") as fh:
                import json

                json.dump(registro, fh)
            self.assertEqual(fecha_expira_de_slug("prueba-abc"), vence)

            conn = sqlite3.connect(":memory:")
            conn.execute(
                "CREATE TABLE usuarios (email TEXT, rol TEXT, fecha_expira TEXT)"
            )
            conn.execute(
                "INSERT INTO usuarios VALUES (?, ?, ?)",
                ("invitado@example.com", "admin_cliente", vence),
            )
            conn.execute(
                "INSERT INTO usuarios VALUES (?, ?, ?)",
                ("consola@example.com", "super_admin", None),
            )

            app = Flask(__name__)
            app.secret_key = "test"
            with app.test_request_context("/"):
                from flask import session

                session["tenant_slug"] = "prueba-abc"
                widget = contexto_widget_prueba(conn, "invitado@example.com", "admin_cliente")[
                    "prueba_widget"
                ]
                self.assertIsNotNone(widget)
                self.assertEqual(widget["dias"], 30)
                self.assertEqual(widget["etiqueta"], "días restantes")
                self.assertIn("Vence el", widget["meta"])

                consola = contexto_widget_prueba(conn, "consola@example.com", "super_admin")[
                    "prueba_widget"
                ]
                self.assertIsNotNone(consola)
                self.assertEqual(consola["dias"], 30)

                session["tenant_slug"] = "concepcion"
                lc = contexto_widget_prueba(conn, "invitado@example.com", "admin")
                self.assertIsNone(lc["prueba_widget"])

                session["tenant_slug"] = "demo"
                demo = contexto_widget_prueba(conn, "invitado@example.com", "admin_cliente")[
                    "prueba_widget"
                ]
                self.assertIsNotNone(demo)
                self.assertEqual(demo["dias"], 30)

                permanente = contexto_widget_prueba(
                    conn, "demo@erpmaster.cl", "admin_cliente"
                )
                self.assertIsNone(permanente["prueba_widget"])
            conn.close()


if __name__ == "__main__":
    unittest.main()
