import base64
from io import BytesIO
import secrets

import qrcode

# Exclude visually ambiguous characters (0, O, 1, I, L)
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def generate_session_code(prefix: str = "ATT", length: int = 6) -> str:
    """Generate a cryptographically random, human-readable attendance session code."""
    token = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))
    return f"{prefix}-{token}"


def generate_qr_png_bytes(payload: str) -> bytes:
    """Render a high-contrast QR code image as PNG bytes."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=3,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


def generate_qr_base64(payload: str) -> str:
    """Return a data URI suitable for embedding directly in an <img> tag."""
    png_bytes = generate_qr_png_bytes(payload)
    encoded = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{encoded}"
