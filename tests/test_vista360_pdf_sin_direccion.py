"""El PDF de Vista 360 no imprime la dirección de la empresa."""

import re
import sys
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "riomaipo_vps"))

from rmweb.core import estado_cuenta_pdf_bytes


def _texto_pdf(data: bytes) -> str:
    partes = []
    for bloque in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            partes.append(zlib.decompress(bloque).decode("latin-1"))
        except zlib.error:
            partes.append(bloque.decode("latin-1", "replace"))
    return "".join(partes)


class Vista360PdfTest(unittest.TestCase):
    def test_estado_de_cuenta_omite_el_sauce(self):
        pdf = estado_cuenta_pdf_bytes(
            {"razon_social": "Cliente Prueba", "rut": "1-9", "telefono": "", "email": ""},
            [],
            [],
            [],
            0,
            {
                "razon_social": "Constructora Rio Maipo S.A.",
                "rut": "76.073.876-K",
                "telefono": "56990798992",
                "email": "osvaldolira@constructorariomaipo.cl",
                "direccion": "Parcela El Sauce lote 4, Paine",
            },
        )
        texto = _texto_pdf(pdf)
        self.assertIn("Estado de cuenta", texto)
        self.assertNotIn("Sauce", texto)
        self.assertNotIn("lote 4", texto)


if __name__ == "__main__":
    unittest.main()
