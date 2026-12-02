"""Cuenta de obra: una cotización sin IVA imputa el total de la factura."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "riomaipo_vps"))

from rmweb.core import cotizacion_sin_iva, monto_imputable_factura


class CuentaObraSinIvaTest(unittest.TestCase):
    def test_cotizacion_con_porcentaje_cero_es_sin_iva(self):
        self.assertTrue(cotizacion_sin_iva(0, 0))
        self.assertTrue(cotizacion_sin_iva(0.0, 0))

    def test_cotizacion_antigua_sin_iva_guardado(self):
        self.assertTrue(cotizacion_sin_iva(None, 0))
        self.assertTrue(cotizacion_sin_iva("", 0))

    def test_cotizacion_con_iva_imputa_neto(self):
        self.assertFalse(cotizacion_sin_iva(19, 45486))
        self.assertFalse(cotizacion_sin_iva(None, 45486))

    def test_facturas_de_cot_29_y_30_usan_el_total(self):
        self.assertEqual(monto_imputable_factura(49198, 58546, True), 58546)
        self.assertEqual(monto_imputable_factura(29068, 34591, True), 34591)
        self.assertEqual(monto_imputable_factura(159647, 189980, True), 189980)

    def test_boleta_y_total_ya_imputado_no_cambian(self):
        self.assertEqual(monto_imputable_factura(35000, 35000, True), 35000)
        self.assertEqual(monto_imputable_factura(36347, 43253, True), 43253)

    def test_cotizacion_con_iva_sigue_en_el_neto(self):
        self.assertEqual(monto_imputable_factura(159647, 189980, False), 159647)


if __name__ == "__main__":
    unittest.main()
