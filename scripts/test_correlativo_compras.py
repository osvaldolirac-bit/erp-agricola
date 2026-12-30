"""Correlativo de compras: mes de archivo libre, factura 33 y ND 56."""
from __future__ import annotations

import os
import sqlite3
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from demo_web.services.native.compras import (  # noqa: E402
    _correlativo_duplicado,
    _lleva_correlativo,
    _normalizar_correlativo_mensual,
    _siguiente_correlativo_interno,
)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(
        """
        CREATE TABLE facturas (
            id INTEGER PRIMARY KEY,
            nro_documento TEXT,
            folio_interno TEXT,
            razon_social TEXT,
            fecha_compra TEXT,
            tipo_documento TEXT
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO facturas
            (id, nro_documento, folio_interno, razon_social, fecha_compra, tipo_documento)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (1, "100", "8/12", "La Concepción", "2026-12-02", "33"),
            (2, "2780", "", "La Concepción", "2026-11-30", "33"),
            (3, "B1", "", "La Concepción", "2026-12-22", "39"),
            (4, "ND1", "3/12", "Carlos Lira", "2026-12-10", "56"),
            (5, "200", "1/12", "Carlos Lira", "2026-12-17", "33"),
        ],
    )
    conn.commit()
    return conn


class CorrelativoComprasTest(unittest.TestCase):
    def test_factura_noviembre_acepta_correlativo_de_diciembre(self):
        folio, err = _normalizar_correlativo_mensual("9/12", "2026-11-30")
        self.assertIsNone(err)
        self.assertEqual(folio, "9/12")

    def test_numero_suelto_sigue_el_mes_de_la_factura(self):
        folio, err = _normalizar_correlativo_mensual("4", "2026-11-30")
        self.assertIsNone(err)
        self.assertEqual(folio, "4/11")

    def test_factura_33_y_nd_llevan_correlativo(self):
        self.assertTrue(_lleva_correlativo("33", "2780"))
        self.assertTrue(_lleva_correlativo("56", "ND1"))
        self.assertFalse(_lleva_correlativo("39", "B1"))
        self.assertFalse(_lleva_correlativo("41", "B2"))
        self.assertFalse(_lleva_correlativo("61", "NC1"))
        self.assertFalse(_lleva_correlativo("34", "F34"))
        self.assertFalse(_lleva_correlativo("INT", "INT-20261130-01"))

    def test_siguiente_cuenta_el_correlativo_de_la_nd(self):
        conn = _conn()
        self.assertEqual(
            _siguiente_correlativo_interno(conn, "Carlos Lira", "2026-12-15"),
            "4/12",
        )
        conn.close()

    def test_siguiente_diciembre_cuenta_factura_de_noviembre_archivada_en_diciembre(self):
        conn = _conn()
        conn.execute("UPDATE facturas SET folio_interno='9/12' WHERE id=2")
        conn.commit()
        self.assertEqual(
            _siguiente_correlativo_interno(conn, "La Concepción", "2026-12-15"),
            "10/12",
        )
        conn.close()

    def test_duplicado_mira_el_mes_del_correlativo(self):
        conn = _conn()
        conn.execute("UPDATE facturas SET folio_interno='9/12' WHERE id=2")
        conn.commit()
        self.assertIsNotNone(
            _correlativo_duplicado(conn, "9/12", "La Concepción", 0, "2026-12-20")
        )
        self.assertIsNone(
            _correlativo_duplicado(conn, "9/11", "La Concepción", 2, "2026-11-30")
        )
        conn.close()


if __name__ == "__main__":
    unittest.main()
