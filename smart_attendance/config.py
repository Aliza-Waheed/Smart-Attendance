import os
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
IS_VERCEL = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))
INSTANCE_DIR = (
    Path(tempfile.gettempdir()) / "smart_attendance_instance"
    if IS_VERCEL
    else BASE_DIR / "instance"
)


def _optional_float(env_name: str):
    raw = os.environ.get(env_name, "").strip()
    return float(raw) if raw else None


def _database_uri() -> str:
    raw = os.environ.get("DATABASE_URL", "").strip()
    if raw:
        # SQLAlchemy 2.x requires postgresql:// instead of legacy postgres://
        if raw.startswith("postgres://"):
            return raw.replace("postgres://", "postgresql://", 1)
        return raw
    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(INSTANCE_DIR / 'attendance.db').as_posix()}"


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-smart-attendance-change-in-production-9f8e7d6c")
    INSTANCE_DIR = INSTANCE_DIR
    SQLALCHEMY_DATABASE_URI = _database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Restricted storage directory for student face profiles (never served publicly)
    FACE_DATA_DIR = os.environ.get(
        "FACE_DATA_DIR", str(INSTANCE_DIR / "face_data")
    )

    # Campus Geofence defaults (NO dummy coordinates — Admin sets real university coordinates
    # via Geofence & AI Settings using browser GPS or manual lat/lon entry)
    CAMPUS_NAME = os.environ.get("CAMPUS_NAME", "University Campus")
    CAMPUS_LATITUDE = _optional_float("CAMPUS_LATITUDE")
    CAMPUS_LONGITUDE = _optional_float("CAMPUS_LONGITUDE")
    CAMPUS_RADIUS_METERS = float(os.environ.get("CAMPUS_RADIUS_METERS", "250.0"))
    GEOFENCE_ENABLED = os.environ.get("GEOFENCE_ENABLED", "true").lower() == "true"

    # Face verification settings (OpenCV YuNet + SFace cosine similarity; official SFace threshold is 0.363)
    FACE_VERIFICATION_ENABLED = (
        os.environ.get("FACE_VERIFICATION_ENABLED", "true").lower() == "true"
    )
    FACE_MATCH_THRESHOLD = float(os.environ.get("FACE_MATCH_THRESHOLD", "0.40"))
    FACE_MODELS_DIR = os.environ.get(
        "FACE_MODELS_DIR", str(BASE_DIR / "app" / "models_data")
    )

    # Attendance session defaults
    DEFAULT_SESSION_DURATION_MINUTES = int(
        os.environ.get("DEFAULT_SESSION_DURATION_MINUTES", "10")
    )
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # 8 MB upload limit for webcam captures

    # Login brute-force rate limiting
    LOGIN_RATE_LIMIT_ENABLED = True
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS = int(os.environ.get("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", "5"))
    LOGIN_RATE_LIMIT_WINDOW_SECONDS = int(os.environ.get("LOGIN_RATE_LIMIT_WINDOW_SECONDS", "300"))
    LOGIN_RATE_LIMIT_IP_MAX = int(os.environ.get("LOGIN_RATE_LIMIT_IP_MAX", "20"))

    # Per-student attendance submission rate limiting
    ATTENDANCE_RATE_LIMIT_ENABLED = True
    ATTENDANCE_RATE_LIMIT_MAX = int(os.environ.get("ATTENDANCE_RATE_LIMIT_MAX", "25"))
    ATTENDANCE_RATE_LIMIT_WINDOW_SECONDS = int(
        os.environ.get("ATTENDANCE_RATE_LIMIT_WINDOW_SECONDS", "300")
    )


class TestingConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    CSRF_ENABLED = False
    ATTENDANCE_RATE_LIMIT_ENABLED = False
