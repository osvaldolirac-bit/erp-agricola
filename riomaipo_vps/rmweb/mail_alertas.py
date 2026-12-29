"""Alertas de acceso Comercial — misma plantilla agrícola, matices cyan/teal."""
from __future__ import annotations

import os
import smtplib
import sys
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

# Plantilla compartida con agrícola / respaldos
for _root in ("/root", "/root/demo-web"):
    if _root not in sys.path and os.path.isdir(_root):
        sys.path.insert(0, _root)  # demo-web queda primero


def _cargar_gmail_smtp(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        texto = open(path, encoding="utf-8").read()
    except OSError:
        return out
    en = False
    for raw in texto.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            en = line.lower() == "[gmail_smtp]"
            continue
        if not en or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _smtp_from_secrets(secrets_path: str) -> dict[str, str] | None:
    path = (secrets_path or "").strip()
    if not path or not os.path.isfile(path):
        return None
    conf = _cargar_gmail_smtp(path)
    emisor = str(conf.get("correo_emisor") or "").strip()
    clave = str(conf.get("clave_application") or "").strip()
    receptor = str(conf.get("correo_receptor") or emisor).strip()
    if not emisor or not clave or not receptor:
        return None
    return {
        "emisor": emisor,
        "clave": clave,
        "receptor": receptor,
        "nombre": str(conf.get("nombre_emisor") or "ERPMASTER").strip(),
    }



def _flag_alerta(secrets_path: str, clave: str, default: bool = True) -> bool:
    """Lee alerta_acceso / alerta_pago desde secrets (default acceso=ON, pago=OFF)."""
    conf = _cargar_gmail_smtp(secrets_path)
    if clave not in conf:
        return default
    return str(conf.get(clave) or "").strip().lower() in {"1", "true", "yes", "on"}

def _hora_chile() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/Santiago"))
    except Exception:
        return datetime.now(timezone.utc) - timedelta(hours=4)


def enviar_correo_alerta(
    *,
    secrets_path: str,
    tenant_nombre: str,
    usuario: str,
    exitoso: bool,
) -> bool:
    from erp_correo_html import (
        alerta_acceso_fallo_en_cooldown,
        omitir_alerta_acceso,
        plantilla_correo_html,
        smtp_from_header,
    )

    if omitir_alerta_acceso(usuario):
        return True  # sin mail; bitácoras/otros flujos no se tocan

    if (not exitoso) and alerta_acceso_fallo_en_cooldown(
        usuario, minutos=15, scope=f"comercial:{(tenant_nombre or '').strip().lower()}"
    ):
        return True

    if not _flag_alerta(secrets_path, "alerta_acceso", default=True):
        return True  # desactivado en Super Consola → Alertas

    smtp = _smtp_from_secrets(secrets_path)
    if not smtp:
        return False

    f_h = _hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    nombre = (tenant_nombre or "Comercial").strip()

    if exitoso:
        asunto = f"ALERTA: Acceso detectado en {nombre}"
        tipo_alerta = "Inicio de Sesión Exitoso"
        tipo_tema = "alerta_ingreso_ok"
        titulo = "Acceso detectado · Comercial"
        detalle_msg = (
            "Se ha registrado un inicio de sesión exitoso en el producto Comercial."
        )
    else:
        asunto = f"ADVERTENCIA: Intento de acceso RECHAZADO en {nombre}"
        tipo_alerta = "Intento de Acceso Fallido / Clave Incorrecta"
        tipo_tema = "alerta_ingreso_fallo"
        titulo = "Intento de acceso rechazado · Comercial"
        detalle_msg = (
            "Se ha bloqueado un intento fallido de inicio de sesión en Comercial."
        )

    interior = f"""
            <p>{detalle_msg}</p>
            <hr style="border: 0; border-top: 1px solid #eee;">
            <p><b>Tipo de Evento:</b> {tipo_alerta}</p>
            <p><b>Correo / usuario:</b> <span style="font-weight:bold;">{usuario}</span></p>
            <p><b>Cliente Comercial:</b> {nombre}</p>
            <p><b>Fecha y Hora Oficial:</b> {f_h} (Chile)</p>
            <p><b>Entorno:</b> Servidor VPS · producto Comercial</p>
    """
    cuerpo = plantilla_correo_html(
        tipo_tema,
        titulo,
        interior,
        nombre_erp=nombre,
        pie=f"Correo automático de seguridad — Comercial · {nombre}.",
        producto="comercial",
    )

    try:
        msg = MIMEMultipart()
        msg["From"] = smtp_from_header(smtp["emisor"], smtp.get("nombre"))
        msg["To"] = smtp["receptor"]
        msg["Subject"] = asunto
        msg.attach(MIMEText(cuerpo, "html", "utf-8"))
        server = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
        server.starttls()
        server.login(smtp["emisor"], smtp["clave"])
        server.sendmail(smtp["emisor"], [smtp["receptor"]], msg.as_string())
        server.quit()
        return True
    except Exception:
        return False


def enviar_correo_alerta_pago(
    *,
    secrets_path: str,
    tenant_nombre: str,
    usuario: str,
    cliente: str,
    documento: str,
    factura: str,
    monto_abono: float,
    monto_fmt: str,
    medio: str,
    fecha: str,
    saldo_nuevo: float,
    saldo_fmt: str,
    nota: str | None = None,
    pagado_total: bool = False,
) -> bool:
    """Mail al receptor de alertas cuando se registra un pago o abono CxC."""
    from erp_correo_html import html_esc, plantilla_correo_html, smtp_from_header

    if not _flag_alerta(secrets_path, "alerta_pago", default=False):
        return True  # desactivado en Super Consola → Alertas

    smtp = _smtp_from_secrets(secrets_path)
    if not smtp:
        return False

    f_h = _hora_chile().strftime("%Y-%m-%d %H:%M:%S")
    nombre = (tenant_nombre or "Comercial").strip()
    doc = (documento or "").strip() or "—"
    fac = (factura or "").strip()
    cli = (cliente or "").strip() or "—"
    med = (medio or "").strip() or "—"
    fec = (fecha or "").strip() or "—"
    usr = (usuario or "").strip() or "—"
    nota_txt = (nota or "").strip()

    if pagado_total:
        asunto = f"ALERTA: Documento pagado en {nombre} · {doc}"
        tipo_tema = "alerta_pago"
        titulo = "Documento pagado · Comercial"
        evento = "Pago total (saldo en cero)"
        detalle_msg = "Se registró un pago que deja el documento <b>pagado</b>."
    else:
        asunto = f"ALERTA: Abono registrado en {nombre} · {doc}"
        tipo_tema = "alerta_abono"
        titulo = "Abono registrado · Comercial"
        evento = "Abono parcial"
        detalle_msg = "Se registró un <b>abono</b> sobre un documento por cobrar."

    fac_line = (
        f"<p><b>Nº factura:</b> {html_esc(fac)}</p>" if fac else ""
    )
    nota_line = (
        f"<p><b>Nota:</b> {html_esc(nota_txt)}</p>" if nota_txt else ""
    )
    interior = f"""
            <p>{detalle_msg}</p>
            <hr style="border: 0; border-top: 1px solid #eee;">
            <p><b>Tipo de evento:</b> {evento}</p>
            <p><b>Cliente:</b> {html_esc(cli)}</p>
            <p><b>Documento:</b> {html_esc(doc)}</p>
            {fac_line}
            <p><b>Monto abonado:</b> <span style="font-weight:bold;">{html_esc(monto_fmt)}</span></p>
            <p><b>Medio de pago:</b> {html_esc(med)}</p>
            <p><b>Fecha del abono:</b> {html_esc(fec)}</p>
            <p><b>Saldo restante:</b> {html_esc(saldo_fmt)}</p>
            {nota_line}
            <p><b>Registrado por:</b> {html_esc(usr)}</p>
            <p><b>Cliente Comercial:</b> {html_esc(nombre)}</p>
            <p><b>Fecha y hora del aviso:</b> {f_h} (Chile)</p>
    """
    cuerpo = plantilla_correo_html(
        tipo_tema,
        titulo,
        interior,
        nombre_erp=nombre,
        pie=f"Correo automático de cobranza — Comercial · {nombre}.",
        producto="comercial",
    )

    try:
        msg = MIMEMultipart()
        msg["From"] = smtp_from_header(smtp["emisor"], smtp.get("nombre"))
        msg["To"] = smtp["receptor"]
        msg["Subject"] = asunto
        msg.attach(MIMEText(cuerpo, "html", "utf-8"))
        server = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
        server.starttls()
        server.login(smtp["emisor"], smtp["clave"])
        server.sendmail(smtp["emisor"], [smtp["receptor"]], msg.as_string())
        server.quit()
        return True
    except Exception:
        return False



def receptor_admin(secrets_path: str) -> str:
    """Correo receptor (admin) desde secrets del tenant."""
    smtp = _smtp_from_secrets(secrets_path)
    return (smtp or {}).get("receptor") or ""


def html_mail_sender(secrets_path: str):
    """Callable (asunto, html, destinatarios) -> bool para erp_soporte."""
    smtp = _smtp_from_secrets(secrets_path)
    if not smtp:
        return None

    def _send(asunto: str, html: str, destinatarios) -> bool:
        dests = [str(d).strip() for d in (destinatarios or []) if str(d or "").strip()]
        if not dests:
            return False
        try:
            from erp_correo_html import smtp_from_header

            msg = MIMEMultipart("alternative")
            msg["Subject"] = asunto or "(sin asunto)"
            msg["From"] = smtp_from_header(smtp["emisor"], smtp.get("nombre"))
            msg["To"] = ", ".join(dests)
            msg.attach(MIMEText(html or "", "html", "utf-8"))
            server = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
            server.starttls()
            server.login(smtp["emisor"], smtp["clave"])
            server.sendmail(smtp["emisor"], dests, msg.as_string())
            server.quit()
            return True
        except Exception:
            return False

    return _send
