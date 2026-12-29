"""La clave de prueba sale solo al usuario. El admin recibe avisos sin clave."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "riomaipo_vps"))

CLAVE = "clave-secreta-prueba"


class AvisoPruebaMailTest(unittest.TestCase):
    def test_agricola_clave_solo_en_mail_del_usuario(self):
        from demo_web.demo_probar import (
            html_aviso_admin_creacion,
            html_aviso_admin_ingreso,
        )

        aviso = html_aviso_admin_creacion(
            email="nuevo@example.com",
            fecha_expira="2027-01-28",
            dias=30,
            nombre="Ana Prueba",
            telefono="+56911111111",
        )
        ingreso = html_aviso_admin_ingreso(email="nuevo@example.com", nombre="Ana Prueba")
        self.assertNotIn(CLAVE, aviso)
        self.assertNotIn("Clave", aviso)
        self.assertNotIn("Contraseña", aviso)
        self.assertIn("nuevo@example.com", aviso)
        self.assertIn("Ana Prueba", aviso)
        self.assertNotIn(CLAVE, ingreso)
        self.assertIn("nuevo@example.com", ingreso)

    def test_comercial_clave_solo_al_usuario(self):
        from rmweb.demo_invitacion import (
            html_aviso_admin_creacion,
            html_invitacion_usuario,
        )

        usuario = html_invitacion_usuario(
            email="nuevo@example.com",
            password_plain=CLAVE,
            rol="Administrador",
            fecha_expira="2027-01-28",
            dias=30,
        )
        admin = html_aviso_admin_creacion(
            email="nuevo@example.com",
            rol="Administrador",
            fecha_expira="2027-01-28",
            dias=30,
            nombre="Ana Prueba",
            telefono="+56911111111",
        )
        self.assertIn(CLAVE, usuario)
        self.assertNotIn(CLAVE, admin)
        self.assertNotIn("Contraseña", admin)
        self.assertIn("nuevo@example.com", admin)

    def test_comercial_envio_separa_destinatarios(self):
        from rmweb import demo_invitacion

        enviados = []

        def fake_send(asunto, html, destinatarios):
            enviados.append((asunto, html, list(destinatarios)))
            return True

        with patch.object(demo_invitacion, "html_mail_sender", return_value=fake_send):
            ok, _msg = demo_invitacion.enviar_correo_invitacion_demo(
                secrets_path="",
                email="nuevo@example.com",
                password_plain=CLAVE,
                rol="Administrador",
                admin_email="admin@example.com",
                fecha_expira="2027-01-28",
                dias=30,
                nombre="Ana Prueba",
            )
        self.assertTrue(ok)
        self.assertEqual(len(enviados), 2)
        user_mail = next(item for item in enviados if item[2] == ["nuevo@example.com"])
        admin_mail = next(item for item in enviados if item[2] == ["admin@example.com"])
        self.assertIn(CLAVE, user_mail[1])
        self.assertNotIn(CLAVE, admin_mail[1])
        self.assertNotIn("Copia", admin_mail[0])
        self.assertIn("Nuevo usuario de prueba", admin_mail[0])

    def test_agricola_primer_ingreso_no_repite(self):
        from demo_web import demo_probar

        with tempfile.TemporaryDirectory() as tmp:
            os.environ["ERP_STATUS_DIR"] = tmp
            db = os.path.join(tmp, "demo.db")
            import sqlite3

            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE usuarios (email TEXT, fecha_expira TEXT)"
            )
            conn.execute(
                "INSERT INTO usuarios (email, fecha_expira) VALUES (?, ?)",
                ("nuevo@example.com", "2027-01-28"),
            )
            conn.commit()
            conn.close()
            secrets = os.path.join(tmp, "secrets.toml")
            with open(secrets, "w", encoding="utf-8") as fh:
                fh.write(
                    "[gmail_smtp]\n"
                    "correo_emisor = emisor@example.com\n"
                    "correo_receptor = admin@example.com\n"
                    "clave_application = no-usar\n"
                )
            enviados = []

            def fake_smtp(secrets_path, *, to, subject, html):
                enviados.append((to, subject, html))
                return True

            with patch.object(demo_probar, "_smtp_send", side_effect=fake_smtp):
                primero = demo_probar.avisar_primer_ingreso_prueba(
                    secrets_path=secrets,
                    db_path=db,
                    email="nuevo@example.com",
                )
                segundo = demo_probar.avisar_primer_ingreso_prueba(
                    secrets_path=secrets,
                    db_path=db,
                    email="nuevo@example.com",
                )
            self.assertTrue(primero)
            self.assertFalse(segundo)
            self.assertEqual(len(enviados), 1)
            self.assertEqual(enviados[0][0], "admin@example.com")
            self.assertNotIn(CLAVE, enviados[0][2])
            self.assertNotIn("Clave", enviados[0][2])


if __name__ == "__main__":
    unittest.main()
