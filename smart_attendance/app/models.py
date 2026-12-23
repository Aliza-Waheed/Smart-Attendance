from typing import Any

from flask import current_app, has_request_context, session
from flask_login import UserMixin
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db, login_manager
from app.time_utils import utc_now

DAY_NAMES = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]


class BaseModel(db.Model):  # type: ignore[name-defined, misc]
    """Abstract base model providing typed keyword-argument initialization."""

    __abstract__ = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class Department(BaseModel):
    __tablename__ = "departments"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False, index=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def __repr__(self) -> str:
        return f"<Department {self.code}: {self.name}>"


class Semester(BaseModel):
    __tablename__ = "semesters"

    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.Integer, unique=True, nullable=False, index=True)
    name = db.Column(db.String(40), unique=True, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def __repr__(self) -> str:
        return f"<Semester {self.number}: {self.name}>"


class Section(BaseModel):
    __tablename__ = "sections"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(20), unique=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def __repr__(self) -> str:
        return f"<Section {self.name}>"


class Classroom(BaseModel):
    """Physical classroom or approved attendance zone with classroom-level GPS & optional BLE beacon."""

    __tablename__ = "classrooms"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False, index=True)
    building = db.Column(db.String(120), nullable=True)
    latitude = db.Column(db.Float, nullable=True, default=None)
    longitude = db.Column(db.Float, nullable=True, default=None)
    radius_meters = db.Column(db.Float, nullable=False, default=20.0)
    max_accuracy_meters = db.Column(db.Float, nullable=False, default=50.0)
    ble_beacon_uuid = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    @property
    def has_gps(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    def __repr__(self) -> str:
        return f"<Classroom {self.name}>"


class User(BaseModel, UserMixin):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, index=True)  # admin, teacher, student
    student_roll_no = db.Column(db.String(50), unique=True, nullable=True, index=True)
    department = db.Column(db.String(120), nullable=True, default="Computer Science")
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True, index=True
    )
    section_id = db.Column(
        db.Integer, db.ForeignKey("sections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    academic_session = db.Column(db.String(32), nullable=True, default="2022-2026")
    profile_completed = db.Column(db.Boolean, nullable=False, default=True)
    email_verified = db.Column(db.Boolean, nullable=False, default=True)
    status = db.Column(db.String(20), nullable=False, default="active")  # active, inactive
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    # Relationships
    department_obj = db.relationship("Department", foreign_keys=[department_id])
    semester_obj = db.relationship("Semester", foreign_keys=[semester_id])
    section_obj = db.relationship("Section", foreign_keys=[section_id])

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
        foreign_keys="AttendanceRecord.student_id",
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

    @property
    def department_display(self) -> str:
        if self.department_obj is not None:
            return f"{self.department_obj.name} ({self.department_obj.code})"
        return self.department or "Unassigned"

    @property
    def is_academic_profile_complete(self) -> bool:
        if self.role != "student":
            return True
        return bool(
            self.profile_completed
            and self.student_roll_no
            and self.department_id
            and self.semester_id
            and self.section_id
            and self.academic_session
        )

    def __repr__(self) -> str:
        return f"<User {self.email} ({self.role})>"


def store_auth_session_snapshot(user: User) -> None:
    """
    Persist a signed, non-secret identity snapshot in Flask's tamper-proof session cookie
    so Vercel serverless container rotation with ephemeral SQLite never drops logged-in users.
    """
    if not has_request_context():
        return
    session.permanent = True
    session["_auth_snapshot"] = {
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "student_roll_no": user.student_roll_no,
        "department": user.department,
        "department_id": user.department_id,
        "semester_id": user.semester_id,
        "section_id": user.section_id,
        "academic_session": user.academic_session,
        "profile_completed": bool(user.profile_completed),
        "email_verified": bool(user.email_verified),
        "status": user.status,
    }


@login_manager.user_loader
def load_user(user_id: str):
    try:
        user = db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        user = None

    if user is not None:
        return user

    # Fallback for serverless container rotation (e.g. Vercel /tmp SQLite) using Flask's signed cookie
    if not has_request_context():
        return None
    snap = session.get("_auth_snapshot")
    if not isinstance(snap, dict) or not snap.get("email"):
        return None

    email = str(snap["email"]).strip().lower()
    existing = User.query.filter(User.email.ilike(email)).first()
    if existing is not None:
        session["_user_id"] = str(existing.id)
        return existing

    # Only auto-rehydrate when running on Vercel with ephemeral SQLite (not persistent DB / tests)
    is_ephemeral_vercel = bool(current_app.config.get("IS_VERCEL")) and str(
        current_app.config.get("SQLALCHEMY_DATABASE_URI", "")
    ).startswith("sqlite")
    if not is_ephemeral_vercel:
        return None

    rehydrated = User(
        full_name=str(snap.get("full_name") or email),
        email=email,
        password_hash=generate_password_hash(f"rehydrated-{email}"),
        role=str(snap.get("role") or "student"),
        student_roll_no=snap.get("student_roll_no"),
        department=snap.get("department") or "Computer Science",
        department_id=snap.get("department_id"),
        semester_id=snap.get("semester_id"),
        section_id=snap.get("section_id"),
        academic_session=snap.get("academic_session"),
        profile_completed=bool(snap.get("profile_completed", True)),
        email_verified=bool(snap.get("email_verified", True)),
        status=str(snap.get("status") or "active"),
    )
    try:
        db.session.add(rehydrated)
        db.session.commit()
        session["_user_id"] = str(rehydrated.id)
        return rehydrated
    except SQLAlchemyError:
        db.session.rollback()
        return User.query.filter(User.email.ilike(email)).first()


class Course(BaseModel):
    """Academic Subject bound to Department, Semester, Section, Teacher, and Classroom."""

    __tablename__ = "courses"

    id = db.Column(db.Integer, primary_key=True)
    course_name = db.Column(db.String(150), nullable=False)
    course_code = db.Column(db.String(30), unique=True, nullable=False, index=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    department_id = db.Column(
        db.Integer, db.ForeignKey("departments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    semester_id = db.Column(
        db.Integer, db.ForeignKey("semesters.id", ondelete="SET NULL"), nullable=True, index=True
    )
    section_id = db.Column(
        db.Integer, db.ForeignKey("sections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    classroom_id = db.Column(
        db.Integer, db.ForeignKey("classrooms.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    teacher = db.relationship("User", back_populates="taught_courses", foreign_keys=[teacher_id])
    department_obj = db.relationship("Department", foreign_keys=[department_id])
    semester_obj = db.relationship("Semester", foreign_keys=[semester_id])
    section_obj = db.relationship("Section", foreign_keys=[section_id])
    classroom = db.relationship("Classroom", foreign_keys=[classroom_id])
    schedules = db.relationship(
        "ClassSchedule",
        back_populates="course",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )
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

    @property
    def academic_label(self) -> str:
        parts = []
        if self.department_obj:
            parts.append(self.department_obj.code)
        if self.semester_obj:
            parts.append(f"Sem {self.semester_obj.number}")
        if self.section_obj:
            parts.append(f"Sec {self.section_obj.name}")
        return " · ".join(parts) if parts else "General"

    def __repr__(self) -> str:
        return f"<Course {self.course_code}: {self.course_name}>"


class ClassSchedule(BaseModel):
    """Weekly class timetable & server-enforced PKT attendance window per subject."""

    __tablename__ = "class_schedules"

    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=False, index=True)
    classroom_id = db.Column(
        db.Integer, db.ForeignKey("classrooms.id", ondelete="SET NULL"), nullable=True, index=True
    )
    day_of_week = db.Column(db.Integer, nullable=False)  # 0=Mon .. 6=Sun
    start_time = db.Column(db.String(5), nullable=False)  # "08:30" PKT
    end_time = db.Column(db.String(5), nullable=False)  # "10:00" PKT
    attendance_open_time = db.Column(db.String(5), nullable=False)  # "09:00" PKT
    attendance_close_time = db.Column(db.String(5), nullable=False)  # "09:10" PKT
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    course = db.relationship("Course", back_populates="schedules")
    classroom = db.relationship("Classroom", foreign_keys=[classroom_id])

    @property
    def day_name(self) -> str:
        if 0 <= self.day_of_week < len(DAY_NAMES):
            return DAY_NAMES[self.day_of_week]
        return "Unknown"

    @property
    def day_label(self) -> str:
        return self.day_name

    def __repr__(self) -> str:
        return f"<ClassSchedule course={self.course_id} {self.day_name} {self.start_time}-{self.end_time}>"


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
    classroom_id = db.Column(
        db.Integer, db.ForeignKey("classrooms.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title = db.Column(db.String(160), nullable=False, default="Class Attendance Session")
    session_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    starts_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    attendance_opens_at = db.Column(db.DateTime, nullable=True)  # Optional delayed open time (UTC)
    expires_at = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")  # active, closed
    is_allowed = db.Column(db.Boolean, nullable=False, default=True)  # teacher approval gate
    qr_rotation_seconds = db.Column(db.Integer, nullable=False, default=25)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    course = db.relationship("Course", back_populates="sessions")
    teacher = db.relationship(
        "User", back_populates="created_sessions", foreign_keys=[teacher_id]
    )
    classroom = db.relationship("Classroom", foreign_keys=[classroom_id])
    qr_tokens = db.relationship(
        "DynamicQRToken",
        back_populates="session",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )
    records = db.relationship(
        "AttendanceRecord",
        back_populates="session",
        lazy="dynamic",
        cascade="all, delete-orphan",
    )

    @property
    def is_before_window(self) -> bool:
        if self.attendance_opens_at is None:
            return False
        return utc_now() < self.attendance_opens_at

    @property
    def is_expired(self) -> bool:
        return utc_now() > self.expires_at

    @property
    def is_open(self) -> bool:
        return (
            self.status == "active"
            and bool(self.is_allowed)
            and not self.is_before_window
            and not self.is_expired
        )

    @property
    def effective_status(self) -> str:
        if self.status == "closed":
            return "closed"
        if self.is_expired:
            return "expired"
        if self.is_before_window:
            return "scheduled"
        if not self.is_allowed:
            return "paused"
        return "active"

    @property
    def remaining_seconds(self) -> int:
        if self.status == "closed" or self.is_expired:
            return 0
        delta = self.expires_at - utc_now()
        return max(0, int(delta.total_seconds()))

    @property
    def effective_classroom(self):
        return self.classroom or (self.course.classroom if self.course else None)

    def __repr__(self) -> str:
        return f"<AttendanceSession {self.session_code} ({self.effective_status})>"


class DynamicQRToken(BaseModel):
    """Short-lived rotating QR token (20-30s) bound to a specific subject, teacher, classroom & session."""

    __tablename__ = "dynamic_qr_tokens"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(
        db.Integer, db.ForeignKey("attendance_sessions.id"), nullable=False, index=True
    )
    token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    issued_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    used_count = db.Column(db.Integer, nullable=False, default=0)
    is_revoked = db.Column(db.Boolean, nullable=False, default=False)

    session = db.relationship("AttendanceSession", back_populates="qr_tokens")

    @property
    def is_currently_valid(self) -> bool:
        return not self.is_revoked and utc_now() <= self.expires_at

    def __repr__(self) -> str:
        return f"<DynamicQRToken session={self.session_id} token={self.token[:12]}...>"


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
    status = db.Column(db.String(20), nullable=False, default="present")  # present, absent, late
    verification_result = db.Column(db.String(255), nullable=False, default="Verified")
    face_confidence = db.Column(db.Float, nullable=True)
    distance_meters = db.Column(db.Float, nullable=True)
    gps_accuracy_meters = db.Column(db.Float, nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    device_info = db.Column(db.String(255), nullable=True)
    qr_token_used = db.Column(db.String(64), nullable=True)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    updated_reason = db.Column(db.String(300), nullable=True)
    updated_at = db.Column(db.DateTime, nullable=True)

    session = db.relationship("AttendanceSession", back_populates="records")
    student = db.relationship(
        "User", back_populates="attendance_records", foreign_keys=[student_id]
    )
    updated_by = db.relationship("User", foreign_keys=[updated_by_id])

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
    require_student_registry = db.Column(db.Boolean, nullable=False, default=False)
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
    Stores failed attendance verification attempts, suspicious proxy flags,
    teacher manual approvals, and admin/teacher attendance corrections.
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
    )  # rejected | manual_approval | admin_correction | teacher_correction
    rejection_category = db.Column(db.String(40), nullable=False, index=True)
    reason = db.Column(db.String(300), nullable=False)
    distance_meters = db.Column(db.Float, nullable=True)
    gps_accuracy_meters = db.Column(db.Float, nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    face_confidence = db.Column(db.Float, nullable=True)
    device_info = db.Column(db.String(255), nullable=True)
    is_suspicious = db.Column(db.Boolean, nullable=False, default=False, index=True)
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
            "expired_code": "Expired Session",
            "qr_expired_token": "Expired Dynamic QR",
            "qr_revoked": "Revoked QR Token",
            "closed_session": "Closed Session",
            "outside_time_window": "Outside Time Window",
            "teacher_not_allowed": "Teacher Not Allowed",
            "subject_mismatch": "Subject Mismatch",
            "not_enrolled": "Not Enrolled",
            "duplicate": "Duplicate Attempt",
            "no_face": "No Face Detected",
            "multiple_faces": "Multiple Faces",
            "face_mismatch": "Face Mismatch",
            "face_not_enrolled": "Face Not Enrolled",
            "face_quality": "Poor Face Image",
            "outside_campus": "Outside Campus / Classroom",
            "poor_gps_accuracy": "Unreliable GPS Accuracy",
            "location_missing": "Location Missing",
            "geofence_unconfigured": "Geofence Unconfigured",
            "impossible_travel": "Impossible Travel (Suspicious)",
            "rate_limited": "Rate Limited",
            "manual_approval": "Manual Approval",
            "admin_correction": "Admin Correction",
            "teacher_correction": "Teacher Correction",
        }
        category = self.rejection_category or ""
        return labels.get(category, category.replace("_", " ").title())

    def __repr__(self) -> str:
        return f"<AttendanceAuditLog {self.id} {self.event_type}:{self.rejection_category}>"


class EmailVerificationCode(BaseModel):
    """6-digit one-time email verification code for student registration."""

    __tablename__ = "email_verification_codes"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(150), nullable=False, index=True)
    code_hash = db.Column(db.String(256), nullable=False)
    purpose = db.Column(db.String(30), nullable=False, default="registration")
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    is_used = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    def set_code(self, code: str) -> None:
        self.code_hash = generate_password_hash(code.strip())

    def verify_code(self, code: str) -> bool:
        return check_password_hash(self.code_hash, (code or "").strip())

    @property
    def is_expired(self) -> bool:
        return utc_now() > self.expires_at

    def __repr__(self) -> str:
        return f"<EmailVerificationCode {self.email} used={self.is_used}>"


class StudentRegistry(BaseModel):
    """
    Official Admin-uploaded Excel sheet of university students.
    Prevents duplicate/multiple registrations per student and tracks who has registered.
    """

    __tablename__ = "student_registry"

    id = db.Column(db.Integer, primary_key=True)
    roll_no = db.Column(db.String(50), unique=True, nullable=False, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=True, index=True)
    department_code = db.Column(db.String(30), nullable=True)
    semester_number = db.Column(db.Integer, nullable=True)
    section_name = db.Column(db.String(20), nullable=True)
    academic_session = db.Column(db.String(32), nullable=True)
    is_registered = db.Column(db.Boolean, nullable=False, default=False, index=True)
    registered_user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    uploaded_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    registered_at = db.Column(db.DateTime, nullable=True)

    registered_user = db.relationship("User", foreign_keys=[registered_user_id])

    def __repr__(self) -> str:
        return f"<StudentRegistry {self.roll_no} registered={self.is_registered}>"
