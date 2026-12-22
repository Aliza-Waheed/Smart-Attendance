import base64
import secrets
from datetime import timedelta
from io import BytesIO

import qrcode
from qrcode.constants import ERROR_CORRECT_M

from app.extensions import db
from app.models import AttendanceSession, DynamicQRToken, utc_now

# Exclude visually ambiguous characters (0, O, 1, I, L)
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_DYNAMIC_QR_GRACE_SECONDS = 5


def generate_session_code(prefix: str = "ATT", length: int = 6) -> str:
    """Generate a cryptographically random, human-readable attendance session code."""
    token = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))
    return f"{prefix}-{token}"


def generate_qr_png_bytes(payload: str) -> bytes:
    """Render a high-contrast QR code image as PNG bytes."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=10,
        border=3,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
    buffer = BytesIO()
    img.get_image().save(buffer, format="PNG")
    return buffer.getvalue()


def generate_qr_base64(payload: str) -> str:
    """Return a data URI suitable for embedding directly in an <img> tag."""
    png_bytes = generate_qr_png_bytes(payload)
    encoded = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def issue_dynamic_qr_token(
    att_session: AttendanceSession, force_new: bool = False
) -> DynamicQRToken:
    """
    Return the currently active rotating DynamicQRToken for a session, or issue a fresh one
    valid for `qr_rotation_seconds` (20-30s). Older tokens expire automatically to prevent
    screenshot reuse.
    """
    now = utc_now()
    rotation_secs = max(15, min(60, int(att_session.qr_rotation_seconds or 25)))

    if not force_new:
        current_token = (
            DynamicQRToken.query.filter(
                DynamicQRToken.session_id == att_session.id,
                DynamicQRToken.is_revoked.is_(False),
                DynamicQRToken.expires_at > now + timedelta(seconds=3),
            )
            .order_by(DynamicQRToken.issued_at.desc())
            .first()
        )
        if current_token is not None:
            return current_token

    if force_new:
        # Immediately revoke all previous tokens when teacher forces a fresh QR rotation
        DynamicQRToken.query.filter(
            DynamicQRToken.session_id == att_session.id,
            DynamicQRToken.is_revoked.is_(False),
        ).update({DynamicQRToken.is_revoked: True}, synchronize_session=False)
    else:
        # Revoke any previously expired tokens for cleanliness (leave very recent one inside grace)
        DynamicQRToken.query.filter(
            DynamicQRToken.session_id == att_session.id,
            DynamicQRToken.is_revoked.is_(False),
            DynamicQRToken.expires_at < now - timedelta(seconds=_DYNAMIC_QR_GRACE_SECONDS),
        ).update({DynamicQRToken.is_revoked: True}, synchronize_session=False)

    token_str = f"DQR-{att_session.id}-{secrets.token_hex(8).upper()}"
    new_token = DynamicQRToken(
        session_id=att_session.id,
        token=token_str,
        issued_at=now,
        expires_at=now + timedelta(seconds=rotation_secs),
        used_count=0,
        is_revoked=False,
    )
    db.session.add(new_token)
    db.session.commit()
    return new_token


def resolve_submitted_code(
    submitted_value: str,
) -> tuple[AttendanceSession | None, DynamicQRToken | None, str | None, str | None]:
    """
    Resolve a scanned dynamic QR token (`DQR-...`) or manual fallback session code (`ATT-...`).
    Returns: (att_session, dynamic_token, error_category, error_message)
    """
    raw = (submitted_value or "").strip().upper()
    if not raw:
        return None, None, "invalid_code", "Session code or QR token is required."

    if raw.startswith("DQR-"):
        dyn = DynamicQRToken.query.filter_by(token=raw).first()
        if dyn is None:
            return (
                None,
                None,
                "invalid_code",
                "Invalid dynamic QR code. Please scan the live QR code on the classroom screen.",
            )
        att_session = dyn.session
        now = utc_now()
        if dyn.is_revoked:
            return (
                att_session,
                dyn,
                "qr_revoked",
                "This dynamic QR code has been revoked or superseded. Scan the newly refreshed QR code.",
            )
        if now > dyn.expires_at + timedelta(seconds=_DYNAMIC_QR_GRACE_SECONDS):
            return (
                att_session,
                dyn,
                "qr_expired_token",
                "This dynamic QR code has expired (screenshot/old QR codes are rejected). Scan the currently active QR code.",
            )
        return att_session, dyn, None, None

    # Fallback: manual session code
    att_session = AttendanceSession.query.filter_by(session_code=raw).first()
    if att_session is None:
        return None, None, "invalid_code", "Invalid session code."
    return att_session, None, None, None
