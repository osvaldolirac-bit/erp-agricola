"""Integración Mercado Libre / Mercado Pago — Comercial."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone, timedelta
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ML_API = "https://api.mercadolibre.com"
MP_API = "https://api.mercadopago.com"


def _hora_chile() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/Santiago"))
    except Exception:
        return datetime.now(timezone.utc) - timedelta(hours=4)


def ensure_ml_schema(c: sqlite3.Connection) -> None:
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS ml_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            mp_access_token TEXT DEFAULT '',
            mp_public_key TEXT DEFAULT '',
            ml_client_id TEXT DEFAULT '',
            ml_client_secret TEXT DEFAULT '',
            ml_access_token TEXT DEFAULT '',
            ml_refresh_token TEXT DEFAULT '',
            ml_user_id TEXT DEFAULT '',
            ml_nickname TEXT DEFAULT '',
            ml_email TEXT DEFAULT '',
            sitio TEXT DEFAULT 'MLC',
            facturacion_via TEXT DEFAULT 'mercadopago',
            activo INTEGER DEFAULT 0,
            ultimo_test_ok INTEGER DEFAULT 0,
            ultimo_test_msg TEXT DEFAULT '',
            ultimo_test_en TEXT DEFAULT '',
            actualizado_en TEXT DEFAULT ''
        )
        """
    )
    row = c.execute("SELECT id FROM ml_config WHERE id=1").fetchone()
    if not row:
        c.execute(
            """
            INSERT INTO ml_config (id, sitio, facturacion_via, activo, actualizado_en)
            VALUES (1, 'MLC', 'mercadopago', 0, ?)
            """,
            (_hora_chile().strftime("%Y-%m-%d %H:%M:%S"),),
        )
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS ml_ordenes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ml_order_id TEXT UNIQUE,
            ml_pack_id TEXT DEFAULT '',
            status TEXT DEFAULT '',
            status_detail TEXT DEFAULT '',
            buyer_nick TEXT DEFAULT '',
            buyer_id TEXT DEFAULT '',
            total REAL DEFAULT 0,
            currency TEXT DEFAULT 'CLP',
            date_created TEXT DEFAULT '',
            date_closed TEXT DEFAULT '',
            items_json TEXT DEFAULT '[]',
            raw_json TEXT DEFAULT '',
            erp_cuenta_id INTEGER,
            erp_cot_id INTEGER,
            sync_en TEXT DEFAULT '',
            notas TEXT DEFAULT ''
        )
        """
    )
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS ml_pagos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mp_payment_id TEXT UNIQUE,
            ml_order_id TEXT DEFAULT '',
            status TEXT DEFAULT '',
            status_detail TEXT DEFAULT '',
            payment_type TEXT DEFAULT '',
            payment_method TEXT DEFAULT '',
            transaction_amount REAL DEFAULT 0,
            net_received REAL DEFAULT 0,
            currency TEXT DEFAULT 'CLP',
            payer_email TEXT DEFAULT '',
            date_approved TEXT DEFAULT '',
            date_created TEXT DEFAULT '',
            external_reference TEXT DEFAULT '',
            raw_json TEXT DEFAULT '',
            erp_abono_id INTEGER,
            sync_en TEXT DEFAULT '',
            notas TEXT DEFAULT ''
        )
        """
    )
    c.commit()


def get_config(c: sqlite3.Connection) -> dict[str, Any]:
    ensure_ml_schema(c)
    row = c.execute("SELECT * FROM ml_config WHERE id=1").fetchone()
    if row is None:
        return {}
    if isinstance(row, sqlite3.Row):
        return {k: row[k] for k in row.keys()}
    cols = [d[0] for d in c.execute("PRAGMA table_info(ml_config)").fetchall()]
    # fallback if not Row factory
    return {}


def get_config_dict(c: sqlite3.Connection) -> dict[str, Any]:
    ensure_ml_schema(c)
    c.row_factory = sqlite3.Row
    row = c.execute("SELECT * FROM ml_config WHERE id=1").fetchone()
    if not row:
        return {}
    return {k: row[k] for k in row.keys()}


def save_config(c: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    ensure_ml_schema(c)
    cur = get_config_dict(c)
    fields = [
        "mp_access_token",
        "mp_public_key",
        "ml_client_id",
        "ml_client_secret",
        "ml_access_token",
        "ml_refresh_token",
        "ml_user_id",
        "ml_nickname",
        "ml_email",
        "sitio",
        "facturacion_via",
        "activo",
    ]
    vals = {}
    for f in fields:
        if f in data:
            vals[f] = data[f]
        else:
            vals[f] = cur.get(f) or (0 if f == "activo" else "")
    vals["actualizado_en"] = _hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    c.execute(
        """
        UPDATE ml_config SET
            mp_access_token=?, mp_public_key=?,
            ml_client_id=?, ml_client_secret=?,
            ml_access_token=?, ml_refresh_token=?,
            ml_user_id=?, ml_nickname=?, ml_email=?,
            sitio=?, facturacion_via=?, activo=?,
            actualizado_en=?
        WHERE id=1
        """,
        (
            str(vals.get("mp_access_token") or "").strip(),
            str(vals.get("mp_public_key") or "").strip(),
            str(vals.get("ml_client_id") or "").strip(),
            str(vals.get("ml_client_secret") or "").strip(),
            str(vals.get("ml_access_token") or "").strip(),
            str(vals.get("ml_refresh_token") or "").strip(),
            str(vals.get("ml_user_id") or "").strip(),
            str(vals.get("ml_nickname") or "").strip(),
            str(vals.get("ml_email") or "").strip(),
            str(vals.get("sitio") or "MLC").strip() or "MLC",
            str(vals.get("facturacion_via") or "mercadopago").strip() or "mercadopago",
            1 if int(vals.get("activo") or 0) else 0,
            vals["actualizado_en"],
        ),
    )
    c.commit()
    return get_config_dict(c)


def mask_secret(val: str | None, keep: int = 6) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= keep * 2:
        return "•" * len(s)
    return s[:keep] + "…" + s[-keep:]


def _http_json(url: str, token: str, timeout: int = 20) -> tuple[bool, Any, str]:
    req = Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "ERPMaster-Comercial/1.0",
        },
        method="GET",
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            data = json.loads(raw) if raw else {}
            return True, data, ""
    except HTTPError as e:
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = str(e)
        return False, None, f"HTTP {e.code}: {body[:240]}"
    except URLError as e:
        return False, None, f"Red: {e.reason}"
    except Exception as e:
        return False, None, str(e)


def effective_ml_token(cfg: dict[str, Any]) -> str:
    """ML token propio, o MP token si es el mismo acceso de la cuenta vendedora."""
    return (cfg.get("ml_access_token") or cfg.get("mp_access_token") or "").strip()


def test_mercadopago(token: str) -> tuple[bool, dict[str, Any], str]:
    token = (token or "").strip()
    if not token:
        return False, {}, "Falta Access Token de Mercado Pago."
    ok, data, err = _http_json(f"{MP_API}/users/me", token)
    if not ok:
        # algunos tokens responden mejor en /v1/payment_methods
        ok2, data2, err2 = _http_json(f"{MP_API}/v1/payment_methods", token)
        if ok2:
            return True, {"payment_methods": len(data2) if isinstance(data2, list) else 0}, "Token MP válido (métodos de pago OK)."
        return False, {}, err or err2
    return True, data if isinstance(data, dict) else {}, "Conexión Mercado Pago OK."


def test_mercadolibre(token: str) -> tuple[bool, dict[str, Any], str]:
    token = (token or "").strip()
    if not token:
        return False, {}, "Falta Access Token de Mercado Libre (o el de MP si es la misma cuenta)."
    ok, data, err = _http_json(f"{ML_API}/users/me", token)
    if not ok:
        return False, {}, err
    return True, data if isinstance(data, dict) else {}, "Conexión Mercado Libre OK."


def run_connection_test(c: sqlite3.Connection) -> dict[str, Any]:
    cfg = get_config_dict(c)
    mp_token = (cfg.get("mp_access_token") or "").strip()
    ml_token = effective_ml_token(cfg)

    result: dict[str, Any] = {
        "mp_ok": False,
        "ml_ok": False,
        "mp_msg": "",
        "ml_msg": "",
        "user": {},
    }

    if mp_token:
        ok, data, msg = test_mercadopago(mp_token)
        result["mp_ok"] = ok
        result["mp_msg"] = msg
        if ok and isinstance(data, dict) and data.get("id"):
            result["user"] = data
    else:
        result["mp_msg"] = "Sin Access Token de Mercado Pago."

    if ml_token:
        ok, data, msg = test_mercadolibre(ml_token)
        result["ml_ok"] = ok
        result["ml_msg"] = msg
        if ok and isinstance(data, dict):
            result["user"] = data or result["user"]
            # persist nickname / id if ML answered
            if data.get("id"):
                c.execute(
                    """
                    UPDATE ml_config SET
                        ml_user_id=?,
                        ml_nickname=COALESCE(NULLIF(?,''), ml_nickname),
                        ml_email=COALESCE(NULLIF(?,''), ml_email)
                    WHERE id=1
                    """,
                    (
                        str(data.get("id") or ""),
                        str(data.get("nickname") or ""),
                        str((data.get("email") or "") if isinstance(data.get("email"), str) else ""),
                    ),
                )
    else:
        result["ml_msg"] = "Sin token ML (usa el de MP si es la misma cuenta vendedora)."

    ok_any = bool(result["mp_ok"] or result["ml_ok"])
    msg = " · ".join(x for x in (result["mp_msg"], result["ml_msg"]) if x)
    c.execute(
        """
        UPDATE ml_config SET
            ultimo_test_ok=?,
            ultimo_test_msg=?,
            ultimo_test_en=?,
            activo=?
        WHERE id=1
        """,
        (
            1 if ok_any else 0,
            msg[:500],
            _hora_chile().strftime("%Y-%m-%d %H:%M:%S"),
            1 if ok_any else int(cfg.get("activo") or 0),
        ),
    )
    c.commit()
    result["ok"] = ok_any
    result["msg"] = msg
    return result


def sync_recent_orders(c: sqlite3.Connection, limit: int = 30) -> dict[str, Any]:
    """Trae órdenes recientes del vendedor desde ML API."""
    cfg = get_config_dict(c)
    token = effective_ml_token(cfg)
    seller = (cfg.get("ml_user_id") or "").strip()
    if not token:
        return {"ok": False, "msg": "Configure y pruebe la conexión primero.", "n": 0}

    if not seller:
        ok, data, err = test_mercadolibre(token)
        if not ok:
            return {"ok": False, "msg": f"No se pudo obtener el usuario ML: {err}", "n": 0}
        seller = str(data.get("id") or "")
        if seller:
            c.execute("UPDATE ml_config SET ml_user_id=? WHERE id=1", (seller,))
            c.commit()
    if not seller:
        return {"ok": False, "msg": "Sin user_id de Mercado Libre.", "n": 0}

    url = f"{ML_API}/orders/search?seller={seller}&sort=date_desc&limit={int(limit)}"
    ok, data, err = _http_json(url, token)
    if not ok:
        err_l = (err or "").lower()
        if "pa_unauthorized" in err_l or "403" in err_l:
            return {
                "ok": False,
                "n": 0,
                "msg": (
                    "Mercado Libre bloqueó la lectura de órdenes (403). "
                    "El Access Token de Mercado Pago alcanza para pagos, pero no para ventas ML. "
                    "Crea una app en developers.mercadolibre.cl, habilita el permiso "
                    "«Ventas y envíos» (lectura), autoriza la cuenta vendedora y pega el "
                    "Access Token de ML en Configuración."
                ),
            }
        return {"ok": False, "msg": err, "n": 0}

    results = data.get("results") if isinstance(data, dict) else None
    if results is None:
        return {"ok": False, "msg": "Respuesta ML sin órdenes.", "n": 0}

    n = 0
    now = _hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    for o in results:
        if not isinstance(o, dict):
            continue
        oid = str(o.get("id") or "")
        if not oid:
            continue
        buyer = o.get("buyer") or {}
        payments = o.get("payments") or []
        total = 0.0
        currency = "CLP"
        for p in payments:
            if isinstance(p, dict):
                try:
                    total += float(p.get("transaction_amount") or 0)
                except Exception:
                    pass
                currency = str(p.get("currency_id") or currency)
        if not total:
            try:
                total = float(o.get("total_amount") or 0)
            except Exception:
                total = 0.0
        items = []
        for it in o.get("order_items") or []:
            if not isinstance(it, dict):
                continue
            item = it.get("item") or {}
            items.append(
                {
                    "title": item.get("title"),
                    "quantity": it.get("quantity"),
                    "unit_price": it.get("unit_price"),
                    "sku": item.get("seller_sku") or item.get("id"),
                }
            )
        c.execute(
            """
            INSERT INTO ml_ordenes (
                ml_order_id, ml_pack_id, status, status_detail, buyer_nick, buyer_id,
                total, currency, date_created, date_closed, items_json, raw_json, sync_en
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(ml_order_id) DO UPDATE SET
                status=excluded.status,
                status_detail=excluded.status_detail,
                total=excluded.total,
                currency=excluded.currency,
                date_closed=excluded.date_closed,
                items_json=excluded.items_json,
                raw_json=excluded.raw_json,
                sync_en=excluded.sync_en
            """,
            (
                oid,
                str(o.get("pack_id") or ""),
                str(o.get("status") or ""),
                str(o.get("status_detail") or ""),
                str(buyer.get("nickname") or ""),
                str(buyer.get("id") or ""),
                float(total or 0),
                currency,
                str(o.get("date_created") or "")[:32],
                str(o.get("date_closed") or "")[:32],
                json.dumps(items, ensure_ascii=False),
                json.dumps(o, ensure_ascii=False)[:50000],
                now,
            ),
        )
        n += 1
    c.commit()
    return {"ok": True, "msg": f"Sincronizadas {n} órdenes desde Mercado Libre.", "n": n}


def sync_recent_payments(c: sqlite3.Connection, limit: int = 30) -> dict[str, Any]:
    """Trae pagos recientes desde Mercado Pago (cuenta que factura)."""
    cfg = get_config_dict(c)
    token = (cfg.get("mp_access_token") or "").strip()
    if not token:
        return {"ok": False, "msg": "Falta Access Token de Mercado Pago.", "n": 0}

    url = f"{MP_API}/v1/payments/search?sort=date_created&criteria=desc&limit={int(limit)}"
    ok, data, err = _http_json(url, token)
    if not ok:
        return {"ok": False, "msg": err, "n": 0}

    results = data.get("results") if isinstance(data, dict) else None
    if results is None:
        return {"ok": False, "msg": "Respuesta MP sin pagos.", "n": 0}

    n = 0
    now = _hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    for p in results:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        if not pid:
            continue
        payer = p.get("payer") or {}
        order = p.get("order") or {}
        try:
            amount = float(p.get("transaction_amount") or 0)
        except Exception:
            amount = 0.0
        try:
            net = float((p.get("transaction_details") or {}).get("net_received_amount") or 0)
        except Exception:
            net = 0.0
        c.execute(
            """
            INSERT INTO ml_pagos (
                mp_payment_id, ml_order_id, status, status_detail, payment_type, payment_method,
                transaction_amount, net_received, currency, payer_email, date_approved,
                date_created, external_reference, raw_json, sync_en
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(mp_payment_id) DO UPDATE SET
                status=excluded.status,
                status_detail=excluded.status_detail,
                transaction_amount=excluded.transaction_amount,
                net_received=excluded.net_received,
                date_approved=excluded.date_approved,
                raw_json=excluded.raw_json,
                sync_en=excluded.sync_en
            """,
            (
                pid,
                str(order.get("id") or ""),
                str(p.get("status") or ""),
                str(p.get("status_detail") or ""),
                str(p.get("payment_type_id") or ""),
                str(p.get("payment_method_id") or ""),
                amount,
                net,
                str(p.get("currency_id") or "CLP"),
                str(payer.get("email") or ""),
                str(p.get("date_approved") or "")[:32],
                str(p.get("date_created") or "")[:32],
                str(p.get("external_reference") or ""),
                json.dumps(p, ensure_ascii=False)[:50000],
                now,
            ),
        )
        n += 1
    c.commit()
    return {"ok": True, "msg": f"Sincronizados {n} pagos desde Mercado Pago.", "n": n}



def _raw_pago(row) -> dict:
    try:
        data = json.loads(row["raw_json"] or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _collector_id(raw: dict) -> str:
    col = raw.get("collector_id")
    if col in (None, "") and isinstance(raw.get("collector"), dict):
        col = raw["collector"].get("id")
    return str(col or "").strip()


def es_ingreso_mp(raw: dict, own_user_id: str) -> bool:
    """El dinero entra a la cuenta propia. Si sale hacia otro, es un pago."""
    own = str(own_user_id or "").strip()
    collector = _collector_id(raw)
    if own and collector == own:
        return True
    return str(raw.get("operation_type") or "") == "account_fund"


def enriquecer_pago(row, own_user_id: str) -> dict[str, Any]:
    raw = _raw_pago(row)
    data = {k: row[k] for k in row.keys()}
    data["descripcion"] = str(raw.get("description") or "").strip()
    data["es_ingreso"] = es_ingreso_mp(raw, own_user_id)
    return data


def list_clasificados(c: sqlite3.Connection, limit: int = 200) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ensure_ml_schema(c)
    c.row_factory = sqlite3.Row
    rows = c.execute(
        "SELECT * FROM ml_pagos ORDER BY date_created DESC, id DESC"
    ).fetchall()
    own = str(get_config_dict(c).get("ml_user_id") or "").strip()
    tope = max(int(limit or 0), 1)
    ingresos: list[dict[str, Any]] = []
    pagos: list[dict[str, Any]] = []
    for row in rows:
        item = enriquecer_pago(row, own)
        destino = ingresos if item["es_ingreso"] else pagos
        if len(destino) < tope:
            destino.append(item)
    return ingresos, pagos


def list_ordenes(c: sqlite3.Connection, limit: int = 100) -> list[sqlite3.Row]:
    ensure_ml_schema(c)
    c.row_factory = sqlite3.Row
    return c.execute(
        "SELECT * FROM ml_ordenes ORDER BY date_created DESC, id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()


def list_pagos(c: sqlite3.Connection, limit: int = 100) -> list[sqlite3.Row]:
    ensure_ml_schema(c)
    c.row_factory = sqlite3.Row
    return c.execute(
        "SELECT * FROM ml_pagos ORDER BY date_created DESC, id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()


def kpis(c: sqlite3.Connection) -> dict[str, Any]:
    ensure_ml_schema(c)
    n_ord = c.execute("SELECT COUNT(*) FROM ml_ordenes").fetchone()[0]
    cfg = get_config_dict(c)
    own = str(cfg.get("ml_user_id") or "").strip()
    c.row_factory = sqlite3.Row
    rows = c.execute(
        "SELECT status, transaction_amount, raw_json FROM ml_pagos"
    ).fetchall()
    ingresos_n = pagos_n = 0
    ingresos_monto = pagos_monto = 0.0
    for row in rows:
        raw = _raw_pago(row)
        entra = es_ingreso_mp(raw, own)
        if entra:
            ingresos_n += 1
        else:
            pagos_n += 1
        if str(row["status"] or "") != "approved":
            continue
        monto = float(row["transaction_amount"] or 0)
        if entra:
            ingresos_monto += monto
        else:
            pagos_monto += monto
    return {
        "ordenes": int(n_ord or 0),
        "pagos": pagos_n,
        "pagos_aprobados_monto": pagos_monto,
        "ingresos": ingresos_n,
        "ingresos_monto": ingresos_monto,
        "conectado": bool(cfg.get("ultimo_test_ok")),
        "nickname": cfg.get("ml_nickname") or "",
        "facturacion_via": cfg.get("facturacion_via") or "mercadopago",
    }


def _http_json_post(url: str, token: str, payload: dict[str, Any], timeout: int = 25) -> tuple[bool, Any, str]:
    body = json.dumps(payload).encode("utf-8")
    req = Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "ERPMaster-Comercial/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            data = json.loads(raw) if raw else {}
            return True, data, ""
    except HTTPError as e:
        try:
            err_body = e.read().decode("utf-8", "replace")
        except Exception:
            err_body = str(e)
        return False, None, f"HTTP {e.code}: {err_body[:280]}"
    except URLError as e:
        return False, None, f"Red: {e.reason}"
    except Exception as e:
        return False, None, str(e)


def ensure_mp_links_schema(c: sqlite3.Connection) -> None:
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS mp_links_pago (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cuenta_id INTEGER NOT NULL UNIQUE,
            preference_id TEXT DEFAULT '',
            init_point TEXT DEFAULT '',
            sandbox_init_point TEXT DEFAULT '',
            monto REAL DEFAULT 0,
            currency TEXT DEFAULT 'CLP',
            external_reference TEXT DEFAULT '',
            titulo TEXT DEFAULT '',
            creado_en TEXT DEFAULT '',
            actualizado_en TEXT DEFAULT ''
        )
        """
    )
    c.commit()


def get_link_pago(c: sqlite3.Connection, cuenta_id: int) -> dict[str, Any] | None:
    ensure_mp_links_schema(c)
    prev = c.row_factory
    c.row_factory = sqlite3.Row
    row = c.execute("SELECT * FROM mp_links_pago WHERE cuenta_id=?", (int(cuenta_id),)).fetchone()
    c.row_factory = prev
    if not row:
        return None
    return {k: row[k] for k in row.keys()}


def crear_link_pago_cuenta(
    c: sqlite3.Connection,
    cuenta: dict[str, Any] | sqlite3.Row,
    *,
    back_base: str = "https://erpmaster.cl/comercial",
) -> dict[str, Any]:
    """Crea (o regenera) preferencia Checkout Pro por el saldo de la cuenta."""
    ensure_ml_schema(c)
    ensure_mp_links_schema(c)
    cfg = get_config_dict(c)
    token = (cfg.get("mp_access_token") or "").strip()
    if not token:
        return {"ok": False, "msg": "Falta Access Token de Mercado Pago en Mercado Libre → Configuración."}

    if hasattr(cuenta, "keys") and not isinstance(cuenta, dict):
        cuenta = {k: cuenta[k] for k in cuenta.keys()}

    cuenta_id = int(cuenta.get("id") or 0)
    saldo = float(cuenta.get("saldo") or 0)
    if cuenta_id <= 0:
        return {"ok": False, "msg": "Cuenta inválida."}
    if saldo <= 0:
        return {"ok": False, "msg": "El documento no tiene saldo pendiente."}

    monto = int(round(saldo))
    if monto < 1:
        return {"ok": False, "msg": "El monto del link debe ser al menos $1."}

    doc = str(cuenta.get("documento") or f"DOC-{cuenta_id}").strip()
    fac = str(cuenta.get("num_factura") or "").strip()
    concepto = str(cuenta.get("concepto") or "").strip()
    cliente = str(cuenta.get("razon_social") or "").strip()
    titulo = f"{doc}"
    if fac:
        titulo += f" · Fac. {fac}"
    if cliente:
        titulo += f" · {cliente}"
    titulo = titulo[:120]
    desc = (concepto or "Estado de pago")[:200]

    external_ref = f"erp-cuenta-{cuenta_id}"
    back = (back_base or "https://erpmaster.cl/comercial").rstrip("/")
    success_url = f"{back}/cuentas/{cuenta_id}"

    payer: dict[str, Any] = {}
    email = str(cuenta.get("email") or cuenta.get("cliente_email") or "").strip()
    if email and "@" in email:
        payer["email"] = email
    name = cliente or str(cuenta.get("contacto") or cuenta.get("cliente_contacto") or "").strip()
    if name:
        payer["name"] = name[:80]

    payload: dict[str, Any] = {
        "items": [
            {
                "id": str(cuenta_id),
                "title": titulo,
                "description": desc,
                "quantity": 1,
                "currency_id": "CLP",
                "unit_price": monto,
            }
        ],
        "external_reference": external_ref,
        "statement_descriptor": "RIO MAIPO",
        "back_urls": {
            "success": success_url,
            "pending": success_url,
            "failure": success_url,
        },
        "auto_return": "approved",
        "metadata": {
            "erp_cuenta_id": cuenta_id,
            "documento": doc,
            "num_factura": fac,
        },
    }
    if payer:
        payload["payer"] = payer

    ok, data, err = _http_json_post(f"{MP_API}/checkout/preferences", token, payload)
    if not ok:
        return {"ok": False, "msg": f"No se pudo crear el link: {err}"}

    init_point = str((data or {}).get("init_point") or "").strip()
    sandbox = str((data or {}).get("sandbox_init_point") or "").strip()
    pref_id = str((data or {}).get("id") or "").strip()
    if not init_point:
        return {"ok": False, "msg": "Mercado Pago no devolvió init_point."}

    now = _hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    existing = c.execute("SELECT id, creado_en FROM mp_links_pago WHERE cuenta_id=?", (cuenta_id,)).fetchone()
    creado = (existing[1] if existing else now) or now
    if existing:
        c.execute(
            """
            UPDATE mp_links_pago SET
                preference_id=?, init_point=?, sandbox_init_point=?,
                monto=?, currency=?, external_reference=?, titulo=?, actualizado_en=?
            WHERE cuenta_id=?
            """,
            (pref_id, init_point, sandbox, float(monto), "CLP", external_ref, titulo, now, cuenta_id),
        )
    else:
        c.execute(
            """
            INSERT INTO mp_links_pago (
                cuenta_id, preference_id, init_point, sandbox_init_point,
                monto, currency, external_reference, titulo, creado_en, actualizado_en
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                cuenta_id,
                pref_id,
                init_point,
                sandbox,
                float(monto),
                "CLP",
                external_ref,
                titulo,
                creado,
                now,
            ),
        )
    c.commit()
    link = get_link_pago(c, cuenta_id) or {}
    return {
        "ok": True,
        "msg": f"Link de pago generado por ${monto:,}".replace(",", "."),
        "link": link,
        "init_point": init_point,
    }
