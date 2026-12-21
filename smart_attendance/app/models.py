from typing import Any

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db, login_manager
from app.time_utils import utc_now


class BaseModel(db.Model):  # type: ignore[name-defined, misc]
    """Abstract base model providing typed keyword-argument initialization."""

    __abstract__ = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class User(BaseModel, UserMixin):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, index=True)  # admin, teacher, student
    student_roll_no = db.Column(db.String(50), unique=True, nullable=True, index=True)
    department = db.Column(db.String(120), nullable=True, default="Computer Science")
    status = db.Column(db.String(20), nullable=False, default="active")  # active, inactive
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    # Relationships
    taught_courses = db.relationship(
        "Course", back_populates="teacher", lazy="dynamic", foreign_keys="Course.teacher_id"
    )
    enrollments = db.relationship(
        "Enrollment", back_populates="student", lazy="dynamic", cascade="all, delete-orphan"
    )
    face_profile = db.relationship(
        "FaceProfile",
        back_populates="student",
        uselist=False,
        cascade="all, delete-orphan",
    )
    created_sessions = db.relationship(
        "AttendanceSession",
        back_populates="teacher",
        lazy="dynamic",
        foreign_keys="AttendanceSession.teacher_id",
    )
    attendance_records = db.relationship(
        "AttendanceRecord",
        back_populates="student",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    @property
    def is_active(self) -> bool:  # type: ignore[override]
        return self.status == "active"

    @property
    def has_face_enrolled(self) -> bool:
        return self.face_profile is not None and bool(self.face_profile.face_encoding)

    def __repr__(self) -> str:
        return f"<User {self.email} ({self.role})>"


@login_manager.user_loader
def load_user(user_id: str):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


class Course(BaseModel):
    __tablename__ = "courses"

    id = db.Column(db.Integer, primary_key=True)
    course_name = db.Column(db.String(150), nullable=False)
    course_code = db.Column(db.String(30), unique=True, nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    teacher = db.relationship("User", back_populates="taught_courses", foreign_keys=[teacher_id])
    enrollments = db.relationship(
        "Enrollment", back_populates="course", lazy="dynamic", cascade="all, delete-orphan"
    )
    sessions = db.relationship(
        "AttendanceSession",
        back_populates="course",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )

    @property
    def student_count(self) -> int:
        return self.enrollments.count()

    def __repr__(self) -> str:
        return f"<Course {self.course_code}: {self.course_name}>"


class Enrollment(BaseModel):
    __tablename__ = "enrollments"
    __table_args__ = (
        db.UniqueConstraint("student_id", "course_id", name="uq_enrollment_student_course"),
    )

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=False, index=True)
    enrolled_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    student = db.relationship("User", back_populates="enrollments")
    course = db.relationship("Course", back_populates="enrollments")

    def __repr__(self) -> str:
        return f"<Enrollment student={self.student_id} course={self.course_id}>"


class FaceProfile(BaseModel):
    """Restricted storage for student facial feature representations."""

    __tablename__ = "face_profiles"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(
        db.Integer, db.ForeignKey("users.id"), unique=True, nullable=False, index=True
    )
    face_data_path = db.Column(db.String(300), nullable=False)
    face_encoding = db.Column(db.Text, nullable=False)  # JSON-serialized feature vector
    samples_count = db.Column(db.Integer, nullable=False, default=1)
    consent_given = db.Column(db.Boolean, nullable=False, default=True)
    enrolled_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    student = db.relationship("User", back_populates="face_profile")

    def __repr__(self) -> str:
        return f"<FaceProfile student={self.student_id}>"


class AttendanceSession(BaseModel):
    __tablename__ = "attendance_sessions"

    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False, default="Class Attendance Session")
    session_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    starts_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    expires_at = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")  # active, closed
    is_allowed = db.Column(db.Boolean, nullable=False, default=True)  # teacher approval gate
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    course = db.relationship("Course", back_populates="sessions")
    teacher = db.relationship(
        "User", back_populates="created_sessions", foreign_keys=[teacher_id]
    )
    records = db.relationship(
        "AttendanceRecord",
        back_populates="session",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )

    @property
    def is_expired(self) -> bool:
        return utc_now() > self.expires_at

    @property
    def is_open(self) -> bool:
        return self.status == "active" and bool(self.is_allowed) and not self.is_expired

    @property
    def effective_status(self) -> str:
        if self.status == "closed":
            return "closed"
        if self.is_expired:
            return "expired"
        if not self.is_allowed:
            return "paused"
        return "active"

    @property
    def remaining_seconds(self) -> int:
        if not self.is_open:
            return 0
        delta = self.expires_at - utc_now()
        return max(0, int(delta.total_seconds()))

    def __repr__(self) -> str:
        return f"<AttendanceSession {self.session_code} ({self.effective_status})>"


class AttendanceRecord(BaseModel):
    __tablename__ = "attendance_records"
    __table_args__ = (
        db.UniqueConstraint("session_id", "student_id", name="uq_attendance_session_student"),
    )

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(
        db.Integer, db.ForeignKey("attendance_sessions.id"), nullable=False, index=True
    )
    student_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    marked_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    status = db.Column(db.String(20), nullable=False, default="present")
    verification_result = db.Column(db.String(255), nullable=False, default="Verified")
    face_confidence = db.Column(db.Float, nullable=True)
    distance_meters = db.Column(db.Float, nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)

    session = db.relationship("AttendanceSession", back_populates="records")
    student = db.relationship("User", back_populates="attendance_records")

    def __repr__(self) -> str:
        return f"<AttendanceRecord session={self.session_id} student={self.student_id}>"


class CampusSettings(BaseModel):
    """Stores configurable campus geofence and verification parameters."""

    __tablename__ = "campus_settings"

    id = db.Column(db.Integer, primary_key=True)
    campus_name = db.Column(db.String(150), nullable=False, default="University Campus")
    latitude = db.Column(db.Float, nullable=True, default=None)
    longitude = db.Column(db.Float, nullable=True, default=None)
    radius_meters = db.Column(db.Float, nullable=False, default=250.0)
    geofence_enabled = db.Column(db.Boolean, nullable=False, default=True)
    face_verification_enabled = db.Column(db.Boolean, nullable=False, default=True)
    face_match_threshold = db.Column(db.Float, nullable=False, default=0.40)
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now, onupdate=utc_now)

    @property
    def is_geofence_configured(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @classmethod
    def get_current(cls, app_config=None):
        settings = cls.query.first()
        if settings is None:
            raw_lat = app_config.get("CAMPUS_LATITUDE") if app_config else None
            raw_lon = app_config.get("CAMPUS_LONGITUDE") if app_config else None
            settings = cls(
                campus_name=(
                    app_config.get("CAMPUS_NAME", "University Campus")
                    if app_config
                    else "University Campus"
                ),
                latitude=float(raw_lat) if raw_lat is not None else None,
                longitude=float(raw_lon) if raw_lon is not None else None,
                radius_meters=float(
                    app_config.get("CAMPUS_RADIUS_METERS", 250.0) if app_config else 250.0
                ),
                geofence_enabled=bool(
                    app_config.get("GEOFENCE_ENABLED", True) if app_config else True
                ),
                face_verification_enabled=bool(
                    app_config.get("FACE_VERIFICATION_ENABLED", True) if app_config else True
                ),
                face_match_threshold=float(
                    app_config.get("FACE_MATCH_THRESHOLD", 0.40) if app_config else 0.40
                ),
            )
            db.session.add(settings)
            db.session.commit()
        return settings


class AttendanceAuditLog(BaseModel):
    """
    Stores failed attendance verification attempts and teacher manual-approval audit entries.
    Privacy rule: NEVER stores raw webcam images or base64 capture payloads.
    """

    __tablename__ = "attendance_audit_logs"

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    course_id = db.Column(
        db.Integer, db.ForeignKey("courses.id", ondelete="SET NULL"), nullable=True, index=True
    )
    session_id = db.Column(
        db.Integer,
        db.ForeignKey("attendance_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    submitted_code = db.Column(db.String(64), nullable=True)
    event_type = db.Column(
        db.String(30), nullable=False, default="rejected", index=True
    )  # rejected | manual_approval
    rejection_category = db.Column(
        db.String(40), nullable=False, index=True
    )  # invalid_code, expired_code, closed_session, not_enrolled, duplicate, no_face, multiple_faces, face_mismatch, face_not_enrolled, outside_campus, location_missing, geofence_unconfigured, manual_approval
    reason = db.Column(db.String(300), nullable=False)
    distance_meters = db.Column(db.Float, nullable=True)
    face_confidence = db.Column(db.Float, nullable=True)
    review_status = db.Column(
        db.String(20), nullable=False, default="pending", index=True
    )  # pending | approved | n/a
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    review_reason = db.Column(db.String(300), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now, index=True)

    student = db.relationship("User", foreign_keys=[student_id])
    course = db.relationship("Course", foreign_keys=[course_id])
    session = db.relationship("AttendanceSession", foreign_keys=[session_id])
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_id])

    @property
    def category_label(self) -> str:
        labels = {
            "invalid_code": "Invalid Code",
            "expired_code": "Expired QR/Code",
            "closed_session": "Closed Session",
            "teacher_not_allowed": "Teacher Not Allowed",
            "subject_mismatch": "Subject Mismatch",
            "not_enrolled": "Not Enrolled",
            "duplicate": "Duplicate Attempt",
            "no_face": "No Face Detected",
            "multiple_faces": "Multiple Faces",
            "face_mismatch": "Face Mismatch",
            "face_not_enrolled": "Face Not Enrolled",
            "face_quality": "Poor Face Image",
            "outside_campus": "Outside Campus",
            "location_missing": "Location Missing",
            "geofence_unconfigured": "Geofence Unconfigured",
            "manual_approval": "Manual Approval",
        }
        category = self.rejection_category or ""
        return labels.get(category, category.replace("_", " ").title())

    def __repr__(self) -> str:
        return f"<AttendanceAuditLog {self.id} {self.event_type}:{self.rejection_category}>"
