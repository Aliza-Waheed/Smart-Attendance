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
from app.services.anti_proxy_service import (
    attendance_rate_limiter,
    check_impossible_travel,
    extract_device_summary,
)
from app.services.face_service import verify_face_image
from app.services.geofence_service import calculate_distance_meters, verify_geofence
from app.services.qr_service import resolve_submitted_code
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


def _resolve_geofence_target(att_session: AttendanceSession | None, campus: CampusSettings):
    """
    Prefer classroom-level GPS coordinates & radius when assigned and configured;
    otherwise fall back to campus-level settings.
    Returns (lat, lon, radius_meters, max_accuracy_meters, zone_name).
    """
    classroom = att_session.effective_classroom if att_session is not None else None
    if classroom is not None and classroom.has_gps:
        return (
            classroom.latitude,
            classroom.longitude,
            float(classroom.radius_meters),
            float(classroom.max_accuracy_meters),
            f"classroom {classroom.name}",
        )
    return (
        campus.latitude,
        campus.longitude,
        float(campus.radius_meters),
        None,
        campus.campus_name or "campus center",
    )


def _try_parse_float(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _try_distance_meters(
    lat: float | None,
    lon: float | None,
    target_lat: float | None,
    target_lon: float | None,
) -> float | None:
    if lat is None or lon is None or target_lat is None or target_lon is None:
        return None
    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return round(calculate_distance_meters(lat, lon, target_lat, target_lon), 1)
    return None


def _log_rejected_attempt(
    student_id: int,
    att_session: AttendanceSession | None,
    submitted_code: str,
    category: str,
    reason: str,
    distance_meters: float | None = None,
    gps_accuracy_meters: float | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    face_confidence: float | None = None,
    device_info: str | None = None,
    is_suspicious: bool = False,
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
        gps_accuracy_meters=gps_accuracy_meters,
        latitude=latitude,
        longitude=longitude,
        face_confidence=face_confidence,
        device_info=(device_info or "")[:250] or None,
        is_suspicious=is_suspicious,
        review_status="pending" if (reviewable and att_session is not None) else "n/a",
        created_at=utc_now(),
    )
    db.session.add(entry)
    db.session.commit()


@attendance_bp.route("/subject-status/<int:course_id>", methods=["GET"])
@role_required("student")
def subject_attendance_status(course_id: int):
    """Return live teacher-approval & classroom geofence status for the selected enrolled subject."""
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

    campus = CampusSettings.get_current(current_app.config)
    t_lat, t_lon, t_rad, t_acc, t_name = _resolve_geofence_target(open_session, campus)
    zone_info = {
        "zone_name": t_name,
        "latitude": t_lat,
        "longitude": t_lon,
        "radius_meters": t_rad,
        "max_accuracy_meters": t_acc,
        "configured": t_lat is not None and t_lon is not None,
    }

    if not open_session:
        return jsonify(
            {
                "enrolled": True,
                "allowed": False,
                "status": "closed",
                "zone": zone_info,
                "message": "No active attendance session for this subject right now. Wait for your teacher to start and allow attendance.",
            }
        )

    if open_session.is_before_window and open_session.attendance_opens_at is not None:
        return jsonify(
            {
                "enrolled": True,
                "allowed": False,
                "status": "scheduled",
                "zone": zone_info,
                "message": (
                    f"Attendance window opens at "
                    f"{format_pkt(open_session.attendance_opens_at, '%H:%M PKT')}."
                ),
            }
        )

    if not open_session.is_allowed:
        return jsonify(
            {
                "enrolled": True,
                "allowed": False,
                "status": "paused",
                "zone": zone_info,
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
                "zone": zone_info,
                "message": f"You already marked attendance for this session at {format_pkt(already.marked_at, '%H:%M:%S PKT')}.",
            }
        )

    classroom_label = (
        f" in {open_session.effective_classroom.name}"
        if open_session.effective_classroom is not None
        else ""
    )
    return jsonify(
        {
            "enrolled": True,
            "allowed": True,
            "already_marked": False,
            "status": "active",
            "session_title": open_session.title,
            "remaining_seconds": open_session.remaining_seconds,
            "zone": zone_info,
            "message": (
                f"Teacher allowed attendance for {open_session.course.course_code} "
                f"({open_session.title}){classroom_label}. Scan the live rotating QR code to proceed."
            ),
        }
    )


@attendance_bp.route("/validate-code", methods=["POST"])
@role_required("student")
def validate_code():
    """Quick pre-check for a scanned dynamic QR token or manual session code."""
    payload = request.get_json(silent=True) or request.form
    code = (payload.get("qr_token") or payload.get("session_code") or "").strip().upper()
    raw_course_id = payload.get("course_id")

    att_session, _dyn_token, err_cat, err_msg = resolve_submitted_code(code)
    if err_cat or att_session is None:
        status_code = 404 if err_cat == "invalid_code" and code else 400
        return jsonify({"valid": False, "message": err_msg or "Invalid code."}), status_code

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

    if att_session.is_before_window and att_session.attendance_opens_at is not None:
        return (
            jsonify(
                {
                    "valid": False,
                    "message": (
                        f"Attendance window has not opened yet (opens at "
                        f"{format_pkt(att_session.attendance_opens_at, '%H:%M PKT')})."
                    ),
                }
            ),
            400,
        )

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
    Multi-layer Anti-Proxy Attendance Submission Workflow:
      1. Rate limiting & device logging.
      2. Dynamic rotating QR token (or manual fallback) & subject binding check.
      3. Server-side attendance time window (PKT), teacher approval, and expiry check.
      4. Course enrollment & duplicate check.
      5. OpenCV YuNet + SFace live face verification.
      6. Impossible-travel detection + classroom/campus GPS geofence & accuracy check.
      7. Persist AttendanceRecord with UTC timestamp only if ALL checks pass.
    """
    payload = (request.get_json(silent=True) or {}) if request.is_json else request.form

    session_code = (payload.get("qr_token") or payload.get("session_code") or "").strip().upper()
    raw_course_id = payload.get("course_id")
    face_image = payload.get("face_image")
    latitude = payload.get("latitude")
    longitude = payload.get("longitude")
    gps_accuracy = payload.get("gps_accuracy")
    device_info = extract_device_summary(request.headers.get("User-Agent"))

    lat_val = _try_parse_float(latitude)
    lon_val = _try_parse_float(longitude)
    acc_val = _try_parse_float(gps_accuracy)

    checks = {
        "session": {"passed": False, "detail": ""},
        "enrollment": {"passed": False, "detail": ""},
        "duplicate": {"passed": False, "detail": ""},
        "face": {"passed": False, "detail": ""},
        "geofence": {"passed": False, "detail": ""},
    }

    # Anti-proxy API rate limiting (configurable; enabled by default)
    if current_app.config.get("ATTENDANCE_RATE_LIMIT_ENABLED", True):
        max_att = int(current_app.config.get("ATTENDANCE_RATE_LIMIT_MAX", 25))
        blocked, retry_after = attendance_rate_limiter.check_and_record(
            current_user.id, max_attempts=max_att, window_seconds=300
        )
        if blocked:
            msg = f"Too many attendance attempts. Please wait {retry_after} seconds before retrying."
            checks["session"]["detail"] = msg
            _log_rejected_attempt(
                student_id=current_user.id,
                att_session=None,
                submitted_code=session_code,
                category="rate_limited",
                reason=msg,
                latitude=lat_val,
                longitude=lon_val,
                gps_accuracy_meters=acc_val,
                device_info=device_info,
                is_suspicious=True,
                reviewable=False,
            )
            return jsonify({"success": False, "message": msg, "checks": checks}), 429

    campus = CampusSettings.get_current(current_app.config)

    # Step 1: Resolve dynamic QR token or session code
    att_session, dyn_token, qr_err_cat, qr_err_msg = resolve_submitted_code(session_code)
    t_lat, t_lon, t_rad, t_max_acc, t_zone_name = _resolve_geofence_target(att_session, campus)
    measured_distance = _try_distance_meters(lat_val, lon_val, t_lat, t_lon)

    if qr_err_cat or att_session is None:
        checks["session"]["detail"] = qr_err_msg or "Invalid session code."
        is_qr_abuse = qr_err_cat in ("qr_expired_token", "qr_revoked")
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category=qr_err_cat or "invalid_code",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            device_info=device_info,
            is_suspicious=is_qr_abuse,
            reviewable=att_session is not None,
        )
        http_status = 404 if (qr_err_cat == "invalid_code" and session_code) else 400
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), http_status

    # Step 1B: Subject selection match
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
                gps_accuracy_meters=acc_val,
                latitude=lat_val,
                longitude=lon_val,
                device_info=device_info,
                is_suspicious=True,
                reviewable=False,
            )
            return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    enrolled_for_review = (
        Enrollment.query.filter_by(
            student_id=current_user.id, course_id=att_session.course_id
        ).first()
        is not None
    )

    if att_session.status == "closed":
        checks["session"]["detail"] = "Attendance session is already closed."
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="closed_session",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            device_info=device_info,
            reviewable=enrolled_for_review,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    if att_session.is_before_window and att_session.attendance_opens_at is not None:
        checks["session"]["detail"] = (
            f"Outside attendance time window: attendance opens at "
            f"{format_pkt(att_session.attendance_opens_at, '%H:%M PKT')}."
        )
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="outside_time_window",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            device_info=device_info,
            reviewable=enrolled_for_review,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    if att_session.is_expired:
        checks["session"]["detail"] = "Attendance session code has expired."
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="expired_code",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            device_info=device_info,
            reviewable=enrolled_for_review,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    if not att_session.is_allowed:
        checks["session"]["detail"] = (
            "Teacher has not allowed attendance for this session yet (currently paused)."
        )
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category="teacher_not_allowed",
            reason=checks["session"]["detail"],
            distance_meters=measured_distance,
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            device_info=device_info,
            reviewable=enrolled_for_review,
        )
        return jsonify({"success": False, "message": checks["session"]["detail"], "checks": checks}), 400

    qr_kind = "Dynamic QR verified" if dyn_token is not None else "Active session"
    checks["session"] = {
        "passed": True,
        "detail": f"{qr_kind}: {att_session.course.course_code} ({att_session.title})",
    }

    # Step 2: Enrollment check
    if not enrolled_for_review:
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
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            device_info=device_info,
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
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            device_info=device_info,
            reviewable=False,
        )
        return jsonify({"success": False, "message": checks["duplicate"]["detail"], "checks": checks}), 409

    checks["duplicate"] = {"passed": True, "detail": "No prior attendance recorded for this session"}

    # Step 4: Face verification check (OpenCV YuNet + SFace)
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
        cat = _classify_face_rejection(face_res.message)
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category=cat,
            reason=face_res.message,
            distance_meters=measured_distance,
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            face_confidence=face_res.confidence if face_res.confidence > 0 else None,
            device_info=device_info,
            is_suspicious=cat in ("face_mismatch", "multiple_faces"),
            reviewable=True,
        )
        return jsonify({"success": False, "message": face_res.message, "checks": checks}), 400

    # Step 5A: Classroom or Campus Geofence & GPS Accuracy Check
    geo_res = verify_geofence(
        student_lat=latitude,
        student_lon=longitude,
        campus_lat=t_lat,
        campus_lon=t_lon,
        radius_meters=t_rad,
        enabled=campus.geofence_enabled,
        gps_accuracy_meters=acc_val,
        max_accuracy_meters=t_max_acc,
        zone_name=t_zone_name,
    )
    checks["geofence"] = {
        "passed": geo_res.passed,
        "detail": geo_res.message,
        "distance_meters": geo_res.distance_meters,
        "radius_meters": geo_res.radius_meters,
    }
    if not geo_res.passed:
        geo_cat = geo_res.error_category or "outside_campus"
        _log_rejected_attempt(
            student_id=current_user.id,
            att_session=att_session,
            submitted_code=session_code,
            category=geo_cat,
            reason=geo_res.message,
            distance_meters=geo_res.distance_meters,
            gps_accuracy_meters=acc_val,
            latitude=lat_val,
            longitude=lon_val,
            face_confidence=face_res.confidence if campus.face_verification_enabled else None,
            device_info=device_info,
            is_suspicious=geo_cat == "outside_campus",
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

    # Step 5B: Impossible travel / suspicious GPS jump check (runs after zone match)
    if campus.geofence_enabled and lat_val is not None and lon_val is not None:
        is_jump, jump_msg = check_impossible_travel(current_user.id, lat_val, lon_val)
        if is_jump:
            checks["anti_proxy"] = {"passed": False, "detail": jump_msg}
            _log_rejected_attempt(
                student_id=current_user.id,
                att_session=att_session,
                submitted_code=session_code,
                category="impossible_travel",
                reason=jump_msg,
                distance_meters=geo_res.distance_meters,
                gps_accuracy_meters=acc_val,
                latitude=lat_val,
                longitude=lon_val,
                face_confidence=face_res.confidence if campus.face_verification_enabled else None,
                device_info=device_info,
                is_suspicious=True,
                reviewable=True,
            )
            return jsonify({"success": False, "message": jump_msg, "checks": checks}), 400

    # Step 6: Save verified attendance record with timestamp
    face_part = (
        f"Face {round(face_res.confidence * 100, 1)}% ({face_res.engine})"
        if campus.face_verification_enabled
        else "Face check disabled"
    )
    geo_part = (
        f"Geofence {geo_res.distance_meters:.1f}m / {int(geo_res.radius_meters)}m ({t_zone_name})"
        if geo_res.distance_meters is not None
        else "Geofence disabled"
    )
    qr_part = "Dynamic QR" if dyn_token is not None else "Code"
    verification_summary = f"{qr_part} | {face_part} | {geo_part}"[:255]

    if dyn_token is not None:
        dyn_token.used_count += 1

    record = AttendanceRecord(
        session_id=att_session.id,
        student_id=current_user.id,
        marked_at=utc_now(),
        status="present",
        verification_result=verification_summary,
        face_confidence=face_res.confidence if campus.face_verification_enabled else None,
        distance_meters=geo_res.distance_meters,
        gps_accuracy_meters=acc_val,
        latitude=lat_val,
        longitude=lon_val,
        device_info=device_info,
        qr_token_used=dyn_token.token if dyn_token is not None else None,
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
