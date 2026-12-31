"""Liquidación mensual lee la columna Líquido de Remuneraciones."""
from __future__ import annotations

import os
import sqlite3
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from demo_web.services.native.rrhh import _liquido_columna_remuneraciones  # noqa: E402


class LiquidacionLiquidoTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(
            """
            CREATE TABLE personal (id INTEGER PRIMARY KEY, nombre TEXT, estado TEXT);
            CREATE TABLE remuneraciones_fichas (
                trabajador_id INTEGER, sueldo_pactado REAL
            );
            CREATE TABLE remuneracion_mes (
                trabajador_id INTEGER, mes TEXT, anio INTEGER,
                liquido_ganado REAL, suple REAL, descuento_prestamo REAL
            );
            INSERT INTO personal VALUES (14, 'Ariel Aguayo Acevedo', 'Activo');
            INSERT INTO remuneraciones_fichas VALUES (14, 500000);
            INSERT INTO remuneracion_mes VALUES (14, '12', 2026, 644000, 300000, 0);
            """
        )

    def tearDown(self):
        self.conn.close()

    def test_lee_la_columna_liquido_y_no_la_proyeccion(self):
        liquido = _liquido_columna_remuneraciones(self.conn, 14, "12", 2026)
        self.assertEqual(liquido, 644000)

    def test_sin_planilla_usa_el_sueldo_de_la_ficha(self):
        liquido = _liquido_columna_remuneraciones(self.conn, 14, "01", 2027)
        self.assertEqual(liquido, 500000)


if __name__ == "__main__":
    unittest.main()
