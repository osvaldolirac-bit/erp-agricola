"""Rutas Flask — módulo Mercado Libre / Mercado Pago."""
from __future__ import annotations

from flask import flash, redirect, render_template, request, session, url_for

from rmweb import core
from rmweb import ml as mlmod


def _demo_readonly() -> bool:
    return (session.get("tenant_slug") or "").strip().lower() == "comercial-demo"


def register_ml_routes(app, login_required):
    @app.route("/ml/")
    @login_required
    def ml_home():
        db = core.conn()
        mlmod.ensure_ml_schema(db)
        cfg = mlmod.get_config_dict(db)
        kpis = mlmod.kpis(db)
        ingresos, pagos = mlmod.list_clasificados(db, limit=15)
        db.close()
        return render_template(
            "ml/home.html",
            active="ml",
            cfg=cfg,
            kpis=kpis,
            ingresos=ingresos,
            pagos=pagos,
            mask=mlmod.mask_secret,
            ml_demo_readonly=_demo_readonly(),
        )

    @app.route("/ml/config", methods=["GET", "POST"])
    @login_required
    def ml_config():
        demo_ro = _demo_readonly()
        db = core.conn()
        mlmod.ensure_ml_schema(db)
        cfg = mlmod.get_config_dict(db)

        if request.method == "POST":
            if demo_ro:
                db.close()
                flash("En DEMO la configuración ML/MP es solo lectura.", "warning")
                return redirect(url_for("ml_config"))

            def keep_or_new(key: str) -> str:
                raw = (request.form.get(key) or "").strip()
                if raw:
                    return raw
                return str(cfg.get(key) or "")

            data = {
                "mp_access_token": keep_or_new("mp_access_token"),
                "mp_public_key": keep_or_new("mp_public_key"),
                "ml_client_id": (request.form.get("ml_client_id") or "").strip() or str(cfg.get("ml_client_id") or ""),
                "ml_client_secret": keep_or_new("ml_client_secret"),
                "ml_access_token": keep_or_new("ml_access_token"),
                "ml_refresh_token": keep_or_new("ml_refresh_token"),
                "sitio": (request.form.get("sitio") or "MLC").strip() or "MLC",
                "facturacion_via": (request.form.get("facturacion_via") or "mercadopago").strip(),
                "activo": 1 if request.form.get("activo") else 0,
            }
            if request.form.get("clear_mp_token"):
                data["mp_access_token"] = ""
            if request.form.get("clear_ml_token"):
                data["ml_access_token"] = ""
                data["ml_refresh_token"] = ""

            mlmod.save_config(db, data)
            flash("Configuración Mercado Libre / Mercado Pago guardada.", "success")
            if request.form.get("action") == "save_test":
                result = mlmod.run_connection_test(db)
                flash(result.get("msg") or ("OK" if result.get("ok") else "Error"), "success" if result.get("ok") else "danger")
            db.close()
            return redirect(url_for("ml_config"))

        db.close()
        return render_template(
            "ml/config.html",
            active="ml",
            cfg=cfg,
            mask=mlmod.mask_secret,
            ml_demo_readonly=demo_ro,
        )

    @app.route("/ml/probar", methods=["POST"])
    @login_required
    def ml_probar():
        if _demo_readonly():
            flash("En DEMO la configuración ML/MP es solo lectura.", "warning")
            return redirect(url_for("ml_config"))
        db = core.conn()
        result = mlmod.run_connection_test(db)
        db.close()
        flash(result.get("msg") or ("Conexión OK" if result.get("ok") else "Falló la conexión"), "success" if result.get("ok") else "danger")
        return redirect(url_for("ml_config"))

    @app.route("/ml/sync/ordenes", methods=["POST"])
    @login_required
    def ml_sync_ordenes():
        if _demo_readonly():
            flash("En DEMO no se sincroniza Mercado Libre.", "warning")
            return redirect(url_for("ml_ordenes"))
        db = core.conn()
        result = mlmod.sync_recent_orders(db, limit=40)
        db.close()
        flash(result.get("msg") or "Sync órdenes", "success" if result.get("ok") else "danger")
        return redirect(url_for("ml_ordenes"))

    @app.route("/ml/sync/pagos", methods=["POST"])
    @login_required
    def ml_sync_pagos():
        if _demo_readonly():
            flash("En DEMO no se sincroniza Mercado Pago.", "warning")
            return redirect(url_for("ml_pagos"))
        db = core.conn()
        result = mlmod.sync_recent_payments(db, limit=40)
        db.close()
        flash(result.get("msg") or "Sync pagos", "success" if result.get("ok") else "danger")
        volver = request.referrer or ""
        if "/ingresos" in volver:
            return redirect(url_for("ml_ingresos"))
        return redirect(url_for("ml_pagos"))

    @app.route("/ml/ordenes")
    @login_required
    def ml_ordenes():
        db = core.conn()
        rows = mlmod.list_ordenes(db, limit=200)
        kpis = mlmod.kpis(db)
        db.close()
        return render_template(
            "ml/ordenes.html",
            active="ml",
            rows=rows,
            kpis=kpis,
            ml_demo_readonly=_demo_readonly(),
        )

    @app.route("/ml/pagos")
    @login_required
    def ml_pagos():
        db = core.conn()
        _ingresos, rows = mlmod.list_clasificados(db, limit=200)
        kpis = mlmod.kpis(db)
        db.close()
        return render_template(
            "ml/pagos.html",
            active="ml",
            rows=rows,
            kpis=kpis,
            ml_demo_readonly=_demo_readonly(),
        )

    @app.route("/ml/ingresos")
    @login_required
    def ml_ingresos():
        db = core.conn()
        rows, _pagos = mlmod.list_clasificados(db, limit=200)
        kpis = mlmod.kpis(db)
        db.close()
        return render_template(
            "ml/ingresos.html",
            active="ml",
            rows=rows,
            kpis=kpis,
            ml_demo_readonly=_demo_readonly(),
        )
