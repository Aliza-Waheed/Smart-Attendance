import csv
from io import StringIO

from flask import (
    Response,
    current_app,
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
    AttendanceRecord,
    AttendanceSession,
    CampusSettings,
    ClassSchedule,
    Course,
    Department,
    Enrollment,
    FaceProfile,
    Section,
    Semester,
    utc_now,
)
from app.services.face_service import enroll_face_images
from app.services.report_service import build_student_session_history
from app.student import student_bp
from app.time_utils import format_pkt, pkt_date_to_utc_range, pkt_now


def _build_course_attendance_summary(student_id: int):
    enrollments = (
        Enrollment.query.filter_by(student_id=student_id)
        .join(Course)
        .order_by(Course.course_code.asc())
        .all()
    )
    summary = []
    total_sessions_all = 0
    total_present_all = 0

    now = utc_now()
    for enr in enrollments:
        course = enr.course
        total_sessions = AttendanceSession.query.filter_by(course_id=course.id).count()
        present_count = (
            AttendanceRecord.query.join(AttendanceSession)
            .filter(
                AttendanceSession.course_id == course.id,
                AttendanceRecord.student_id == student_id,
                AttendanceRecord.status == "present",
            )
            .count()
        )
        absent_count = max(0, total_sessions - present_count)
        pct = round((present_count / total_sessions) * 100, 1) if total_sessions > 0 else 0.0
        open_sess = (
            AttendanceSession.query.filter(
                AttendanceSession.course_id == course.id,
                AttendanceSession.status == "active",
                AttendanceSession.is_allowed.is_(True),
                AttendanceSession.expires_at >= now,
            )
            .order_by(AttendanceSession.starts_at.desc())
            .first()
        )
        already_marked_open = False
        if open_sess is not None:
            already_marked_open = (
                AttendanceRecord.query.filter_by(
                    session_id=open_sess.id, student_id=student_id
                ).first()
                is not None
            )
        total_sessions_all += total_sessions
        total_present_all += present_count
        summary.append(
            {
                "course": course,
                "total_sessions": total_sessions,
                "present_count": present_count,
                "absent_count": absent_count,
                "percentage": pct,
                "open_session": open_sess,
                "already_marked_open": already_marked_open,
            }
        )

    overall_pct = (
        round((total_present_all / total_sessions_all) * 100, 1)
        if total_sessions_all > 0
        else 0.0
    )
    return summary, overall_pct, total_present_all, total_sessions_all


def _upcoming_schedules_for_courses(course_ids: list[int]):
    if not course_ids:
        return []
    schedules = (
        ClassSchedule.query.filter(ClassSchedule.course_id.in_(course_ids))
        .order_by(ClassSchedule.day_of_week.asc(), ClassSchedule.start_time.asc())
        .all()
    )
    today_dow = pkt_now().weekday()
    # Sort so today's and upcoming days appear first
    schedules.sort(key=lambda s: ((s.day_of_week - today_dow) % 7, s.start_time))
    return schedules


@student_bp.route("/complete-profile", methods=["GET", "POST"])
@role_required("student")
def complete_profile():
    departments = Department.query.order_by(Department.code.asc()).all()
    semesters = Semester.query.order_by(Semester.number.asc()).all()
    sections = Section.query.order_by(Section.name.asc()).all()

    if request.method == "POST":
        department_id = request.form.get("department_id", type=int)
        semester_id = request.form.get("semester_id", type=int)
        section_id = request.form.get("section_id", type=int)
        academic_session = (request.form.get("academic_session") or "").strip()

        dept = db.session.get(Department, department_id) if department_id else None
        sem = db.session.get(Semester, semester_id) if semester_id else None
        sec = db.session.get(Section, section_id) if section_id else None

        if not dept or not sem or not sec or not academic_session:
            flash("Please select your Department, Semester, Section, and Academic Session.", "danger")
            return render_template(
                "student/complete_profile.html",
                departments=departments,
                semesters=semesters,
                sections=sections,
            )

        current_user.department = dept.name
        current_user.department_id = dept.id
        current_user.semester_id = sem.id
        current_user.section_id = sec.id
        current_user.academic_session = academic_session
        current_user.profile_completed = True
        db.session.commit()
        flash("Academic profile completed! You can now enroll in your eligible subjects.", "success")
        return redirect(url_for("student.subjects"))

    return render_template(
        "student/complete_profile.html",
        departments=departments,
        semesters=semesters,
        sections=sections,
    )


@student_bp.route("/subjects")
@role_required("student")
def subjects():
    if not current_user.is_academic_profile_complete:
        flash("Please complete your academic profile first.", "info")
        return redirect(url_for("student.complete_profile"))

    eligible_courses = (
        Course.query.filter_by(
            department_id=current_user.department_id,
            semester_id=current_user.semester_id,
            section_id=current_user.section_id,
        )
        .order_by(Course.course_code.asc())
        .all()
    )
    enrolled_rows = Enrollment.query.filter_by(student_id=current_user.id).all()
    enrolled_ids = {e.course_id for e in enrolled_rows}
    eligible_ids = {c.id for c in eligible_courses}

    admin_assigned_courses = [
        e.course for e in enrolled_rows if e.course_id not in eligible_ids
    ]

    return render_template(
        "student/subjects.html",
        eligible_courses=eligible_courses,
        enrolled_ids=enrolled_ids,
        admin_assigned_courses=admin_assigned_courses,
    )


@student_bp.route("/subjects/<int:course_id>/enroll", methods=["POST"])
@role_required("student")
def enroll_subject(course_id: int):
    if not current_user.is_academic_profile_complete:
        flash("Please complete your academic profile first.", "warning")
        return redirect(url_for("student.complete_profile"))

    course = db.session.get(Course, course_id)
    if not course:
        flash("Subject not found.", "danger")
        return redirect(url_for("student.subjects"))

    # Strict backend enforcement: only subjects matching the student's Dept + Sem + Sec
    if (
        course.department_id != current_user.department_id
        or course.semester_id != current_user.semester_id
        or course.section_id != current_user.section_id
    ):
        return (
            "Forbidden: You can only enroll in subjects assigned to your Department, Semester, and Section.",
            403,
        )

    existing = Enrollment.query.filter_by(
        student_id=current_user.id, course_id=course.id
    ).first()
    if existing:
        flash(f"You are already enrolled in {course.course_code} — {course.course_name}.", "info")
    else:
        db.session.add(Enrollment(student_id=current_user.id, course_id=course.id))
        db.session.commit()
        flash(f"Enrolled in {course.course_code} — {course.course_name}.", "success")

    return redirect(url_for("student.subjects"))


@student_bp.route("/subjects/<int:course_id>/unenroll", methods=["POST"])
@role_required("student")
def unenroll_subject(course_id: int):
    course = db.session.get(Course, course_id)
    if not course:
        flash("Subject not found.", "danger")
        return redirect(url_for("student.subjects"))

    # Only allow self-unenroll from subjects belonging to the student's own academic group
    if (
        course.department_id != current_user.department_id
        or course.semester_id != current_user.semester_id
        or course.section_id != current_user.section_id
    ):
        return (
            "Forbidden: Admin-assigned subjects cannot be dropped by students.",
            403,
        )

    enrollment = Enrollment.query.filter_by(
        student_id=current_user.id, course_id=course.id
    ).first()
    if not enrollment:
        flash("You are not enrolled in this subject.", "info")
        return redirect(url_for("student.subjects"))

    has_records = (
        AttendanceRecord.query.join(AttendanceSession)
        .filter(
            AttendanceSession.course_id == course.id,
            AttendanceRecord.student_id == current_user.id,
        )
        .first()
        is not None
    )
    if has_records:
        flash(
            "Cannot unenroll because attendance records already exist for this subject. Contact Admin.",
            "warning",
        )
        return redirect(url_for("student.subjects"))

    db.session.delete(enrollment)
    db.session.commit()
    flash(f"Unenrolled from {course.course_code} — {course.course_name}.", "info")
    return redirect(url_for("student.subjects"))


@student_bp.route("/dashboard")
@role_required("student")
def dashboard():
    if not current_user.is_academic_profile_complete:
        flash("Please complete your academic profile before accessing the dashboard.", "info")
        return redirect(url_for("student.complete_profile"))

    course_summary, overall_pct, total_present, total_sessions = _build_course_attendance_summary(
        current_user.id
    )
    enrolled_course_ids = [item["course"].id for item in course_summary]
    upcoming_schedules = _upcoming_schedules_for_courses(enrolled_course_ids)
    today_dow = pkt_now().weekday()

    now = utc_now()
    active_sessions = []
    if enrolled_course_ids:
        open_sessions = (
            AttendanceSession.query.filter(
                AttendanceSession.course_id.in_(enrolled_course_ids),
                AttendanceSession.status == "active",
                AttendanceSession.is_allowed.is_(True),
                AttendanceSession.expires_at >= now,
            )
            .order_by(AttendanceSession.expires_at.asc())
            .all()
        )
        marked_session_ids = {
            r.session_id
            for r in AttendanceRecord.query.filter_by(student_id=current_user.id).all()
        }
        for s in open_sessions:
            active_sessions.append(
                {
                    "session": s,
                    "already_marked": s.id in marked_session_ids,
                }
            )

    recent_records = (
        AttendanceRecord.query.filter_by(student_id=current_user.id)
        .order_by(AttendanceRecord.marked_at.desc())
        .limit(8)
        .all()
    )
    session_history = build_student_session_history(current_user.id, limit=10)

    return render_template(
        "student/dashboard.html",
        course_summary=course_summary,
        overall_pct=overall_pct,
        total_present=total_present,
        total_sessions=total_sessions,
        active_sessions=active_sessions,
        recent_records=recent_records,
        session_history=session_history,
        upcoming_schedules=upcoming_schedules,
        today_dow=today_dow,
        day_names=DAY_NAMES,
    )


@student_bp.route("/profile")
@role_required("student")
def profile():
    course_summary, overall_pct, total_present, total_sessions = _build_course_attendance_summary(
        current_user.id
    )
    return render_template(
        "student/profile.html",
        student=current_user,
        course_summary=course_summary,
        overall_pct=overall_pct,
        total_present=total_present,
        total_sessions=total_sessions,
        face_profile=current_user.face_profile,
    )


@student_bp.route("/enroll-face", methods=["GET", "POST"])
@role_required("student")
def enroll_face():
    if request.method == "POST":
        is_json = request.is_json
        payload = (request.get_json(silent=True) or {}) if is_json else request.form

        consent = bool(payload.get("consent"))
        if not consent:
            msg = "Explicit privacy consent is required before capturing and storing your face profile."
            if is_json:
                return jsonify({"success": False, "message": msg}), 400
            flash(msg, "danger")
            return redirect(url_for("student.enroll_face"))

        images = []
        if is_json:
            raw_images = payload.get("images") or []
            if isinstance(raw_images, list):
                images = [img for img in raw_images if isinstance(img, str) and img.strip()]
            elif payload.get("image"):
                images = [payload["image"]]
        else:
            single_img = (request.form.get("face_image") or "").strip()
            if single_img:
                images = [single_img]

        result = enroll_face_images(
            images=images,
            student_id=current_user.id,
            storage_dir=current_app.config["FACE_DATA_DIR"],
            models_dir=current_app.config.get("FACE_MODELS_DIR"),
        )

        if not result.success or not result.saved_path or not result.encoding_json:
            if is_json:
                return jsonify({"success": False, "message": result.message}), 400
            flash(result.message, "danger")
            return redirect(url_for("student.enroll_face"))

        profile = current_user.face_profile
        if profile is None:
            profile = FaceProfile(
                student_id=current_user.id,
                face_data_path=result.saved_path,
                face_encoding=result.encoding_json,
                samples_count=result.samples_used,
                consent_given=True,
                enrolled_at=utc_now(),
                updated_at=utc_now(),
            )
            db.session.add(profile)
        else:
            profile.face_data_path = result.saved_path
            profile.face_encoding = result.encoding_json
            profile.samples_count = result.samples_used
            profile.consent_given = True
            profile.updated_at = utc_now()

        db.session.commit()

        if is_json:
            return jsonify(
                {
                    "success": True,
                    "message": result.message,
                    "samples_used": result.samples_used,
                    "engine": result.engine,
                }
            )

        flash(result.message, "success")
        return redirect(url_for("student.dashboard"))

    return render_template("student/enroll_face.html", profile=current_user.face_profile)


@student_bp.route("/mark-attendance")
@role_required("student")
def mark_attendance():
    campus = CampusSettings.get_current(current_app.config)
    prefill_code = (request.args.get("code") or "").strip().upper()
    preselect_course_id = request.args.get("course_id", type=int)
    course_summary, _, _, _ = _build_course_attendance_summary(current_user.id)
    return render_template(
        "student/mark_attendance.html",
        campus=campus,
        prefill_code=prefill_code,
        preselect_course_id=preselect_course_id,
        enrolled_subjects=course_summary,
        has_face_enrolled=current_user.has_face_enrolled,
    )


def _filtered_student_records():
    course_id = request.args.get("course_id", type=int)
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()

    query = (
        AttendanceRecord.query.join(AttendanceSession)
        .filter(AttendanceRecord.student_id == current_user.id)
    )
    if course_id:
        query = query.filter(AttendanceSession.course_id == course_id)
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
        "date_from": date_from,
        "date_to": date_to,
    }
    return records, filters


@student_bp.route("/my-attendance")
@role_required("student")
def my_attendance():
    records, filters = _filtered_student_records()
    course_summary, overall_pct, total_present, total_sessions = _build_course_attendance_summary(
        current_user.id
    )
    session_history = build_student_session_history(
        current_user.id,
        course_id=filters["course_id"],
        date_from=filters["date_from"],
        date_to=filters["date_to"],
    )
    return render_template(
        "student/my_attendance.html",
        records=records,
        session_history=session_history,
        course_summary=course_summary,
        overall_pct=overall_pct,
        total_present=total_present,
        total_sessions=total_sessions,
        filters=filters,
    )


@student_bp.route("/my-attendance/subject-summary/export")
@role_required("student")
def export_my_subject_summary_csv():
    course_summary, _, _, _ = _build_course_attendance_summary(current_user.id)
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Subject Code",
            "Subject Name",
            "Total Classes",
            "Present Classes",
            "Absent Classes",
            "Attendance Percentage (%)",
        ]
    )
    for item in course_summary:
        writer.writerow(
            [
                item["course"].course_code,
                item["course"].course_name,
                item["total_sessions"],
                item["present_count"],
                item["absent_count"],
                f"{item['percentage']:.1f}",
            ]
        )

    filename = f"my_subject_summary_{current_user.student_roll_no or current_user.id}_{pkt_now().strftime('%Y%m%d')}_PKT.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@student_bp.route("/my-attendance/export")
@role_required("student")
def export_my_attendance_csv():
    records, _ = _filtered_student_records()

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
                rec.status.title(),
                f"{round(rec.face_confidence * 100, 1)}" if rec.face_confidence is not None else "N/A",
                f"{rec.distance_meters:.1f}" if rec.distance_meters is not None else "N/A",
                rec.verification_result,
            ]
        )

    filename = f"my_attendance_{current_user.student_roll_no or current_user.id}_PKT.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
