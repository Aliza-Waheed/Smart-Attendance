import csv
from datetime import UTC, datetime, timedelta
from io import StringIO

from flask import (
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user

from app.decorators import role_required
from app.extensions import db
from app.models import (
    DAY_NAMES,
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    Classroom,
    ClassSchedule,
    Course,
    Enrollment,
    User,
    utc_now,
)
from app.services.export_service import build_excel_bytes, build_pdf_bytes
from app.services.qr_service import (
    generate_qr_base64,
    generate_qr_png_bytes,
    generate_session_code,
    issue_dynamic_qr_token,
)
from app.services.report_service import (
    build_course_live_overview,
    build_low_attendance_alerts,
    build_subject_wise_summary,
)
from app.teacher import teacher_bp
from app.time_utils import PKT_TZ, format_pkt, pkt_date_to_utc_range, pkt_now


def _parse_pkt_hhmm_to_utc(hhmm: str) -> datetime | None:
    """Convert today's PKT HH:MM time string to naive UTC datetime."""
    raw = (hhmm or "").strip()
    if not raw:
        return None
    try:
        parts = raw.split(":")
        hour, minute = int(parts[0]), int(parts[1])
        today_pkt = pkt_now()
        dt_pkt = today_pkt.replace(hour=hour, minute=minute, second=0, microsecond=0, tzinfo=PKT_TZ)
        return dt_pkt.astimezone(UTC).replace(tzinfo=None)
    except (ValueError, IndexError):
        return None


def _get_teacher_session_or_403(session_id: int) -> AttendanceSession:
    session_obj = db.get_or_404(AttendanceSession, session_id)
    if session_obj.teacher_id != current_user.id:
        abort(403)
    return session_obj


@teacher_bp.route("/dashboard")
@role_required("teacher")
def dashboard():
    assigned_courses = (
        Course.query.filter_by(teacher_id=current_user.id)
        .order_by(Course.course_code.asc())
        .all()
    )
    course_ids = [c.id for c in assigned_courses]

    recent_sessions = (
        AttendanceSession.query.filter_by(teacher_id=current_user.id)
        .order_by(AttendanceSession.starts_at.desc())
        .limit(8)
        .all()
    )

    total_sessions = AttendanceSession.query.filter_by(teacher_id=current_user.id).count()
    now = utc_now()
    active_sessions = AttendanceSession.query.filter(
        AttendanceSession.teacher_id == current_user.id,
        AttendanceSession.status == "active",
        AttendanceSession.is_allowed.is_(True),
        AttendanceSession.expires_at >= now,
    ).count()

    total_records = (
        AttendanceRecord.query.join(AttendanceSession)
        .filter(AttendanceSession.teacher_id == current_user.id)
        .count()
    )

    total_enrolled_students = (
        Enrollment.query.filter(Enrollment.course_id.in_(course_ids)).count() if course_ids else 0
    )

    course_overview = build_course_live_overview(assigned_courses)

    return render_template(
        "teacher/dashboard.html",
        courses=assigned_courses,
        course_overview=course_overview,
        recent_sessions=recent_sessions,
        stats={
            "assigned_courses": len(assigned_courses),
            "total_sessions": total_sessions,
            "active_sessions": active_sessions,
            "total_records": total_records,
            "total_enrollments": total_enrolled_students,
        },
    )


@teacher_bp.route("/sessions")
@role_required("teacher")
def sessions():
    course_id = request.args.get("course_id", type=int)
    assigned_courses = (
        Course.query.filter_by(teacher_id=current_user.id)
        .order_by(Course.course_code.asc())
        .all()
    )

    query = AttendanceSession.query.filter_by(teacher_id=current_user.id)
    if course_id:
        query = query.filter_by(course_id=course_id)

    session_list = query.order_by(AttendanceSession.starts_at.desc()).all()
    return render_template(
        "teacher/sessions.html",
        sessions=session_list,
        courses=assigned_courses,
        selected_course_id=course_id,
    )


@teacher_bp.route("/schedules")
@role_required("teacher")
def schedules():
    assigned_courses = (
        Course.query.filter_by(teacher_id=current_user.id)
        .order_by(Course.course_code.asc())
        .all()
    )
    course_rosters = []
    for c in assigned_courses:
        students = (
            User.query.join(Enrollment, Enrollment.student_id == User.id)
            .filter(Enrollment.course_id == c.id)
            .order_by(User.student_roll_no.asc(), User.full_name.asc())
            .all()
        )
        scheds = (
            ClassSchedule.query.filter_by(course_id=c.id)
            .order_by(ClassSchedule.day_of_week.asc(), ClassSchedule.start_time.asc())
            .all()
        )
        course_rosters.append(
            {
                "course": c,
                "students": students,
                "schedules": scheds,
            }
        )
    return render_template(
        "teacher/schedules.html",
        course_rosters=course_rosters,
        day_names=DAY_NAMES,
    )


@teacher_bp.route("/sessions/create", methods=["GET", "POST"])
@role_required("teacher")
def create_session():
    assigned_courses = (
        Course.query.filter_by(teacher_id=current_user.id)
        .order_by(Course.course_code.asc())
        .all()
    )
    classrooms = Classroom.query.order_by(Classroom.name.asc()).all()

    if request.method == "POST":
        course_id = request.form.get("course_id", type=int)
        title = (request.form.get("title") or "").strip() or "Class Attendance Session"
        duration_minutes = request.form.get("duration_minutes", type=int) or 10
        classroom_id = request.form.get("classroom_id", type=int) or None
        qr_rotation_seconds = request.form.get("qr_rotation_seconds", type=int) or 25
        qr_rotation_seconds = max(15, min(60, qr_rotation_seconds))
        open_time_str = (request.form.get("open_time") or "").strip()
        close_time_str = (request.form.get("close_time") or "").strip()

        # Supports explicit "allow_immediately" field ("0"/"false" starts paused; default True)
        raw_allow = request.form.get("allow_immediately")
        if raw_allow is None:
            is_allowed = True
        else:
            is_allowed = raw_allow.strip().lower() not in ("0", "false", "no", "off")

        course = Course.query.filter_by(id=course_id, teacher_id=current_user.id).first()
        if not course:
            flash("Please select one of your assigned subjects.", "danger")
            return redirect(url_for("teacher.create_session"))

        if duration_minutes < 1 or duration_minutes > 180:
            flash("Session duration must be between 1 and 180 minutes.", "danger")
            return redirect(url_for("teacher.create_session"))

        now = utc_now()
        attendance_opens_at = None
        expires_at = now + timedelta(minutes=duration_minutes)

        if open_time_str or close_time_str:
            open_utc = _parse_pkt_hhmm_to_utc(open_time_str) if open_time_str else now
            close_utc = _parse_pkt_hhmm_to_utc(close_time_str) if close_time_str else None
            if open_time_str and open_utc is None:
                flash("Invalid attendance open time format (use HH:MM).", "danger")
                return redirect(url_for("teacher.create_session"))
            if close_time_str and close_utc is None:
                flash("Invalid attendance close time format (use HH:MM).", "danger")
                return redirect(url_for("teacher.create_session"))
            if open_utc is not None:
                attendance_opens_at = open_utc
            if close_utc is not None:
                if attendance_opens_at and close_utc <= attendance_opens_at:
                    flash("Attendance close time must be after open time.", "danger")
                    return redirect(url_for("teacher.create_session"))
                expires_at = close_utc
            elif attendance_opens_at is not None:
                expires_at = attendance_opens_at + timedelta(minutes=duration_minutes)

        effective_classroom_id = classroom_id or course.classroom_id

        # Generate a guaranteed unique random fallback code
        code = generate_session_code()
        while AttendanceSession.query.filter_by(session_code=code).first():
            code = generate_session_code()

        new_session = AttendanceSession(
            course_id=course.id,
            teacher_id=current_user.id,
            classroom_id=effective_classroom_id,
            title=title,
            session_code=code,
            starts_at=now,
            attendance_opens_at=attendance_opens_at,
            expires_at=expires_at,
            qr_rotation_seconds=qr_rotation_seconds,
            status="active",
            is_allowed=is_allowed,
        )
        db.session.add(new_session)
        db.session.commit()

        # Issue initial rotating dynamic QR token
        issue_dynamic_qr_token(new_session, force_new=True)

        state_msg = (
            "Students are allowed to mark attendance now."
            if is_allowed
            else "Session created in paused mode. Click 'Allow Attendance' when ready."
        )
        flash(
            f"Attendance session created for {course.course_code} (Code: {code}, rotating QR every {qr_rotation_seconds}s). {state_msg}",
            "success",
        )
        return redirect(url_for("teacher.session_detail", session_id=new_session.id))

    preselect_course_id = request.args.get("course_id", type=int)
    return render_template(
        "teacher/create_session.html",
        courses=assigned_courses,
        classrooms=classrooms,
        preselect_course_id=preselect_course_id,
    )


@teacher_bp.route("/sessions/<int:session_id>")
@role_required("teacher")
def session_detail(session_id: int):
    session_obj = _get_teacher_session_or_403(session_id)
    records = (
        AttendanceRecord.query.filter_by(session_id=session_obj.id)
        .order_by(AttendanceRecord.marked_at.desc())
        .all()
    )
    present_student_ids = {r.student_id for r in records}

    enrolled_students = (
        User.query.join(Enrollment, Enrollment.student_id == User.id)
        .filter(Enrollment.course_id == session_obj.course_id)
        .order_by(User.student_roll_no.asc(), User.full_name.asc())
        .all()
    )
    absent_students = [s for s in enrolled_students if s.id not in present_student_ids]

    pending_logs = (
        AttendanceAuditLog.query.filter_by(
            session_id=session_obj.id,
            event_type="rejected",
            review_status="pending",
        )
        .order_by(AttendanceAuditLog.created_at.desc())
        .limit(50)
        .all()
    )

    active_qr_token = None
    if session_obj.is_open:
        active_qr_token = issue_dynamic_qr_token(session_obj)
        qr_data_uri = generate_qr_base64(active_qr_token.token)
    else:
        qr_data_uri = generate_qr_base64(session_obj.session_code)

    return render_template(
        "teacher/session.html",
        att_session=session_obj,
        records=records,
        enrolled_students=enrolled_students,
        absent_students=absent_students,
        pending_logs=pending_logs,
        active_qr_token=active_qr_token,
        qr_data_uri=qr_data_uri,
    )


@teacher_bp.route("/sessions/<int:session_id>/qr-token")
@role_required("teacher")
def session_qr_token(session_id: int):
    """Issue or return the active rotating dynamic QR token for this session."""
    session_obj = _get_teacher_session_or_403(session_id)
    force_new = request.args.get("force") == "1"
    if not session_obj.is_open:
        return jsonify(
            {
                "active": False,
                "is_open": False,
                "effective_status": session_obj.effective_status,
                "message": "Session is not currently open for QR rotation.",
            }
        )
    tok = issue_dynamic_qr_token(session_obj, force_new=force_new)
    remaining_token_secs = max(0, int((tok.expires_at - utc_now()).total_seconds()))
    return jsonify(
        {
            "active": True,
            "is_open": True,
            "token": tok.token,
            "qr_data_uri": generate_qr_base64(tok.token),
            "expires_in_seconds": remaining_token_secs,
            "rotation_seconds": int(session_obj.qr_rotation_seconds or 25),
            "session_code": session_obj.session_code,
        }
    )


@teacher_bp.route("/sessions/<int:session_id>/correct", methods=["POST"])
@role_required("teacher")
def correct_session_attendance(session_id: int):
    """Allow teacher to manually mark or correct an enrolled student's attendance with mandatory reason."""
    session_obj = _get_teacher_session_or_403(session_id)
    student_id = request.form.get("student_id", type=int)
    new_status = (request.form.get("status") or "").strip().lower()
    reason = (request.form.get("reason") or "").strip()

    if new_status not in ("present", "late", "absent"):
        flash("Invalid attendance status selected.", "danger")
        return redirect(url_for("teacher.session_detail", session_id=session_obj.id))

    if len(reason) < 5:
        flash("A mandatory correction reason (at least 5 characters) is required.", "danger")
        return redirect(url_for("teacher.session_detail", session_id=session_obj.id))

    enrolled = Enrollment.query.filter_by(
        student_id=student_id, course_id=session_obj.course_id
    ).first()
    if not enrolled or not student_id:
        flash("Selected student is not enrolled in this subject.", "danger")
        return redirect(url_for("teacher.session_detail", session_id=session_obj.id))

    student = db.session.get(User, student_id)
    existing = AttendanceRecord.query.filter_by(
        session_id=session_obj.id, student_id=student_id
    ).first()
    now = utc_now()
    prev_status = existing.status if existing else "absent"

    if new_status == "absent":
        if existing:
            db.session.delete(existing)
    else:
        if existing:
            existing.status = new_status
            existing.updated_by_id = current_user.id
            existing.updated_reason = reason[:300]
            existing.updated_at = now
            existing.verification_result = (
                f"Teacher corrected ({prev_status} -> {new_status}) by {current_user.full_name}: {reason}"
            )[:255]
        else:
            rec = AttendanceRecord(
                session_id=session_obj.id,
                student_id=student_id,
                marked_at=now,
                status=new_status,
                verification_result=(
                    f"Teacher manually marked {new_status} by {current_user.full_name}: {reason}"
                )[:255],
                updated_by_id=current_user.id,
                updated_reason=reason[:300],
                updated_at=now,
            )
            db.session.add(rec)

    audit = AttendanceAuditLog(
        student_id=student_id,
        course_id=session_obj.course_id,
        session_id=session_obj.id,
        submitted_code=session_obj.session_code,
        event_type="teacher_correction",
        rejection_category="teacher_correction",
        reason=f"Teacher {current_user.full_name} changed {prev_status} -> {new_status}: {reason}"[:300],
        review_status="approved",
        reviewed_by_id=current_user.id,
        review_reason=reason[:300],
        reviewed_at=now,
        created_at=now,
    )
    db.session.add(audit)
    db.session.commit()
    flash(
        f"Updated attendance for {student.full_name if student else student_id} to {new_status.title()} (audit logged).",
        "success",
    )
    return redirect(url_for("teacher.session_detail", session_id=session_obj.id))


@teacher_bp.route("/sessions/<int:session_id>/qr.png")
@role_required("teacher")
def session_qr_image(session_id: int):
    session_obj = _get_teacher_session_or_403(session_id)
    png_bytes = generate_qr_png_bytes(session_obj.session_code)
    return Response(png_bytes, mimetype="image/png")


def _safe_redirect_target(default_url: str) -> str:
    next_url = (request.form.get("next") or "").strip()
    if next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return default_url


@teacher_bp.route("/sessions/<int:session_id>/allow", methods=["POST"])
@role_required("teacher")
def allow_session(session_id: int):
    """Grant teacher permission so enrolled students can mark attendance."""
    session_obj = _get_teacher_session_or_403(session_id)
    if session_obj.status == "closed":
        flash("Cannot allow attendance: this session is already closed.", "warning")
    elif session_obj.is_expired:
        flash("Cannot allow attendance: this session has already expired.", "warning")
    else:
        session_obj.is_allowed = True
        db.session.commit()
        flash(
            f"Attendance allowed for {session_obj.course.course_code} ({session_obj.session_code}). "
            "Students can mark attendance now.",
            "success",
        )
    return redirect(
        _safe_redirect_target(url_for("teacher.session_detail", session_id=session_obj.id))
    )


@teacher_bp.route("/sessions/<int:session_id>/stop", methods=["POST"])
@role_required("teacher")
def stop_session(session_id: int):
    """Pause/stop student attendance submissions until the teacher allows it again."""
    session_obj = _get_teacher_session_or_403(session_id)
    if session_obj.status == "closed":
        flash("This session is already closed.", "info")
    else:
        session_obj.is_allowed = False
        db.session.commit()
        flash(
            f"Attendance paused for {session_obj.course.course_code}. "
            "Students cannot submit until you click Allow Attendance.",
            "warning",
        )
    return redirect(
        _safe_redirect_target(url_for("teacher.session_detail", session_id=session_obj.id))
    )


@teacher_bp.route("/sessions/<int:session_id>/close", methods=["POST"])
@role_required("teacher")
def close_session(session_id: int):
    session_obj = _get_teacher_session_or_403(session_id)
    if session_obj.status != "closed":
        session_obj.status = "closed"
        session_obj.is_allowed = False
        db.session.commit()
        flash("Attendance session has been closed.", "info")
    return redirect(
        _safe_redirect_target(url_for("teacher.session_detail", session_id=session_obj.id))
    )


@teacher_bp.route("/sessions/<int:session_id>/live")
@role_required("teacher")
def session_live_status(session_id: int):
    """JSON polling endpoint to refresh attendance and absent lists on Teacher Session Detail screen."""
    session_obj = _get_teacher_session_or_403(session_id)
    records = (
        AttendanceRecord.query.filter_by(session_id=session_obj.id)
        .order_by(AttendanceRecord.marked_at.desc())
        .all()
    )
    present_ids = {r.student_id for r in records}
    enrolled_students = (
        User.query.join(Enrollment, Enrollment.student_id == User.id)
        .filter(Enrollment.course_id == session_obj.course_id)
        .order_by(User.student_roll_no.asc(), User.full_name.asc())
        .all()
    )
    absent_students = [s for s in enrolled_students if s.id not in present_ids]
    pending_logs = (
        AttendanceAuditLog.query.filter_by(
            session_id=session_obj.id,
            event_type="rejected",
            review_status="pending",
        )
        .order_by(AttendanceAuditLog.created_at.desc())
        .limit(30)
        .all()
    )
    return jsonify(
        {
            "effective_status": session_obj.effective_status,
            "is_open": session_obj.is_open,
            "is_allowed": bool(session_obj.is_allowed),
            "remaining_seconds": session_obj.remaining_seconds,
            "present_count": len(records),
            "enrolled_count": len(enrolled_students),
            "absent_count": len(absent_students),
            "pending_count": len(pending_logs),
            "suspicious_count": sum(1 for log in pending_logs if log.is_suspicious),
            "records": [
                {
                    "student_name": r.student.full_name,
                    "roll_no": r.student.student_roll_no or "—",
                    "status": r.status,
                    "marked_at": format_pkt(r.marked_at, "%H:%M:%S PKT"),
                    "face_confidence": (
                        f"{round(r.face_confidence * 100, 1)}%"
                        if r.face_confidence is not None
                        else "N/A"
                    ),
                    "distance_meters": (
                        f"{r.distance_meters:.1f}m" if r.distance_meters is not None else "N/A"
                    ),
                    "verification_result": r.verification_result,
                }
                for r in records
            ],
            "absent_students": [
                {
                    "student_name": s.full_name,
                    "roll_no": s.student_roll_no or "",
                }
                for s in absent_students
            ],
            "pending_attempts": [
                {
                    "student_name": lg.student.full_name,
                    "roll_no": lg.student.student_roll_no or "",
                    "category": lg.category_label,
                    "is_suspicious": bool(lg.is_suspicious),
                    "time": format_pkt(lg.created_at, "%H:%M:%S PKT"),
                }
                for lg in pending_logs
            ],
        }
    )


def _filtered_teacher_records():
    course_id = request.args.get("course_id", type=int)
    session_id = request.args.get("session_id", type=int)
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()

    query = (
        AttendanceRecord.query.join(AttendanceSession)
        .filter(AttendanceSession.teacher_id == current_user.id)
    )
    if course_id:
        query = query.filter(AttendanceSession.course_id == course_id)
    if session_id:
        query = query.filter(AttendanceSession.id == session_id)
    if date_from:
        bounds = pkt_date_to_utc_range(date_from)
        if bounds:
            query = query.filter(AttendanceRecord.marked_at >= bounds[0])
    if date_to:
        bounds = pkt_date_to_utc_range(date_to)
        if bounds:
            query = query.filter(AttendanceRecord.marked_at < bounds[1])

    records = query.order_by(AttendanceRecord.marked_at.desc()).all()
    filters = {
        "course_id": course_id,
        "session_id": session_id,
        "date_from": date_from,
        "date_to": date_to,
    }
    return records, filters


@teacher_bp.route("/reports")
@role_required("teacher")
def reports():
    records, filters = _filtered_teacher_records()
    courses = (
        Course.query.filter_by(teacher_id=current_user.id)
        .order_by(Course.course_code.asc())
        .all()
    )
    teacher_sessions = (
        AttendanceSession.query.filter_by(teacher_id=current_user.id)
        .order_by(AttendanceSession.starts_at.desc())
        .all()
    )
    subject_summary = build_subject_wise_summary(
        course_id=filters["course_id"],
        teacher_id=current_user.id,
    )
    low_alerts = build_low_attendance_alerts(subject_summary, threshold=75.0)
    return render_template(
        "teacher/reports.html",
        records=records,
        subject_summary=subject_summary,
        low_alerts=low_alerts,
        courses=courses,
        sessions=teacher_sessions,
        filters=filters,
    )


@teacher_bp.route("/reports/export/excel")
@role_required("teacher")
def export_reports_excel():
    _, filters = _filtered_teacher_records()
    summary_rows = build_subject_wise_summary(
        course_id=filters["course_id"],
        teacher_id=current_user.id,
    )
    headers = [
        "Subject Code",
        "Subject Name",
        "Academic Group",
        "Student Roll No",
        "Student Name",
        "Total Classes",
        "Present",
        "Absent",
        "Attendance %",
    ]
    data_rows = [
        [
            r["course"].course_code,
            r["course"].course_name,
            r["course"].academic_label,
            r["student"].student_roll_no or "",
            r["student"].full_name,
            r["total_classes"],
            r["present_classes"],
            r["absent_classes"],
            r["attendance_percentage"],
        ]
        for r in summary_rows
    ]
    xlsx_bytes = build_excel_bytes("Faculty Attendance Report", headers, data_rows)
    filename = f"teacher_attendance_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.xlsx"
    return Response(
        xlsx_bytes,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@teacher_bp.route("/reports/export/pdf")
@role_required("teacher")
def export_reports_pdf():
    _, filters = _filtered_teacher_records()
    summary_rows = build_subject_wise_summary(
        course_id=filters["course_id"],
        teacher_id=current_user.id,
    )
    headers = ["Subject", "Roll No", "Student", "Total", "Present", "Absent", "Attendance %"]
    data_rows = [
        [
            f"{r['course'].course_code} - {r['course'].course_name[:22]}",
            r["student"].student_roll_no or "",
            r["student"].full_name[:24],
            r["total_classes"],
            r["present_classes"],
            r["absent_classes"],
            f"{r['attendance_percentage']:.1f}%",
        ]
        for r in summary_rows
    ]
    pdf_bytes = build_pdf_bytes(
        title=f"SmartAttend AI - Faculty Report ({current_user.full_name})",
        subtitle=f"Subject-Wise Attendance Summary (PKT) | Rows: {len(data_rows)}",
        headers=headers,
        rows=data_rows,
    )
    filename = f"teacher_attendance_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.pdf"
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@teacher_bp.route("/reports/subject-summary/export")
@role_required("teacher")
def export_subject_summary_csv():
    course_id = request.args.get("course_id", type=int)
    rows = build_subject_wise_summary(course_id=course_id, teacher_id=current_user.id)

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Subject Code",
            "Subject Name",
            "Student Roll No",
            "Student Name",
            "Total Classes",
            "Present Classes",
            "Absent Classes",
            "Attendance Percentage (%)",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                row["course"].course_code,
                row["course"].course_name,
                row["student"].student_roll_no or "",
                row["student"].full_name,
                row["total_classes"],
                row["present_classes"],
                row["absent_classes"],
                f"{row['attendance_percentage']:.1f}",
            ]
        )

    filename = f"teacher_subject_summary_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@teacher_bp.route("/reports/export")
@role_required("teacher")
def export_reports_csv():
    records, _ = _filtered_teacher_records()

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Date (PKT)",
            "Time (PKT)",
            "Course Code",
            "Course Name",
            "Session Title",
            "Session Code",
            "Student Roll No",
            "Student Name",
            "Status",
            "Face Confidence (%)",
            "Distance (m)",
            "Verification Details",
        ]
    )
    for rec in records:
        writer.writerow(
            [
                format_pkt(rec.marked_at, "%Y-%m-%d"),
                format_pkt(rec.marked_at, "%H:%M:%S PKT"),
                rec.session.course.course_code,
                rec.session.course.course_name,
                rec.session.title,
                rec.session.session_code,
                rec.student.student_roll_no or "",
                rec.student.full_name,
                rec.status.title(),
                f"{round(rec.face_confidence * 100, 1)}" if rec.face_confidence is not None else "N/A",
                f"{rec.distance_meters:.1f}" if rec.distance_meters is not None else "N/A",
                rec.verification_result,
            ]
        )

    filename = f"teacher_attendance_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------
# Teacher Manual Review & Approval
# ---------------------------
@teacher_bp.route("/manual-review")
@role_required("teacher")
def manual_review():
    course_id = request.args.get("course_id", type=int)
    review_status = (request.args.get("review_status") or "").strip()

    assigned_courses = (
        Course.query.filter_by(teacher_id=current_user.id)
        .order_by(Course.course_code.asc())
        .all()
    )
    assigned_course_ids = [c.id for c in assigned_courses]

    failed_logs = []
    approval_logs = []
    if assigned_course_ids:
        q = (
            AttendanceAuditLog.query.join(
                AttendanceSession, AttendanceAuditLog.session_id == AttendanceSession.id
            )
            .filter(
                AttendanceSession.teacher_id == current_user.id,
                AttendanceAuditLog.event_type == "rejected",
                AttendanceAuditLog.review_status.in_(("pending", "approved")),
            )
        )
        if course_id and course_id in assigned_course_ids:
            q = q.filter(AttendanceAuditLog.course_id == course_id)
        if review_status in ("pending", "approved"):
            q = q.filter(AttendanceAuditLog.review_status == review_status)
        failed_logs = q.order_by(AttendanceAuditLog.created_at.desc()).limit(150).all()

        approval_logs = (
            AttendanceAuditLog.query.filter(
                AttendanceAuditLog.event_type == "manual_approval",
                AttendanceAuditLog.reviewed_by_id == current_user.id,
            )
            .order_by(AttendanceAuditLog.created_at.desc())
            .limit(50)
            .all()
        )

    return render_template(
        "teacher/manual_review.html",
        courses=assigned_courses,
        failed_logs=failed_logs,
        approval_logs=approval_logs,
        selected_course_id=course_id,
        selected_review_status=review_status,
    )


@teacher_bp.route("/manual-review/<int:log_id>/approve", methods=["POST"])
@role_required("teacher")
def approve_manual_attendance(log_id: int):
    log_entry = db.get_or_404(AttendanceAuditLog, log_id)

    if log_entry.event_type != "rejected" or not log_entry.session_id or not log_entry.session:
        abort(400, description="This audit record is not eligible for manual attendance approval.")

    # Strict cross-course / cross-teacher protection
    if (
        log_entry.session.teacher_id != current_user.id
        or log_entry.session.course.teacher_id != current_user.id
    ):
        abort(403)

    approval_reason = (request.form.get("approval_reason") or "").strip()
    if len(approval_reason) < 5:
        flash(
            "A mandatory manual approval reason (at least 5 characters) is required.",
            "danger",
        )
        return redirect(url_for("teacher.manual_review"))

    # Verify student is enrolled in the course
    enrolled = Enrollment.query.filter_by(
        student_id=log_entry.student_id, course_id=log_entry.session.course_id
    ).first()
    if not enrolled:
        flash("Cannot approve attendance: student is not enrolled in this course.", "danger")
        return redirect(url_for("teacher.manual_review"))

    now = utc_now()
    existing = AttendanceRecord.query.filter_by(
        session_id=log_entry.session_id, student_id=log_entry.student_id
    ).first()

    if existing:
        log_entry.review_status = "approved"
        log_entry.reviewed_by_id = current_user.id
        log_entry.review_reason = approval_reason[:300]
        log_entry.reviewed_at = now
        db.session.commit()
        flash("Attendance was already recorded for this student in this session.", "info")
        return redirect(url_for("teacher.manual_review"))

    verification_text = (
        f"Manual approval by {current_user.full_name} "
        f"(Original failure: {log_entry.category_label}) — {approval_reason}"
    )[:255]

    record = AttendanceRecord(
        session_id=log_entry.session_id,
        student_id=log_entry.student_id,
        marked_at=now,
        status="present",
        verification_result=verification_text,
        face_confidence=log_entry.face_confidence,
        distance_meters=log_entry.distance_meters,
    )
    db.session.add(record)

    # Mark original rejected attempt as approved
    log_entry.review_status = "approved"
    log_entry.reviewed_by_id = current_user.id
    log_entry.review_reason = approval_reason[:300]
    log_entry.reviewed_at = now

    # Create dedicated manual approval audit entry
    approval_audit = AttendanceAuditLog(
        student_id=log_entry.student_id,
        course_id=log_entry.course_id,
        session_id=log_entry.session_id,
        submitted_code=log_entry.submitted_code,
        event_type="manual_approval",
        rejection_category="manual_approval",
        reason=f"Approved by {current_user.full_name}: {approval_reason}"[:300],
        distance_meters=log_entry.distance_meters,
        face_confidence=log_entry.face_confidence,
        review_status="approved",
        reviewed_by_id=current_user.id,
        review_reason=approval_reason[:300],
        reviewed_at=now,
        created_at=now,
    )
    db.session.add(approval_audit)
    db.session.commit()

    flash(
        f"Manually approved attendance for {log_entry.student.full_name} in "
        f"{log_entry.session.course.course_code}.",
        "success",
    )
    return redirect(url_for("teacher.manual_review"))
