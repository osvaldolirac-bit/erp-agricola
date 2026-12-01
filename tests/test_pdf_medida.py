import unittest

from demo_web.services.pdf_medida import es_columna_medida, fmt_medida


class PdfMedidaTests(unittest.TestCase):
    def test_hectareas_conservan_el_decimal(self):
        self.assertEqual(fmt_medida(4.5), "4,5")
        self.assertEqual(fmt_medida("4.5"), "4,5")
        self.assertEqual(fmt_medida(1.5), "1,5")
        self.assertEqual(fmt_medida(2.5), "2,5")
        self.assertEqual(fmt_medida(1), "1")
        self.assertEqual(fmt_medida(4.0), "4")

    def test_vacio_no_se_vuelve_cero(self):
        self.assertEqual(fmt_medida(""), "")
        self.assertEqual(fmt_medida(None), "")
        self.assertEqual(fmt_medida("—"), "")
        self.assertEqual(fmt_medida("4,5"), "4,5")

    def test_solo_la_columna_de_superficie(self):
        self.assertTrue(es_columna_medida("Ha"))
        self.assertTrue(es_columna_medida("Horas"))
        self.assertTrue(es_columna_medida("m3"))
        self.assertFalse(es_columna_medida("Valor tractor $/ha"))
        self.assertFalse(es_columna_medida("Total"))
        self.assertFalse(es_columna_medida("Total tractor"))


if __name__ == "__main__":
    unittest.main()
