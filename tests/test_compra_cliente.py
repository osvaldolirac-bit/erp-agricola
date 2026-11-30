"""Un cliente activo se puede elegir al registrar una compra."""
from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "riomaipo_vps"))

from rmweb import core  # noqa: E402


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        """
        CREATE TABLE proveedores (
            id INTEGER PRIMARY KEY,
            rut TEXT, razon_social TEXT, contacto TEXT, telefono TEXT,
            email TEXT, direccion TEXT, activo INTEGER, creado_en TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE clientes (
            id INTEGER PRIMARY KEY,
            rut TEXT, razon_social TEXT, contacto TEXT, telefono TEXT,
            email TEXT, direccion TEXT, comuna TEXT, activo INTEGER, creado_en TEXT
        )
        """
    )
    return db


class CompraClienteTest(unittest.TestCase):
    def test_easy_aparece_entre_los_clientes_de_la_compra(self):
        db = _db()
        db.execute(
            "INSERT INTO proveedores (rut, razon_social, activo) VALUES ('1-9', 'LUIS AROS', 1)"
        )
        db.execute(
            """
            INSERT INTO clientes (rut, razon_social, contacto, telefono, email, direccion, activo)
            VALUES ('76568660-1', 'EASY RETAIL SA', 'Ana', '1', 'a@b.cl', 'Local 1', 1)
            """
        )
        proveedores, clientes = core.contrapartes_compra(db)
        self.assertEqual([r["razon_social"] for r in proveedores], ["LUIS AROS"])
        self.assertEqual([r["razon_social"] for r in clientes], ["EASY RETAIL SA"])

    def test_elegir_el_cliente_lo_guarda_como_proveedor(self):
        db = _db()
        db.execute(
            """
            INSERT INTO clientes (rut, razon_social, contacto, telefono, email, direccion, activo)
            VALUES ('76.568.660-1', 'EASY RETAIL SA', 'Ana', '1', 'a@b.cl', 'Local 1', 1)
            """
        )
        pid = core.resolver_proveedor_compra(db, "c-1")
        row = db.execute("SELECT * FROM proveedores WHERE id=?", (pid,)).fetchone()
        self.assertEqual(row["razon_social"], "EASY RETAIL SA")
        self.assertEqual(row["rut"], "76.568.660-1")
        self.assertEqual(row["contacto"], "Ana")
        self.assertEqual(core.resolver_proveedor_compra(db, "c-1"), pid)
        _, clientes = core.contrapartes_compra(db)
        self.assertEqual(clientes, [])

    def test_un_proveedor_conocido_sigue_siendo_su_id(self):
        db = _db()
        db.execute(
            "INSERT INTO proveedores (rut, razon_social, activo) VALUES ('1-9', 'HUAFA', 1)"
        )
        self.assertEqual(core.resolver_proveedor_compra(db, "1"), 1)
        self.assertEqual(core.resolver_proveedor_compra(db, ""), 0)


if __name__ == "__main__":
    unittest.main()
