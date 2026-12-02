"""Al cambiar el total de una cotización aprobada, la CxC toma ese total."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "riomaipo_vps"))

from rmweb.core import cuenta_doc_factura_display, nombre_visible_cotizacion, saldos_cuenta


class SaldosCuentaTest(unittest.TestCase):
    def test_cot29_sin_abonos_toma_el_total_nuevo(self):
        self.assertEqual(saldos_cuenta(960005, 0), (960005.0, 0.0, 960005.0, "pendiente"))

    def test_con_abono_parcial_el_saldo_es_la_diferencia(self):
        self.assertEqual(saldos_cuenta(100000, 40000), (100000.0, 40000.0, 60000.0, "parcial"))

    def test_total_igual_a_lo_abonado_queda_pagada(self):
        self.assertEqual(saldos_cuenta(100000, 100000), (100000.0, 100000.0, 0.0, "pagado"))

    def test_no_baja_el_total_bajo_lo_ya_abonado(self):
        self.assertIsNone(saldos_cuenta(50000, 80000))

    def test_la_cuenta_muestra_la_misma_v_que_la_cotizacion(self):
        doc, factura = cuenta_doc_factura_display(
            {
                "cot_folio": "COT-32_2026",
                "cot_version": "3",
                "cot_estado": "aprobada",
                "documento": "EP-0024",
                "num_factura": "261",
                "concepto": "",
            }
        )
        self.assertEqual(doc, "V3 COT-32_2026")
        self.assertEqual(factura, "261")
        self.assertEqual(
            nombre_visible_cotizacion("COT-32_2026", "3", "aprobada", "ARRIENDO", "ANDAMIOS"),
            "V3 COT-32_2026 · ARRIENDO · ANDAMIOS",
        )


if __name__ == "__main__":
    unittest.main()
