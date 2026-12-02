"""Al cambiar el total de una cotización aprobada, la CxC toma ese total."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "riomaipo_vps"))

from rmweb.core import saldos_cuenta


class SaldosCuentaTest(unittest.TestCase):
    def test_cot29_sin_abonos_toma_el_total_nuevo(self):
        self.assertEqual(saldos_cuenta(960005, 0), (960005.0, 0.0, 960005.0, "pendiente"))

    def test_con_abono_parcial_el_saldo_es_la_diferencia(self):
        self.assertEqual(saldos_cuenta(100000, 40000), (100000.0, 40000.0, 60000.0, "parcial"))

    def test_total_igual_a_lo_abonado_queda_pagada(self):
        self.assertEqual(saldos_cuenta(100000, 100000), (100000.0, 100000.0, 0.0, "pagado"))

    def test_no_baja_el_total_bajo_lo_ya_abonado(self):
        self.assertIsNone(saldos_cuenta(50000, 80000))


if __name__ == "__main__":
    unittest.main()
