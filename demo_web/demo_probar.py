"""Formulario público /probar DEMO Agrícola (paridad Comercial / IG)."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import smtplib
import sqlite3
import tempfile
from datetime import date, datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

DEMO_DIAS_PRUEBA = 30
CLAVE_DEMO = "1234"
ROL_DEMO = "admin_cliente"
OTP_TTL_SEC = 15 * 60
OTP_RESEND_COOLDOWN_SEC = 60
OTP_MAX_ATTEMPTS = 3
OTP_STORE_NAME = "probar_otp_agricola.json"
LEADS_NAME = "leads_demo_agricola.jsonl"

USUARIOS_PERMANENTES = {
    "osvaldolira@laconcepcion.cl",
    "demo@erpmaster.cl",
    "certificacion@erpmaster.cl",
    "osvaldolirac@gmail.com",
}


def _hora_chile() -> datetime:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("America/Santiago"))
    except Exception:
        return datetime.now(timezone.utc) - timedelta(hours=4)


def hoy_chile() -> date:
    return _hora_chile().date()


def fecha_fin_prueba(dias: int = DEMO_DIAS_PRUEBA) -> str:
    return (hoy_chile() + timedelta(days=max(1, int(dias)))).isoformat()


def es_permanente(email: str) -> bool:
    return (email or "").strip().lower() in USUARIOS_PERMANENTES


def hash_password(password: str) -> str:
    return hashlib.sha256(str(password).encode("utf-8")).hexdigest()


def dias_restantes_prueba(fecha_expira: str | None, ref: date | None = None) -> int | None:
    raw = str(fecha_expira or "").strip()
    if not raw:
        return None
    try:
        fexp = date.fromisoformat(raw[:10])
    except ValueError:
        return None
    return (fexp - (ref or hoy_chile())).days


def usuario_prueba_vigente(fecha_expira: str | None) -> bool:
    raw = str(fecha_expira or "").strip()
    if not raw:
        return True
    try:
        fexp = date.fromisoformat(raw[:10])
    except ValueError:
        return True
    return fexp >= hoy_chile()


def _status_dir() -> str:
    status_dir = (os.environ.get("ERP_STATUS_DIR") or "/root/erp_status").strip() or "/root/erp_status"
    try:
        os.makedirs(status_dir, exist_ok=True)
    except Exception:
        status_dir = "/tmp"
    return status_dir


def _otp_store_path() -> str:
    return os.path.join(_status_dir(), OTP_STORE_NAME)


def _otp_load() -> dict:
    path = _otp_store_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _otp_save(data: dict) -> None:
    path = _otp_store_path()
    fd, tmp = tempfile.mkstemp(prefix="otp_", suffix=".json", dir=os.path.dirname(path) or "/tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise


def _otp_purge_expired(data: dict) -> dict:
    now = datetime.now(timezone.utc).timestamp()
    out = {}
    for k, v in (data or {}).items():
        try:
            if float(v.get("expires_at") or 0) > now:
                out[k] = v
        except Exception:
            continue
    return out


def _otp_hash(code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode("utf-8")).hexdigest()


def _smtp_send(secrets_path: str, *, to: str, subject: str, html: str) -> bool:
    import sys

    sys.path.insert(0, "/root/demo-web")
    from erp_respaldo import cargar_smtp

    smtp = cargar_smtp(secrets_path or "")
    if not smtp:
        return False
    emisor = smtp["emisor"]
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp.get("from_header") or emisor
    msg["To"] = to
    msg.attach(MIMEText(html, "html", "utf-8"))
    try:
        server = smtplib.SMTP("smtp.gmail.com", 587, timeout=60)
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(emisor, smtp["clave"])
        server.sendmail(emisor, [to], msg.as_string())
        server.quit()
        return True
    except Exception:
        return False


def crear_y_enviar_codigo_probar(
    *,
    secrets_path: str,
    email: str,
    nombre: str,
    telefono: str,
    force_resend: bool = False,
) -> tuple[bool, str, dict | None]:
    from erp_correo_html import html_esc, plantilla_correo_html

    email_n = (email or "").strip().lower()
    if not email_n or "@" not in email_n:
        return False, "Correo inválido.", None

    now_ts = datetime.now(timezone.utc).timestamp()
    data = _otp_purge_expired(_otp_load())
    prev = data.get(email_n) or {}
    sent_at = float(prev.get("sent_at") or 0)
    if prev and not force_resend:
        if float(prev.get("expires_at") or 0) > now_ts and int(prev.get("attempts") or 0) < OTP_MAX_ATTEMPTS:
            wait = int(OTP_RESEND_COOLDOWN_SEC - (now_ts - sent_at))
            if wait > 0:
                return (
                    False,
                    f"Ya enviamos un código. Espera {wait}s para reenviar.",
                    {
                        "email": email_n,
                        "nombre": prev.get("nombre") or nombre,
                        "telefono": prev.get("telefono") or telefono,
                        "resend_wait": wait,
                    },
                )
    if force_resend and sent_at:
        wait = int(OTP_RESEND_COOLDOWN_SEC - (now_ts - sent_at))
        if wait > 0:
            return (
                False,
                f"Espera {wait}s para reenviar el código.",
                {
                    "email": email_n,
                    "nombre": prev.get("nombre") or nombre,
                    "telefono": prev.get("telefono") or telefono,
                    "resend_wait": wait,
                },
            )

    code = f"{secrets.randbelow(1_000_000):06d}"
    salt = secrets.token_hex(8)
    data[email_n] = {
        "hash": _otp_hash(code, salt),
        "salt": salt,
        "nombre": (nombre or "").strip()[:120],
        "telefono": (telefono or "").strip()[:40],
        "attempts": 0,
        "sent_at": now_ts,
        "expires_at": now_ts + OTP_TTL_SEC,
    }
    _otp_save(data)

    cuerpo = f"""
      <p>Hola <b>{html_esc((nombre or "").strip() or "ahí")}</b>,</p>
      <p>Tu código para probar el <b>ERP Agrícola DEMO</b> es:</p>
      <p style="font-size:28px;font-weight:800;letter-spacing:.2em;color:#0F4C5C;">{html_esc(code)}</p>
      <p>Válido por 15 minutos. Si no pediste este acceso, ignora el correo.</p>
    """
    html = plantilla_correo_html(
        "acceso",
        "Código de verificación",
        cuerpo,
        nombre_erp="DEMO Agrícola",
    )
    if not _smtp_send(
        secrets_path,
        to=email_n,
        subject="Tu código para probar ERP Agrícola",
        html=html,
    ):
        return False, "No se pudo enviar el código (revise SMTP).", None

    return (
        True,
        "Te enviamos un código a tu correo.",
        {
            "email": email_n,
            "nombre": (nombre or "").strip()[:120],
            "telefono": (telefono or "").strip()[:40],
            "resend_wait": OTP_RESEND_COOLDOWN_SEC,
        },
    )


def validar_codigo_probar(email: str, codigo: str) -> tuple[bool, str, dict | None]:
    email_n = (email or "").strip().lower()
    code = (codigo or "").strip()
    if not email_n or not code:
        return False, "Ingresa el código de 6 dígitos.", None
    data = _otp_purge_expired(_otp_load())
    entry = data.get(email_n)
    if not entry:
        return False, "No hay un código vigente. Solicita uno nuevo.", None
    now_ts = datetime.now(timezone.utc).timestamp()
    if float(entry.get("expires_at") or 0) <= now_ts:
        data.pop(email_n, None)
        _otp_save(data)
        return False, "El código expiró. Solicita uno nuevo.", None
    attempts = int(entry.get("attempts") or 0)
    if attempts >= OTP_MAX_ATTEMPTS:
        data.pop(email_n, None)
        _otp_save(data)
        return False, "Se agotaron los intentos. Solicita un código nuevo.", None
    if _otp_hash(code, entry.get("salt") or "") != entry.get("hash"):
        entry["attempts"] = attempts + 1
        data[email_n] = entry
        _otp_save(data)
        left = OTP_MAX_ATTEMPTS - entry["attempts"]
        if left <= 0:
            data.pop(email_n, None)
            _otp_save(data)
            return False, "Se agotaron los intentos. Solicita un código nuevo.", None
        return False, f"Código incorrecto. Te quedan {left} intento(s).", {
            "email": email_n,
            "nombre": entry.get("nombre") or "",
            "telefono": entry.get("telefono") or "",
        }
    payload = {
        "email": email_n,
        "nombre": entry.get("nombre") or "",
        "telefono": entry.get("telefono") or "",
    }
    data.pop(email_n, None)
    _otp_save(data)
    return True, "Código válido.", payload


def crear_usuario_demo(
    *,
    db_path: str,
    email: str,
    nombre: str,
    telefono: str,
    dias: int = DEMO_DIAS_PRUEBA,
    clave: str = CLAVE_DEMO,
) -> tuple[bool, str, str]:
    """Crea/renueva usuario DEMO. Devuelve (ok, msg, fecha_expira)."""
    email_n = (email or "").strip().lower()
    if not db_path or not os.path.isfile(db_path):
        return False, "Demo no disponible.", ""
    pwd = hash_password(clave)
    exp = fecha_fin_prueba(dias)
    invitado = f"ig:{(telefono or '').strip()}"[:80]
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT id, fecha_expira FROM usuarios WHERE lower(email)=lower(?)",
            (email_n,),
        ).fetchone()
        if row:
            prev = (row["fecha_expira"] or "")[:10]
            exp_use = exp if not usuario_prueba_vigente(prev) else (prev or exp)
            conn.execute(
                """
                UPDATE usuarios
                   SET password=?, rol=?, fecha_expira=?, invitado_por=?
                 WHERE id=?
                """,
                (pwd, ROL_DEMO, exp_use, invitado, row["id"]),
            )
            exp = exp_use
        else:
            conn.execute(
                """
                INSERT INTO usuarios (email, password, rol, fecha_expira, invitado_por, modulos)
                VALUES (?, ?, ?, ?, ?, '')
                """,
                (email_n, pwd, ROL_DEMO, exp, invitado),
            )
        conn.commit()
    finally:
        conn.close()
    return True, "Usuario listo.", exp


def append_lead(row: dict[str, Any]) -> None:
    path = os.path.join(_status_dir(), LEADS_NAME)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def receptor_admin_demo(secrets_path: str) -> str:
    """Correo del administrador (correo_receptor) sin exponer la clave SMTP."""
    path = (secrets_path or "").strip()
    if not path or not os.path.isfile(path):
        return ""
    en = False
    receptor = ""
    emisor = ""
    try:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    en = line.lower() == "[gmail_smtp]"
                    continue
                if not en or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key == "correo_receptor":
                    receptor = val
                elif key == "correo_emisor":
                    emisor = val
    except OSError:
        return ""
    return receptor or emisor


def _fecha_txt(fecha_expira: str) -> str:
    try:
        return date.fromisoformat(str(fecha_expira or "")[:10]).strftime("%d-%m-%Y")
    except Exception:
        return str(fecha_expira or "")


def html_aviso_admin_creacion(
    *,
    email: str,
    fecha_expira: str,
    dias: int,
    nombre: str = "",
    telefono: str = "",
) -> str:
    from erp_correo_html import html_esc, plantilla_correo_html

    filas = [
        f"<p><b>Usuario:</b> {html_esc(email)}</p>",
        f"<p><b>Vigente hasta:</b> {html_esc(_fecha_txt(fecha_expira))} ({int(dias)} días)</p>",
    ]
    if (nombre or "").strip():
        filas.insert(0, f"<p><b>Nombre:</b> {html_esc(nombre.strip())}</p>")
    if (telefono or "").strip():
        filas.append(f"<p><b>Teléfono:</b> {html_esc(telefono.strip())}</p>")
    cuerpo = (
        "<p>Se creó un usuario de prueba en <b>ERP Agrícola DEMO</b>.</p>"
        + "".join(filas)
        + "<p>La clave de acceso se envió solo al correo del usuario.</p>"
    )
    return plantilla_correo_html(
        "acceso",
        "Nuevo usuario de prueba",
        cuerpo,
        nombre_erp="DEMO Agrícola",
    )


def html_aviso_admin_ingreso(*, email: str, nombre: str = "") -> str:
    from erp_correo_html import html_esc, plantilla_correo_html

    quien = html_esc((nombre or "").strip() or email)
    cuerpo = f"""
      <p>Un usuario de prueba ingresó al <b>ERP Agrícola DEMO</b>.</p>
      <p><b>Usuario:</b> {html_esc(email)}<br>
         <b>Nombre:</b> {quien}</p>
    """
    return plantilla_correo_html(
        "acceso",
        "Nuevo ingreso de usuario de prueba",
        cuerpo,
        nombre_erp="DEMO Agrícola",
    )


def enviar_aviso_creacion_prueba(
    *,
    secrets_path: str,
    email: str,
    fecha_expira: str,
    dias: int,
    nombre: str = "",
    telefono: str = "",
) -> bool:
    admin = receptor_admin_demo(secrets_path)
    email_n = (email or "").strip()
    if not admin or admin.lower() == email_n.lower():
        return False
    return _smtp_send(
        secrets_path,
        to=admin,
        subject=f"Nuevo usuario de prueba Agrícola: {email_n}",
        html=html_aviso_admin_creacion(
            email=email_n,
            fecha_expira=fecha_expira,
            dias=dias,
            nombre=nombre,
            telefono=telefono,
        ),
    )


def _aviso_ingreso_path() -> str:
    return os.path.join(_status_dir(), "aviso_primer_ingreso_agricola.json")


def _leer_avisos_ingreso() -> dict[str, Any]:
    path = _aviso_ingreso_path()
    try:
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                return loaded
    except Exception:
        return {}
    return {}


def _primer_ingreso_pendiente(email: str) -> bool:
    email_n = (email or "").strip().lower()
    if not email_n:
        return False
    return email_n not in _leer_avisos_ingreso()


def _marcar_primer_ingreso(email: str) -> None:
    email_n = (email or "").strip().lower()
    if not email_n:
        return
    data = _leer_avisos_ingreso()
    data[email_n] = datetime.now(timezone.utc).isoformat()
    path = _aviso_ingreso_path()
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    except Exception:
        pass


def usuario_prueba_demo(db_path: str, email: str) -> tuple[bool, str]:
    """True si el correo es un usuario de prueba vigente, con su nombre si existe."""
    email_n = (email or "").strip().lower()
    if not email_n or es_permanente(email_n) or not db_path:
        return False, ""
    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(usuarios)")}
        if "fecha_expira" not in cols:
            return False, ""
        nombre_sql = "nombre" if "nombre" in cols else "''"
        row = conn.execute(
            f"SELECT fecha_expira, {nombre_sql} FROM usuarios WHERE lower(email)=lower(?)",
            (email_n,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return False, ""
    exp = str(row[0] or "").strip()
    if not exp or not usuario_prueba_vigente(exp):
        return False, ""
    return True, str(row[1] or "").strip()


def avisar_primer_ingreso_prueba(
    *,
    secrets_path: str,
    db_path: str,
    email: str,
) -> bool:
    ok_user, nombre = usuario_prueba_demo(db_path, email)
    if not ok_user:
        return False
    if not _primer_ingreso_pendiente(email):
        return False
    admin = receptor_admin_demo(secrets_path)
    email_n = (email or "").strip()
    if not admin or admin.lower() == email_n.lower():
        return False
    ok = _smtp_send(
        secrets_path,
        to=admin,
        subject=f"Nuevo ingreso de usuario de prueba: {email_n}",
        html=html_aviso_admin_ingreso(email=email_n, nombre=nombre),
    )
    if ok:
        _marcar_primer_ingreso(email_n)
    return ok


def enviar_correo_acceso(
    *,
    secrets_path: str,
    email: str,
    password_plain: str,
    fecha_expira: str,
    dias: int,
    login_url: str,
) -> bool:
    from erp_correo_html import html_esc, plantilla_correo_html

    try:
        ftxt = date.fromisoformat(fecha_expira[:10]).strftime("%d-%m-%Y")
    except Exception:
        ftxt = fecha_expira
    cuerpo = f"""
      <p>Tu acceso al <b>ERP Agrícola DEMO</b> quedó listo.</p>
      <p>
        <b>Usuario:</b> {html_esc(email)}<br>
        <b>Clave:</b> {html_esc(password_plain)}<br>
        <b>Vigente hasta:</b> {html_esc(ftxt)} ({int(dias)} días)
      </p>
      <p><a href="{html_esc(login_url)}" style="display:inline-block;padding:10px 16px;background:#0F4C5C;color:#fff;border-radius:8px;text-decoration:none;font-weight:700;">Entrar al DEMO</a></p>
    """
    html = plantilla_correo_html(
        "acceso",
        "Acceso DEMO Agrícola",
        cuerpo,
        nombre_erp="DEMO Agrícola",
    )
    return _smtp_send(
        secrets_path,
        to=email,
        subject="Tu acceso ERP Agrícola DEMO",
        html=html,
    )
