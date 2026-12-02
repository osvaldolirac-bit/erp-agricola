"""Una cotización puede guardarse con 0% de gastos generales y 0% de utilidad."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "riomaipo_vps"))

from rmweb.core import calc_cotizacion_totales, pct_formulario


class PctFormularioTest(unittest.TestCase):
    def test_recuadro_vacio_es_cero(self):
        self.assertEqual(pct_formulario("", 5), 0.0)
        self.assertEqual(pct_formulario("  ", 15), 0.0)

    def test_campo_ausente_conserva_el_parametro(self):
        self.assertEqual(pct_formulario(None, 5), 5.0)
        self.assertEqual(pct_formulario(None, 15), 15.0)

    def test_cero_explicito_no_vuelve_al_defecto(self):
        self.assertEqual(pct_formulario("0", 5), 0.0)
        self.assertEqual(pct_formulario("0,0", 15), 0.0)
        self.assertEqual(pct_formulario(0, 5), 0.0)
        self.assertEqual(pct_formulario(0.0, 15), 0.0)

    def test_porcentaje_con_coma(self):
        self.assertEqual(pct_formulario("7,5", 5), 7.5)

    def test_texto_invalido_o_negativo_queda_en_cero(self):
        self.assertEqual(pct_formulario("sin", 15), 0.0)
        self.assertEqual(pct_formulario("-3", 5), 0.0)

    def test_totales_sin_gastos_generales_ni_utilidad(self):
        tots = calc_cotizacion_totales(239400, 0, 0, 0.19)
        self.assertEqual(tots["gg_monto"], 0)
        self.assertEqual(tots["utilidad_monto"], 0)
        self.assertEqual(tots["valor_neto"], 239400)
        self.assertEqual(tots["iva"], 45486)
        self.assertEqual(tots["total"], 284886)


if __name__ == "__main__":
    unittest.main()
