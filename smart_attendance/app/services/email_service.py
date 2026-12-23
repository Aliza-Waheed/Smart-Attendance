"""
Email OTP verification service for SmartAttend AI.
Supports real SMTP delivery (Gmail / university mail server via env vars)
and falls back cleanly when SMTP credentials are not configured yet.
"""

import secrets
import smtplib
from email.message import EmailMessage


def generate_verification_code() -> str:
    """Return a cryptographically random 6-digit numeric verification code."""
    return f"{secrets.randbelow(900000) + 100000:06d}"


def is_smtp_configured(app_config) -> bool:
    host = (app_config.get("SMTP_HOST") or "").strip()
    username = (app_config.get("SMTP_USERNAME") or "").strip()
    password = (app_config.get("SMTP_PASSWORD") or "").strip()
    return bool(host and username and password)


def send_verification_email(
    recipient_email: str,
    full_name: str,
    code: str,
    app_config,
) -> tuple[bool, str, bool]:
    """
    Send a 6-digit verification code to `recipient_email`.
    Returns: (success, user_message, delivered_via_smtp)
    """
    expiry_mins = int(app_config.get("EMAIL_OTP_EXPIRY_MINUTES", 10))

    if not is_smtp_configured(app_config):
        return (
            True,
            (
                f"Verification code generated for {recipient_email} (valid {expiry_mins} min). "
                "SMTP email server is not configured yet, so the verification code is displayed below."
            ),
            False,
        )

    host = str(app_config.get("SMTP_HOST")).strip()
    port = int(app_config.get("SMTP_PORT", 587))
    username = str(app_config.get("SMTP_USERNAME")).strip()
    password = str(app_config.get("SMTP_PASSWORD")).strip()
    use_tls = bool(app_config.get("SMTP_USE_TLS", True))
    from_email = (app_config.get("SMTP_FROM_EMAIL") or username).strip()

    msg = EmailMessage()
    msg["Subject"] = "SmartAttend AI — Your Email Verification Code"
    msg["From"] = f"SmartAttend AI <{from_email}>"
    msg["To"] = recipient_email
    greeting = f"Hello {full_name}," if full_name else "Hello,"
    msg.set_content(
        f"{greeting}\n\n"
        f"Your SmartAttend AI email verification code is: {code}\n\n"
        f"This code expires in {expiry_mins} minutes. "
        "If you did not request this registration, please ignore this email.\n"
    )
    msg.add_alternative(
        f"""
        <div style="font-family: Inter, Arial, sans-serif; max-width: 520px; margin: auto; padding: 24px; border: 1px solid #e2e8f0; border-radius: 12px;">
            <h2 style="color: #0f172a; margin-top: 0;">SmartAttend AI Email Verification</h2>
            <p style="color: #334155;">{greeting}</p>
            <p style="color: #334155;">Use the verification code below to verify your university email address:</p>
            <div style="font-size: 32px; font-weight: 800; letter-spacing: 6px; color: #4f46e5; background: #f8fafc; padding: 14px; text-align: center; border-radius: 8px; border: 1px dashed #c7d2fe;">
                {code}
            </div>
            <p style="color: #64748b; font-size: 13px; margin-top: 16px;">
                This code expires in <strong>{expiry_mins} minutes</strong>. Never share your verification code with anyone.
            </p>
        </div>
        """,
        subtype="html",
    )

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=12) as server:
                server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=12) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                server.login(username, password)
                server.send_message(msg)
        return (
            True,
            f"Verification code sent to {recipient_email}. Check your inbox (valid {expiry_mins} min).",
            True,
        )
    except (smtplib.SMTPException, OSError) as exc:
        return (
            False,
            f"Could not deliver verification email via SMTP ({exc.__class__.__name__}). Please verify SMTP settings.",
            False,
        )
