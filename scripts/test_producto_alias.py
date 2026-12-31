"""EVOLUTION SL de la factura Topagro corresponde a EVOLUTION FIFTY."""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from demo_web.services.producto_alias import nombre_producto_bodega  # noqa: E402


class ProductoAliasTest(unittest.TestCase):
    def test_evolution_sl_es_evolution_fifty(self):
        self.assertEqual(nombre_producto_bodega("EVOLUTION SL (020)"), "EVOLUTION FIFTY")
        self.assertEqual(nombre_producto_bodega("evolution sl"), "EVOLUTION FIFTY")
        self.assertEqual(nombre_producto_bodega("EVOLUTION FIFTY"), "EVOLUTION FIFTY")
        self.assertEqual(nombre_producto_bodega("EXIREL"), "EXIREL")


if __name__ == "__main__":
    unittest.main()
