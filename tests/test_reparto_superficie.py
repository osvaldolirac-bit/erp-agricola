"""El Espino reparte un gasto según las hectáreas, no en partes iguales."""

import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from demo_web.services.native._helpers import reparto_por_superficie


class RepartoSuperficieTest(unittest.TestCase):
    def test_gasto_carlos_lira_sigue_las_hectareas(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE prorrateo_cc (centro_costo TEXT, superficie_ha REAL)"
        )
        conn.executemany(
            "INSERT INTO prorrateo_cc VALUES (?, ?)",
            [("ROYAL DOWN", 1.5), ("SWEET ARYANA", 1.0), ("SANTINA", 4.5)],
        )
        partes = dict(
            reparto_por_superficie(
                conn,
                ["ROYAL DOWN", "SWEET ARYANA", "SANTINA"],
                3942500,
            )
        )
        self.assertEqual(partes["ROYAL DOWN"], 844821.43)
        self.assertEqual(partes["SWEET ARYANA"], 563214.29)
        self.assertEqual(partes["SANTINA"], 2534464.28)
        self.assertEqual(sum(partes.values()), 3942500)


if __name__ == "__main__":
    unittest.main()
