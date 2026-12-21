from flask import current_app, jsonify, request
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from app.attendance import attendance_bp
from app.decorators import role_required
from app.extensions import db
from app.models import (
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    CampusSettings,
    Enrollment,
    utc_now,
)
from app.services.face_service import verify_face_image
from app.services.geofence_service import calculate_distance_meters, verify_geofence
from app.time_utils import format_pkt


def _classify_face_rejection(message: str) -> str:
    lower = (message or "").lower()
    if "multiple faces" in lower:
        return "multiple_faces"
    if "no face" in lower:
        return "no_face"
    if "not enrolled" in lower:
        return "face_not_enrolled"
    if "verification failed" in lower:
        return "face_mismatch"
    if "required" in lower:
        return "no_face"
    return "face_quality"


def _classify_geofence_rejection(message: str) -> str:
    lower = (message or "").lower()
    if "not configured" in lower:
        return "geofence_unconfigured"
    if "location rejected" in lower or "from campus center" in lower:
        return "outside_campus"
    return "location_missing"


def _try_distance_meters(latitude, longitude, campus: CampusSettings):
    if not campus.is_geofence_configured or latitude in (None, "") or longitude in (None, ""):
        return None
    try:
        lat = float(latitude)
        lon = float(longitude)
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return round(
                calculate_distance_meters(lat, lon, float(campus.latitude), float(campus.longitude)),
                1,
            )
    except (TypeError, ValueError):
        return None
    return None


def _log_rejected_attempt(
    student_id: int,
    att_session,
    submitted_code: str,
    category: str,
    reason: str,
    distance_meters=None,
    face_confidence=None,
    reviewable: bool = True,
) -> None:
    """Persist rejected verification attempt metadata (never stores raw webcam images)."""
    entry = AttendanceAuditLog(
        student_id=student_id,
        course_id=att_session.course_id if att_session else None,
        session_id=att_session.id if att_session else None,
        submitted_code=(submitted_code or "")[:64] or None,
        event_type="rejected",
        rejection_category=category,
        reason=(reason or "Attendance verification rejected.")[:300],
        distance_meters=distance_meters,
        face_confidence=face_confidence,
        review_status="pending" if (reviewable and att_session is not None) else "n/a",
        created_at=utc_now(),
    )
    db.session.add(entry)
    db.session.commit()


@attendance_bp.route("/subject-status/<int:course_id>", methods=["GET"])
@role_required("student")
def subject_attendance_status(course_id: int):
    """Return whether the teacher currently allows attendance for the selected enrolled subject."""
    enrollment = Enrollment.query.filter_by(
        student_id=current_user.id, course_id=course_id
    ).first()
    if not enrollment:
        return (
            jsonify(
                {
                    "enrolled": False,
                    "allowed": False,
                    "message": "You are not enrolled in this subject.",
                }
            ),
            403,
        )

    now = utc_now()
    open_session = (
        AttendanceSession.query.filter(
            AttendanceSession.course_id == course_id,
            AttendanceSession.status == "active",
            AttendanceSession.expires_at >= now,
        )
        .order_by(AttendanceSession.starts_at.desc())
        .first()
    )

    if not open_session:
        return jsonify(
            {
                "enrolled": True,
                "allowed": False,
                "status": "closed",
                "message": "No active attendance session for this subject right now. Wait for your teacher to start and allow attendance.",
            }
        )

    if not open_session.is_allowed:
        return jsonify(
            {
                "enrolled": True,
                "allowed": False,
                "status": "paused",
                "message": "Session is created, but teacher has not allowed attendance yet (paused).",
            }
        )

    already = AttendanceRecord.query.filter_by(
        session_id=open_session.id, student_id=current_user.id
    ).first()
    if already:
        return jsonify(
            {
                "enrolled": True,
                "allowed": True,
                "already_marked": True,
                "status": "marked",
                "message": f"You already marked attendance for this session at {format_pkt(already.marked_at, '%H:%M:%S PKT')}.",
            }
        )

    return jsonify(
        {
            "enrolled": True,
            "allowed": True,
            "already_marked": False,
            "status": "active",
            "session_title": open_session.title,
            "remaining_seconds": open_session.remaining_seconds,
            "message": f"Teacher allowed attendance for {open_session.course.course_code} ({open_session.title}). Enter or scan the session QR code to proceed.",
        }
    )


@attendance_bp.route("/validate-code", methods=["POST"])
@role_required("student")
def validate_code():
    """Quick pre-check for a scanned or entered session code (re-validated on final submit)."""
    payload = request.get_json(silent=True) or request.form
    code = (payload.get("session_code") or "").strip().upper()
    raw_course_id = payload.get("course_id")

    if not code:
        return jsonify({"valid": False, "message": "Please enter or scan a session code."}), 400

    att_session = AttendanceSession.query.filter_by(session_code=code).first()
    if not att_session:
        return jsonify({"valid": False, "message": "Invalid session code. Please verify and try again."}), 404

    if raw_course_id not in (None, ""):
        try:
            selected_course_id = int(raw_course_id)
        except (TypeError, ValueError):
            return jsonify({"valid": False, "message": "Invalid subject selected."}), 400
        if selected_course_id != att_session.course_id:
            return (
                jsonify(
                    {
                        "valid": False,
                        "message": (
                            f"Subject mismatch: this code belongs to {att_session.course.course_code} "
                            f"({att_session.course.course_name}), not the selected subject."
                        ),
                    }
                ),
                400,
            )

    if att_session.status == "closed":
        return jsonify({"valid": False, "message": "This attendance session has been closed by the teacher."}), 400

    if att_session.is_expired:
        return jsonify({"valid": False, "message": "This attendance session code has expired."}), 400

    if not att_session.is_allowed:
        return (
            jsonify(
                {
                    "valid": False,
                    "message": "Teacher has not allowed attendance for this session yet (currently paused).",
                }
            ),
            400,
        )

    enrolled = Enrollment.query.filter_by(
        student_id=current_user.id, course_id=att_session.course_id
    ).first()
    if not enrolled:
        return (
            jsonify(
                {
                    "valid": False,
                    "message": f"You are not enrolled in {att_session.course.course_code} ({att_session.course.course_name}).",
                }
            ),
            403,
        )

    existing = AttendanceRecord.query.filter_by(
        session_id=att_session.id, student_id=current_user.id
    ).first()
    if existing:
        return (
            jsonify(
                {
                    "valid": False,
                    "message": f"Attendance already marked for this session at {format_pkt(existing.marked_at, '%H:%M:%S PKT')}.",
                }
            ),
            409,
        )

    return jsonify(
        {
            "valid": True,
            "course_code": att_session.course.course_code,
            "course_name": att_session.course.course_name,
            "session_title": att_session.title,
            "remaining_seconds": att_session.remaining_seconds,
            "message": f"Code verified for {att_session.course.course_code} — {att_session.title}.",
        }
    )


@attendance_bp.route("/submit", methods=["POST"])
@role_required("student")
def submit_attendance():
    """
    Complete multi-factor attendance submission workflow (Blueprint Section 9):
      1. Validate session code exists, is active, and has not expired.
      2. Validate student is enrolled in the session's course.
      3. Prevent duplicate attendance for the same session.
      4. Verify live webcam face capture against the student's enrolled FaceProfile.
      5. Verify browser geolocation against the configured campus geofence.
      6. Persist AttendanceRecord with UTC timestamp only if ALL validations pass.
    """
    payload = (request.get_json(silent=True) or {}) if request.is_json else request.form

    session_code = (payload.get("session_code") or "").strip().upper()
    raw_course_id = payload.get("course_id")
    face_image = payload.get("face_image")
    latitude = payload.get("latitude")
    longitude = payload.get("longitude")

    checks = {
        "session": {"passed": False, "detail": ""},
        "enrollment": {"passed": False, "detail": ""},
        "duplicate": {"passed": False, "detail": ""},
        "face": {"passed": False, "detail": ""},
        "geofence": {"passed": False, "detail": ""},
    }

    campus = CampusSettings.get_current(current_app.config)
    measured_distance = _try_distance_meters(latitude, longitude, campus)

    # Step 1: Session code & expiry check
    if not session_code:
        checks["session"]["detail"] = "Session code is required."
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=None,
            submitted_code="",
            category="invalid_code",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            reviewable=False,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    att_session = AttendanceSession.query.filter_by(session_code=session_code).first()
    if not att_session:
        checks["session"]["detail"] = "Invalid session code."
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=None,
            submitted_code=session_code,
            category="invalid_code",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            reviewable=False,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 404

    if raw_course_id not in (None, ""):
        try:
            selected_course_id = int(raw_course_id)
        except (TypeError, ValueError):
            checks["session"]["detail"] = "Invalid subject selected."
            return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400
        if selected_course_id != att_session.course_id:
            checks["session"]["detail"] = (
                f"Subject mismatch: this code belongs to {att_session.course.course_code} "
                f"({att_session.course.course_name}), not the selected subject."
            )
            _log_rejected_attempt(
                student_id=current_user.id,
                att_session=att_session,
                submitted_code=session_code,
                category="subject_mismatch",
                reason=checks["session"]["detail"],
                distance_meters=measured_distance,
                reviewable=False,
            )
            return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    if att_session.status == "closed":
        checks["session"]["detail"] = "Attendance session is already closed."
        enrolled_for_review = (
            Enrollment.query.filter_by(
                student_id=current_user.id, course_id=att_session.course_id
            ).first()
            is not None
        )
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="closed_session",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            reviewable=enrolled_for_review,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    if att_session.is_expired:
        checks["session"]["detail"] = "Attendance session code has expired."
        enrolled_for_review = (
            Enrollment.query.filter_by(
                student_id=current_user.id, course_id=att_session.course_id
            ).first()
            is not None
        )
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="expired_code",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            reviewable=enrolled_for_review,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    if not att_session.is_allowed:
        checks["session"]["detail"] = (
            "Teacher has not allowed attendance for this session yet (currently paused)."
        )
        enrolled_for_review = (
            Enrollment.query.filter_by(
                student_id=current_user.id, course_id=att_session.course_id
            ).first()
            is not None
        )
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="teacher_not_allowed",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            reviewable=enrolled_for_review,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    checks["session"] = {
        "passed": True,
        "detail": f"Active session: {att_session.course.course_code} ({att_session.title})",
    }

    # Step 2: Enrollment check
    enrollment = Enrollment.query.filter_by(
        student_id=current_user.id, course_id=att_session.course_id
    ).first()
    if not enrollment:
        checks["enrollment"]["detail"] = (
            f"You are not enrolled in {att_session.course.course_code} — {att_session.course.course_name}."
        )
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="not_enrolled",
            reason=checks["enrollment"]["detail"],
            distance_meters=measured_distance,
            reviewable=False,
        )
        return jsonify({"success": False, "message": checks["enrollment"]["detail"], "checks": checks}), 403

    checks["enrollment"] = {"passed": True, "detail": f"Enrolled in {att_session.course.course_code}"}

    # Step 3: Duplicate attendance check
    duplicate = AttendanceRecord.query.filter_by(
        session_id=att_session.id, student_id=current_user.id
    ).first()
    if duplicate:
        checks["duplicate"]["detail"] = (
            f"Duplicate submission rejected: attendance was already recorded at "
            f"{format_pkt(duplicate.marked_at, '%Y-%m-%d %H:%M:%S PKT')}."
        )
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="duplicate",
            reason=checks["duplicate"]["detail"],
            distance_meters=measured_distance,
            reviewable=False,
        )
        return jsonify({"success": False, "message": checks["duplicate"]["detail"], "checks": checks}), 409

    checks["duplicate"] = {"passed": True, "detail": "No prior attendance recorded for this session"}

    # Step 4: Face verification check (modular service)
    stored_encoding = current_user.face_profile.face_encoding if current_user.face_profile else None
    face_res = verify_face_image(
        live_image=face_image,
        stored_encoding_json=stored_encoding,
        threshold=campus.face_match_threshold,
        enabled=campus.face_verification_enabled,
        models_dir=current_app.config.get("FACE_MODELS_DIR"),
    )
    checks["face"] = {"passed": face_res.passed, "detail": face_res.message}
    if not face_res.passed:
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category=_classify_face_rejection(face_res.message),
            reason=face_res.message,
            distance_meters=measured_distance,
            face_confidence=face_res.confidence if face_res.confidence > 0 else None,
            reviewable=True,
        )
        return jsonify({"success": False, "message": face_res.message, "checks": checks}), 400

    # Step 5: Geofence check (modular service)
    geo_res = verify_geofence(
        student_lat=latitude,
        student_lon=longitude,
        campus_lat=campus.latitude,
        campus_lon=campus.longitude,
        radius_meters=campus.radius_meters,
        enabled=campus.geofence_enabled,
    )
    checks["geofence"] = {
        "passed": geo_res.passed,
        "detail": geo_res.message,
        "distance_meters": geo_res.distance_meters,
        "radius_meters": geo_res.radius_meters,
    }
    if not geo_res.passed:
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category=_classify_geofence_rejection(geo_res.message),
            reason=geo_res.message,
            distance_meters=geo_res.distance_meters,
            face_confidence=face_res.confidence if campus.face_verification_enabled else None,
            reviewable=True,
        )
        return (
            jsonify(
                {
                    "success": False,
                    "message": geo_res.message,
                    "distance_meters": geo_res.distance_meters,
                    "radius_meters": geo_res.radius_meters,
                    "checks": checks,
                }
            ),
            400,
        )

    # Step 6: Save verified attendance record with timestamp
    face_part = (
        f"Face {round(face_res.confidence * 100, 1)}% ({face_res.engine})"
        if campus.face_verification_enabled
        else "Face check disabled"
    )
    geo_part = (
        f"Geofence {geo_res.distance_meters:.1f}m / {int(geo_res.radius_meters)}m"
        if geo_res.distance_meters is not None
        else "Geofence disabled"
    )
    verification_summary = f"{face_part} | {geo_part}"
    record = AttendanceRecord(
        session_id=att_session.id,
        student_id=current_user.id,
        marked_at=utc_now(),
        status="present",
        verification_result=verification_summary,
        face_confidence=face_res.confidence if campus.face_verification_enabled else None,
        distance_meters=geo_res.distance_meters,
        latitude=float(latitude) if latitude not in (None, "") else None,
        longitude=float(longitude) if longitude not in (None, "") else None,
    )
    db.session.add(record)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        msg = "Duplicate submission rejected: attendance was already recorded for this session."
        checks["duplicate"] = {"passed": False, "detail": msg}
        return jsonify({"success": False, "message": msg, "checks": checks}), 409

    return (
        jsonify(
            {
                "success": True,
                "message": (
                    f"Attendance marked successfully for {att_session.course.course_code} — "
                    f"{att_session.title}!"
                ),
                "distance_meters": geo_res.distance_meters,
                "radius_meters": geo_res.radius_meters,
                "record": {
                    "id": record.id,
                    "course_code": att_session.course.course_code,
                    "course_name": att_session.course.course_name,
                    "marked_at": format_pkt(record.marked_at, "%Y-%m-%d %H:%M:%S PKT"),
                    "distance_meters": record.distance_meters,
                    "verification_result": record.verification_result,
                },
                "checks": checks,
            }
        ),
        201,
    )
