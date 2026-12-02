"""Cada guardado de una cotización ya enviada sube la V, aunque el formulario traiga otro número."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "riomaipo_vps"))

from rmweb.core import version_al_guardar


class VersionAutomaticaTest(unittest.TestCase):
    def test_editar_sube_aunque_el_formulario_repita_el_numero(self):
        self.assertEqual(
            version_al_guardar("3", "3", editando=True, estado="aprobada", estado_anterior="aprobada"),
            "4",
        )

    def test_editar_ignora_un_numero_escrito_a_mano(self):
        self.assertEqual(
            version_al_guardar("3", "9", editando=True, estado="aprobada", estado_anterior="aprobada"),
            "4",
        )
        self.assertEqual(
            version_al_guardar("2", "3", editando=True, estado="aprobada", estado_anterior="aprobada"),
            "3",
        )

    def test_salir_de_borrador_empieza_en_uno(self):
        self.assertEqual(
            version_al_guardar("borrador", "borrador", editando=True, estado="enviada", estado_anterior="borrador"),
            "1",
        )

    def test_borrador_no_numera(self):
        self.assertEqual(
            version_al_guardar("borrador", "4", editando=True, estado="borrador", estado_anterior="borrador"),
            "borrador",
        )
        self.assertEqual(
            version_al_guardar(None, None, editando=False, estado="borrador"),
            "borrador",
        )

    def test_nueva_enviada_parte_en_uno(self):
        self.assertEqual(
            version_al_guardar(None, "7", editando=False, estado="enviada"),
            "1",
        )


if __name__ == "__main__":
    unittest.main()
