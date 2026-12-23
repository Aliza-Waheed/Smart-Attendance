import csv
import re
import zipfile
from io import BytesIO, StringIO
from pathlib import Path

from flask import (
    Response,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from openpyxl import load_workbook
from sqlalchemy import or_

from app.admin import admin_bp
from app.decorators import role_required
from app.extensions import db
from app.models import (
    DAY_NAMES,
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    CampusSettings,
    Classroom,
    ClassSchedule,
    Course,
    Department,
    Enrollment,
    FaceProfile,
    Section,
    Semester,
    StudentRegistry,
    User,
    utc_now,
)
from app.services.export_service import build_excel_bytes, build_pdf_bytes
from app.services.report_service import (
    build_course_live_overview,
    build_grouped_analytics,
    build_low_attendance_alerts,
    build_subject_wise_summary,
)
from app.time_utils import format_pkt, pkt_date_to_utc_range, pkt_now


@admin_bp.route("/dashboard")
@role_required("admin")
def dashboard():
    total_students = User.query.filter_by(role="student").count()
    active_students = User.query.filter_by(role="student", status="active").count()
    total_teachers = User.query.filter_by(role="teacher").count()
    total_courses = Course.query.count()
    total_sessions = AttendanceSession.query.count()
    total_present = AttendanceRecord.query.filter_by(status="present").count()
    enrolled_faces = FaceProfile.query.count()

    now = utc_now()
    active_sessions_count = AttendanceSession.query.filter(
        AttendanceSession.status == "active",
        AttendanceSession.is_allowed.is_(True),
        AttendanceSession.expires_at >= now,
    ).count()

    recent_sessions = (
        AttendanceSession.query.order_by(AttendanceSession.starts_at.desc()).limit(6).all()
    )
    recent_records = (
        AttendanceRecord.query.order_by(AttendanceRecord.marked_at.desc()).limit(8).all()
    )
    courses = Course.query.order_by(Course.course_code.asc()).all()
    course_overview = build_course_live_overview(courses)

    return render_template(
        "admin/dashboard.html",
        stats={
            "total_students": total_students,
            "active_students": active_students,
            "total_teachers": total_teachers,
            "total_courses": total_courses,
            "total_sessions": total_sessions,
            "active_sessions": active_sessions_count,
            "total_present": total_present,
            "enrolled_faces": enrolled_faces,
        },
        recent_sessions=recent_sessions,
        recent_records=recent_records,
        courses=courses,
        course_overview=course_overview,
    )


# ---------------------------
# Manage Students
# ---------------------------
@admin_bp.route("/students")
@role_required("admin")
def students():
    q = (request.args.get("q") or "").strip()
    status_filter = (request.args.get("status") or "").strip()

    query = User.query.filter_by(role="student")
    if q:
        like_q = f"%{q}%"
        query = query.filter(
            or_(
                User.full_name.ilike(like_q),
                User.email.ilike(like_q),
                User.student_roll_no.ilike(like_q),
            )
        )
    if status_filter in ("active", "inactive"):
        query = query.filter_by(status=status_filter)

    student_list = query.order_by(User.created_at.desc()).all()
    return render_template(
        "admin/students.html",
        students=student_list,
        q=q,
        status_filter=status_filter,
    )


@admin_bp.route("/students/add", methods=["POST"])
@role_required("admin")
def add_student():
    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    roll_no = (request.form.get("student_roll_no") or "").strip().upper()
    department = (request.form.get("department") or "").strip() or "Computer Science"
    password = (request.form.get("password") or "").strip()

    if not full_name or not email or not roll_no or not password:
        flash("All fields (name, email, roll number, and password) are required.", "danger")
        return redirect(url_for("admin.students"))

    if len(password) < 6:
        flash("Password must be at least 6 characters long.", "danger")
        return redirect(url_for("admin.students"))

    if User.query.filter(User.email.ilike(email)).first():
        flash(f"An account with email '{email}' already exists.", "danger")
        return redirect(url_for("admin.students"))

    if User.query.filter(User.student_roll_no.ilike(roll_no)).first():
        flash(f"A student with roll number '{roll_no}' already exists.", "danger")
        return redirect(url_for("admin.students"))

    student = User(
        full_name=full_name,
        email=email,
        student_roll_no=roll_no,
        department=department,
        role="student",
        status="active",
    )
    student.set_password(password)
    db.session.add(student)
    db.session.commit()
    flash(f"Student '{full_name}' ({roll_no}) added successfully.", "success")
    return redirect(url_for("admin.students"))


@admin_bp.route("/students/<int:student_id>/edit", methods=["POST"])
@role_required("admin")
def edit_student(student_id: int):
    student = User.query.filter_by(id=student_id, role="student").first_or_404()
    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    roll_no = (request.form.get("student_roll_no") or "").strip().upper()
    department = (request.form.get("department") or "").strip() or student.department or "Computer Science"
    new_password = (request.form.get("password") or "").strip()

    if not full_name or not email or not roll_no:
        flash("Name, email, and roll number are required.", "danger")
        return redirect(url_for("admin.students"))

    existing_email = User.query.filter(User.email.ilike(email), User.id != student.id).first()
    if existing_email:
        flash("Another user already uses that email address.", "danger")
        return redirect(url_for("admin.students"))

    existing_roll = User.query.filter(
        User.student_roll_no.ilike(roll_no), User.id != student.id
    ).first()
    if existing_roll:
        flash("Another student already uses that roll number.", "danger")
        return redirect(url_for("admin.students"))

    student.full_name = full_name
    student.email = email
    student.student_roll_no = roll_no
    student.department = department
    if new_password:
        if len(new_password) < 6:
            flash("New password must be at least 6 characters.", "danger")
            return redirect(url_for("admin.students"))
        student.set_password(new_password)

    db.session.commit()
    flash(f"Updated student '{student.full_name}'.", "success")
    return redirect(url_for("admin.students"))


@admin_bp.route("/students/<int:student_id>/toggle-status", methods=["POST"])
@role_required("admin")
def toggle_student_status(student_id: int):
    student = User.query.filter_by(id=student_id, role="student").first_or_404()
    student.status = "inactive" if student.status == "active" else "active"
    db.session.commit()
    flash(
        f"Student '{student.full_name}' is now {student.status}.",
        "info",
    )
    return redirect(url_for("admin.students"))


@admin_bp.route("/students/<int:student_id>/reset-face", methods=["POST"])
@role_required("admin")
def reset_student_face(student_id: int):
    student = User.query.filter_by(id=student_id, role="student").first_or_404()
    if student.face_profile:
        saved_path = student.face_profile.face_data_path
        db.session.delete(student.face_profile)
        db.session.commit()
        if saved_path:
            try:
                Path(saved_path).unlink(missing_ok=True)
            except OSError:
                pass
        flash(f"Cleared face enrollment for '{student.full_name}'. They can re-enroll now.", "info")
    else:
        flash(f"'{student.full_name}' does not have an enrolled face profile.", "warning")
    return redirect(url_for("admin.students"))


# ---------------------------
# Manage Teachers
# ---------------------------
@admin_bp.route("/teachers")
@role_required("admin")
def teachers():
    q = (request.args.get("q") or "").strip()
    status_filter = (request.args.get("status") or "").strip()

    query = User.query.filter_by(role="teacher")
    if q:
        like_q = f"%{q}%"
        query = query.filter(or_(User.full_name.ilike(like_q), User.email.ilike(like_q)))
    if status_filter in ("active", "inactive"):
        query = query.filter_by(status=status_filter)

    teacher_list = query.order_by(User.created_at.desc()).all()
    return render_template(
        "admin/teachers.html",
        teachers=teacher_list,
        q=q,
        status_filter=status_filter,
    )


@admin_bp.route("/teachers/add", methods=["POST"])
@role_required("admin")
def add_teacher():
    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    password = (request.form.get("password") or "").strip()

    if not full_name or not email or not password:
        flash("Full name, email, and password are required.", "danger")
        return redirect(url_for("admin.teachers"))

    if len(password) < 6:
        flash("Password must be at least 6 characters long.", "danger")
        return redirect(url_for("admin.teachers"))

    if User.query.filter(User.email.ilike(email)).first():
        flash(f"An account with email '{email}' already exists.", "danger")
        return redirect(url_for("admin.teachers"))

    teacher = User(
        full_name=full_name,
        email=email,
        role="teacher",
        status="active",
    )
    teacher.set_password(password)
    db.session.add(teacher)
    db.session.commit()
    flash(f"Teacher '{full_name}' added successfully.", "success")
    return redirect(url_for("admin.teachers"))


@admin_bp.route("/teachers/<int:teacher_id>/edit", methods=["POST"])
@role_required("admin")
def edit_teacher(teacher_id: int):
    teacher = User.query.filter_by(id=teacher_id, role="teacher").first_or_404()
    full_name = (request.form.get("full_name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    new_password = (request.form.get("password") or "").strip()

    if not full_name or not email:
        flash("Full name and email are required.", "danger")
        return redirect(url_for("admin.teachers"))

    existing = User.query.filter(User.email.ilike(email), User.id != teacher.id).first()
    if existing:
        flash("Another user already uses that email address.", "danger")
        return redirect(url_for("admin.teachers"))

    teacher.full_name = full_name
    teacher.email = email
    if new_password:
        if len(new_password) < 6:
            flash("New password must be at least 6 characters.", "danger")
            return redirect(url_for("admin.teachers"))
        teacher.set_password(new_password)

    db.session.commit()
    flash(f"Updated teacher '{teacher.full_name}'.", "success")
    return redirect(url_for("admin.teachers"))


@admin_bp.route("/teachers/<int:teacher_id>/toggle-status", methods=["POST"])
@role_required("admin")
def toggle_teacher_status(teacher_id: int):
    teacher = User.query.filter_by(id=teacher_id, role="teacher").first_or_404()
    teacher.status = "inactive" if teacher.status == "active" else "active"
    db.session.commit()
    flash(f"Teacher '{teacher.full_name}' is now {teacher.status}.", "info")
    return redirect(url_for("admin.teachers"))


# ---------------------------
# Manage Courses / Subjects, Classrooms & Schedules
# ---------------------------
@admin_bp.route("/courses")
@role_required("admin")
def courses():
    course_list = Course.query.order_by(Course.course_code.asc()).all()
    teachers = (
        User.query.filter_by(role="teacher", status="active")
        .order_by(User.full_name.asc())
        .all()
    )
    all_students = (
        User.query.filter_by(role="student", status="active")
        .order_by(User.student_roll_no.asc(), User.full_name.asc())
        .all()
    )
    departments = Department.query.order_by(Department.code.asc()).all()
    semesters = Semester.query.order_by(Semester.number.asc()).all()
    sections = Section.query.order_by(Section.name.asc()).all()
    classrooms = Classroom.query.order_by(Classroom.name.asc()).all()
    enrolled_map = {
        c.id: {e.student_id for e in c.enrollments.all()} for c in course_list
    }
    return render_template(
        "admin/courses.html",
        courses=course_list,
        teachers=teachers,
        all_students=all_students,
        departments=departments,
        semesters=semesters,
        sections=sections,
        classrooms=classrooms,
        day_names=DAY_NAMES,
        enrolled_map=enrolled_map,
    )


def _optional_int_field(field_name: str) -> int | None:
    raw = (request.form.get(field_name) or "").strip()
    return int(raw) if raw.isdigit() else None


@admin_bp.route("/courses/add", methods=["POST"])
@role_required("admin")
def add_course():
    course_name = (request.form.get("course_name") or "").strip()
    course_code = (request.form.get("course_code") or "").strip().upper()
    teacher_id_raw = (request.form.get("teacher_id") or "").strip()

    if not course_name or not course_code:
        flash("Course name and course code are required.", "danger")
        return redirect(url_for("admin.courses"))

    if Course.query.filter(Course.course_code.ilike(course_code)).first():
        flash(f"Course code '{course_code}' already exists.", "danger")
        return redirect(url_for("admin.courses"))

    teacher_id = None
    if teacher_id_raw:
        if not teacher_id_raw.isdigit():
            flash("Selected teacher is invalid.", "danger")
            return redirect(url_for("admin.courses"))
        teacher = User.query.filter_by(id=int(teacher_id_raw), role="teacher").first()
        if not teacher:
            flash("Selected teacher is invalid.", "danger")
            return redirect(url_for("admin.courses"))
        teacher_id = teacher.id

    course = Course(
        course_name=course_name,
        course_code=course_code,
        teacher_id=teacher_id,
        department_id=_optional_int_field("department_id"),
        semester_id=_optional_int_field("semester_id"),
        section_id=_optional_int_field("section_id"),
        classroom_id=_optional_int_field("classroom_id"),
    )
    db.session.add(course)
    db.session.commit()
    flash(f"Subject '{course_code} — {course_name}' created successfully.", "success")
    return redirect(url_for("admin.courses"))


@admin_bp.route("/courses/<int:course_id>/edit", methods=["POST"])
@role_required("admin")
def edit_course(course_id: int):
    course = db.get_or_404(Course, course_id)
    course_name = (request.form.get("course_name") or "").strip()
    course_code = (request.form.get("course_code") or "").strip().upper()
    teacher_id_raw = (request.form.get("teacher_id") or "").strip()

    if not course_name or not course_code:
        flash("Course name and course code are required.", "danger")
        return redirect(url_for("admin.courses"))

    dup = Course.query.filter(Course.course_code.ilike(course_code), Course.id != course.id).first()
    if dup:
        flash(f"Course code '{course_code}' is already in use.", "danger")
        return redirect(url_for("admin.courses"))

    teacher_id = None
    if teacher_id_raw:
        if not teacher_id_raw.isdigit():
            flash("Selected teacher is invalid.", "danger")
            return redirect(url_for("admin.courses"))
        teacher = User.query.filter_by(id=int(teacher_id_raw), role="teacher").first()
        if not teacher:
            flash("Selected teacher is invalid.", "danger")
            return redirect(url_for("admin.courses"))
        teacher_id = teacher.id

    course.course_name = course_name
    course.course_code = course_code
    course.teacher_id = teacher_id
    if "department_id" in request.form:
        course.department_id = _optional_int_field("department_id")
    if "semester_id" in request.form:
        course.semester_id = _optional_int_field("semester_id")
    if "section_id" in request.form:
        course.section_id = _optional_int_field("section_id")
    if "classroom_id" in request.form:
        course.classroom_id = _optional_int_field("classroom_id")
    db.session.commit()
    flash(f"Updated subject '{course.course_code}'.", "success")
    return redirect(url_for("admin.courses"))


@admin_bp.route("/courses/<int:course_id>/schedules/add", methods=["POST"])
@role_required("admin")
def add_course_schedule(course_id: int):
    course = db.get_or_404(Course, course_id)
    day_of_week = request.form.get("day_of_week", type=int)
    start_time = (request.form.get("start_time") or "").strip()
    end_time = (request.form.get("end_time") or "").strip()
    open_time = (request.form.get("attendance_open_time") or "").strip()
    close_time = (request.form.get("attendance_close_time") or "").strip()
    classroom_id = _optional_int_field("classroom_id") or course.classroom_id

    if day_of_week is None or not (0 <= day_of_week <= 6):
        flash("Please select a valid day of the week.", "danger")
        return redirect(url_for("admin.courses"))
    if not (start_time and end_time and open_time and close_time):
        flash("Class start/end times and attendance open/close window are required.", "danger")
        return redirect(url_for("admin.courses"))
    if close_time <= open_time:
        flash("Attendance close time must be after attendance open time.", "danger")
        return redirect(url_for("admin.courses"))

    sched = ClassSchedule(
        course_id=course.id,
        classroom_id=classroom_id,
        day_of_week=day_of_week,
        start_time=start_time[:5],
        end_time=end_time[:5],
        attendance_open_time=open_time[:5],
        attendance_close_time=close_time[:5],
    )
    db.session.add(sched)
    db.session.commit()
    flash(
        f"Added schedule for {course.course_code} ({sched.day_name} {sched.start_time}-{sched.end_time}, "
        f"attendance {sched.attendance_open_time}-{sched.attendance_close_time} PKT).",
        "success",
    )
    return redirect(url_for("admin.courses"))


@admin_bp.route("/courses/schedules/<int:schedule_id>/delete", methods=["POST"])
@role_required("admin")
def delete_course_schedule(schedule_id: int):
    sched = db.get_or_404(ClassSchedule, schedule_id)
    db.session.delete(sched)
    db.session.commit()
    flash("Class schedule removed.", "info")
    return redirect(url_for("admin.courses"))


@admin_bp.route("/courses/<int:course_id>/enrollments", methods=["POST"])
@role_required("admin")
def update_course_enrollments(course_id: int):
    course = db.get_or_404(Course, course_id)
    selected_ids = {int(sid) for sid in request.form.getlist("student_ids") if sid.isdigit()}

    # Validate selected IDs are actual students
    valid_student_ids = {
        u.id for u in User.query.filter(User.role == "student", User.id.in_(selected_ids)).all()
    } if selected_ids else set()

    current_enrollments = {e.student_id: e for e in course.enrollments.all()}

    # Remove unchecked students
    for sid, enrollment in current_enrollments.items():
        if sid not in valid_student_ids:
            db.session.delete(enrollment)

    # Add newly checked students
    for sid in valid_student_ids:
        if sid not in current_enrollments:
            db.session.add(Enrollment(student_id=sid, course_id=course.id))

    db.session.commit()
    flash(
        f"Updated enrollment roster for '{course.course_code}' ({len(valid_student_ids)} students enrolled).",
        "success",
    )
    return redirect(url_for("admin.courses"))


@admin_bp.route("/courses/<int:course_id>/delete", methods=["POST"])
@role_required("admin")
def delete_course(course_id: int):
    course = db.get_or_404(Course, course_id)
    code = course.course_code
    # Preserve audit log history while respecting SQLite foreign key constraints
    session_ids = [s.id for s in course.sessions.all()]
    if session_ids:
        AttendanceAuditLog.query.filter(AttendanceAuditLog.session_id.in_(session_ids)).update(
            {AttendanceAuditLog.session_id: None}, synchronize_session=False
        )
    AttendanceAuditLog.query.filter_by(course_id=course.id).update(
        {AttendanceAuditLog.course_id: None}, synchronize_session=False
    )
    db.session.delete(course)
    db.session.commit()
    flash(f"Course '{code}' and its related sessions were deleted.", "info")
    return redirect(url_for("admin.courses"))


# ---------------------------
# Attendance Reports & CSV Export
# ---------------------------
def _filtered_admin_records():
    department_id = request.args.get("department_id", type=int)
    semester_id = request.args.get("semester_id", type=int)
    section_id = request.args.get("section_id", type=int)
    teacher_id = request.args.get("teacher_id", type=int)
    course_id = request.args.get("course_id", type=int)
    student_id = request.args.get("student_id", type=int)
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()

    query = (
        AttendanceRecord.query.join(AttendanceSession)
        .join(Course, AttendanceSession.course_id == Course.id)
        .join(User, AttendanceRecord.student_id == User.id)
    )

    if department_id:
        query = query.filter(Course.department_id == department_id)
    if semester_id:
        query = query.filter(Course.semester_id == semester_id)
    if section_id:
        query = query.filter(Course.section_id == section_id)
    if teacher_id:
        query = query.filter(Course.teacher_id == teacher_id)
    if course_id:
        query = query.filter(AttendanceSession.course_id == course_id)
    if student_id:
        query = query.filter(AttendanceRecord.student_id == student_id)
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
        "department_id": department_id,
        "semester_id": semester_id,
        "section_id": section_id,
        "teacher_id": teacher_id,
        "course_id": course_id,
        "student_id": student_id,
        "date_from": date_from,
        "date_to": date_to,
    }
    return records, filters


@admin_bp.route("/reports")
@role_required("admin")
def reports():
    records, filters = _filtered_admin_records()
    courses = Course.query.order_by(Course.course_code.asc()).all()
    students = (
        User.query.filter_by(role="student")
        .order_by(User.student_roll_no.asc(), User.full_name.asc())
        .all()
    )
    teachers = User.query.filter_by(role="teacher").order_by(User.full_name.asc()).all()
    departments = Department.query.order_by(Department.code.asc()).all()
    semesters = Semester.query.order_by(Semester.number.asc()).all()
    sections = Section.query.order_by(Section.name.asc()).all()

    subject_summary = build_subject_wise_summary(
        course_id=filters["course_id"],
        student_id=filters["student_id"],
        teacher_id=filters["teacher_id"],
        department_id=filters["department_id"],
        semester_id=filters["semester_id"],
        section_id=filters["section_id"],
    )
    low_alerts = build_low_attendance_alerts(subject_summary, threshold=75.0)
    analytics = build_grouped_analytics(subject_summary)

    return render_template(
        "admin/reports.html",
        records=records,
        subject_summary=subject_summary,
        low_alerts=low_alerts,
        analytics=analytics,
        courses=courses,
        students=students,
        teachers=teachers,
        departments=departments,
        semesters=semesters,
        sections=sections,
        filters=filters,
    )


@admin_bp.route("/reports/<int:record_id>/edit", methods=["POST"])
@role_required("admin")
def edit_attendance_record(record_id: int):
    """Allow Admin to correct an attendance record with a mandatory audit log entry."""
    from flask_login import current_user

    rec = db.get_or_404(AttendanceRecord, record_id)
    new_status = (request.form.get("status") or "").strip().lower()
    reason = (request.form.get("reason") or "").strip()

    if new_status not in ("present", "absent", "late"):
        flash("Status must be present, late, or absent.", "danger")
        return redirect(url_for("admin.reports"))
    if len(reason) < 5:
        flash("A mandatory correction reason (at least 5 characters) is required.", "danger")
        return redirect(url_for("admin.reports"))

    old_status = rec.status
    now = utc_now()
    rec.status = new_status
    rec.updated_by_id = current_user.id
    rec.updated_reason = reason[:300]
    rec.updated_at = now
    rec.verification_result = (
        f"Admin correction ({old_status}->{new_status}) by {current_user.full_name}: {reason}"
    )[:255]

    audit = AttendanceAuditLog(
        student_id=rec.student_id,
        course_id=rec.session.course_id,
        session_id=rec.session_id,
        submitted_code=rec.session.session_code,
        event_type="admin_correction",
        rejection_category="admin_correction",
        reason=f"Changed status {old_status} -> {new_status}: {reason}"[:300],
        distance_meters=rec.distance_meters,
        face_confidence=rec.face_confidence,
        review_status="approved",
        reviewed_by_id=current_user.id,
        review_reason=reason[:300],
        reviewed_at=now,
        created_at=now,
    )
    db.session.add(audit)
    db.session.commit()
    flash(
        f"Updated attendance record for {rec.student.full_name} ({old_status} -> {new_status}) and logged in Audit Logs.",
        "success",
    )
    return redirect(url_for("admin.reports"))


@admin_bp.route("/reports/export/excel")
@role_required("admin")
def export_reports_excel():
    _, filters = _filtered_admin_records()
    rows = build_subject_wise_summary(
        course_id=filters["course_id"],
        student_id=filters["student_id"],
        teacher_id=filters["teacher_id"],
        department_id=filters["department_id"],
        semester_id=filters["semester_id"],
        section_id=filters["section_id"],
    )
    headers = [
        "Subject Code",
        "Subject Name",
        "Dept / Sem / Sec",
        "Teacher",
        "Roll No",
        "Student Name",
        "Total Classes",
        "Present",
        "Absent",
        "Attendance (%)",
    ]
    data_rows = [
        [
            r["course"].course_code,
            r["course"].course_name,
            r["course"].academic_label,
            r["course"].teacher.full_name if r["course"].teacher else "Unassigned",
            r["student"].student_roll_no or "",
            r["student"].full_name,
            r["total_classes"],
            r["present_classes"],
            r["absent_classes"],
            r["attendance_percentage"],
        ]
        for r in rows
    ]
    xlsx = build_excel_bytes("University Subject Attendance", headers, data_rows)
    filename = f"attendance_report_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.xlsx"
    return Response(
        xlsx,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@admin_bp.route("/reports/export/pdf")
@role_required("admin")
def export_reports_pdf():
    _, filters = _filtered_admin_records()
    rows = build_subject_wise_summary(
        course_id=filters["course_id"],
        student_id=filters["student_id"],
        teacher_id=filters["teacher_id"],
        department_id=filters["department_id"],
        semester_id=filters["semester_id"],
        section_id=filters["section_id"],
    )
    headers = [
        "Code",
        "Subject",
        "Academic",
        "Student",
        "Roll No",
        "Total",
        "Present",
        "Absent",
        "Att %",
    ]
    data_rows = [
        [
            r["course"].course_code,
            r["course"].course_name,
            r["course"].academic_label,
            r["student"].full_name,
            r["student"].student_roll_no or "",
            r["total_classes"],
            r["present_classes"],
            r["absent_classes"],
            f"{r['attendance_percentage']:.1f}%",
        ]
        for r in rows
    ]
    pdf_bytes = build_pdf_bytes(
        "SmartAttend AI - University Attendance Report",
        "Subject-Wise Attendance Summary (PKT)",
        headers,
        data_rows,
    )
    filename = f"attendance_report_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.pdf"
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@admin_bp.route("/reports/subject-summary/export")
@role_required("admin")
def export_subject_summary_csv():
    course_id = request.args.get("course_id", type=int)
    student_id = request.args.get("student_id", type=int)
    rows = build_subject_wise_summary(course_id=course_id, student_id=student_id)

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Subject Code",
            "Subject Name",
            "Teacher",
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
                row["course"].teacher.full_name if row["course"].teacher else "Unassigned",
                row["student"].student_roll_no or "",
                row["student"].full_name,
                row["total_classes"],
                row["present_classes"],
                row["absent_classes"],
                f"{row['attendance_percentage']:.1f}",
            ]
        )

    filename = f"admin_subject_summary_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@admin_bp.route("/reports/export")
@role_required("admin")
def export_reports_csv():
    records, _ = _filtered_admin_records()

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Record ID",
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
                rec.id,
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

    csv_data = output.getvalue()
    filename = f"attendance_report_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.csv"
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ---------------------------
# Campus Geofence & Verification Settings
# ---------------------------
@admin_bp.route("/settings", methods=["GET", "POST"])
@role_required("admin")
def settings():
    campus = CampusSettings.get_current(current_app.config)

    if request.method == "POST":
        campus_name = (request.form.get("campus_name") or "").strip() or "University Campus"
        lat_raw = (request.form.get("latitude") or "").strip()
        lon_raw = (request.form.get("longitude") or "").strip()
        geofence_enabled = request.form.get("geofence_enabled") == "on"
        face_enabled = request.form.get("face_verification_enabled") == "on"

        try:
            radius = float(request.form.get("radius_meters", campus.radius_meters))
            threshold_pct = float(
                request.form.get("face_match_threshold", campus.face_match_threshold * 100)
            )
        except ValueError:
            flash("Please provide valid numeric radius and face similarity threshold.", "danger")
            return redirect(url_for("admin.settings"))

        lat = None
        lon = None
        if lat_raw or lon_raw:
            if not (lat_raw and lon_raw):
                flash("Please provide both latitude and longitude together.", "danger")
                return redirect(url_for("admin.settings"))
            try:
                lat = float(lat_raw)
                lon = float(lon_raw)
            except ValueError:
                flash("Latitude and longitude must be valid decimal coordinates.", "danger")
                return redirect(url_for("admin.settings"))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                flash("Latitude must be between -90 and 90; longitude between -180 and 180.", "danger")
                return redirect(url_for("admin.settings"))
        elif geofence_enabled:
            flash(
                "Please set the university campus GPS location (click 'Use My Current Browser Location' "
                "or enter latitude and longitude manually) before enabling geofencing.",
                "danger",
            )
            return redirect(url_for("admin.settings"))

        if radius < 10 or radius > 50000:
            flash("Campus geofence radius must be between 10 and 50,000 meters.", "danger")
            return redirect(url_for("admin.settings"))
        if threshold_pct < 30 or threshold_pct > 95:
            flash("Face match threshold must be between 30% and 95%.", "danger")
            return redirect(url_for("admin.settings"))

        campus.campus_name = campus_name
        campus.latitude = lat
        campus.longitude = lon
        campus.radius_meters = radius
        campus.geofence_enabled = geofence_enabled
        campus.face_verification_enabled = face_enabled
        campus.face_match_threshold = round(threshold_pct / 100.0, 3)

        db.session.commit()
        flash("Campus geofence and verification settings saved to database.", "success")
        return redirect(url_for("admin.settings"))

    return render_template("admin/settings.html", campus=campus)


# ---------------------------
# Failed Verification & Manual Approval Audit Logs
# ---------------------------
@admin_bp.route("/audit-logs")
@role_required("admin")
def audit_logs():
    course_id = request.args.get("course_id", type=int)
    student_id = request.args.get("student_id", type=int)
    category = (request.args.get("category") or "").strip()
    event_type = (request.args.get("event_type") or "").strip()
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()

    query = AttendanceAuditLog.query
    if course_id:
        query = query.filter(AttendanceAuditLog.course_id == course_id)
    if student_id:
        query = query.filter(AttendanceAuditLog.student_id == student_id)
    if category:
        query = query.filter(AttendanceAuditLog.rejection_category == category)
    if event_type in ("rejected", "manual_approval", "teacher_correction", "admin_correction"):
        query = query.filter(AttendanceAuditLog.event_type == event_type)
    if date_from:
        bounds = pkt_date_to_utc_range(date_from)
        if bounds:
            query = query.filter(AttendanceAuditLog.created_at >= bounds[0])
    if date_to:
        bounds = pkt_date_to_utc_range(date_to)
        if bounds:
            query = query.filter(AttendanceAuditLog.created_at < bounds[1])

    logs = query.order_by(AttendanceAuditLog.created_at.desc()).limit(300).all()
    courses = Course.query.order_by(Course.course_code.asc()).all()
    students = (
        User.query.filter_by(role="student")
        .order_by(User.student_roll_no.asc(), User.full_name.asc())
        .all()
    )

    categories = [
        ("face_mismatch", "Face Mismatch"),
        ("no_face", "No Face Detected"),
        ("multiple_faces", "Multiple Faces"),
        ("face_not_enrolled", "Face Not Enrolled"),
        ("face_quality", "Poor Face Image"),
        ("outside_campus", "Outside Campus / Classroom"),
        ("poor_gps_accuracy", "Unreliable GPS Accuracy"),
        ("location_missing", "Location Missing"),
        ("geofence_unconfigured", "Geofence Unconfigured"),
        ("qr_expired_token", "Expired Dynamic QR"),
        ("qr_revoked", "Revoked / Reused QR"),
        ("outside_time_window", "Outside Time Window"),
        ("impossible_travel", "Impossible Travel (Suspicious)"),
        ("rate_limited", "Rate Limited"),
        ("expired_code", "Expired QR/Code"),
        ("closed_session", "Closed Session"),
        ("invalid_code", "Invalid Code"),
        ("not_enrolled", "Not Enrolled"),
        ("duplicate", "Duplicate Attempt"),
        ("manual_approval", "Manual Approval"),
        ("teacher_correction", "Teacher Correction"),
        ("admin_correction", "Admin Correction"),
    ]

    return render_template(
        "admin/audit_logs.html",
        logs=logs,
        courses=courses,
        students=students,
        categories=categories,
        filters={
            "course_id": course_id,
            "student_id": student_id,
            "category": category,
            "event_type": event_type,
            "date_from": date_from,
            "date_to": date_to,
        },
    )


# ---------------------------
# Manage Departments, Semesters & Sections (Dynamic Academic Hierarchy)
# ---------------------------
@admin_bp.route("/academics")
@role_required("admin")
def academics():
    departments = Department.query.order_by(Department.code.asc()).all()
    semesters = Semester.query.order_by(Semester.number.asc()).all()
    sections = Section.query.order_by(Section.name.asc()).all()
    return render_template(
        "admin/academics.html",
        departments=departments,
        semesters=semesters,
        sections=sections,
    )


@admin_bp.route("/academics/departments/add", methods=["POST"])
@role_required("admin")
def add_department():
    code = (request.form.get("code") or "").strip().upper()
    name = (request.form.get("name") or "").strip()
    if not code or not name:
        flash("Department code and name are required.", "danger")
        return redirect(url_for("admin.academics"))
    if Department.query.filter(or_(Department.code.ilike(code), Department.name.ilike(name))).first():
        flash(f"Department '{code}' or '{name}' already exists.", "danger")
        return redirect(url_for("admin.academics"))
    db.session.add(Department(code=code, name=name))
    db.session.commit()
    flash(f"Department '{code} — {name}' created.", "success")
    return redirect(url_for("admin.academics"))


@admin_bp.route("/academics/departments/<int:dept_id>/edit", methods=["POST"])
@role_required("admin")
def edit_department(dept_id: int):
    dept = db.get_or_404(Department, dept_id)
    code = (request.form.get("code") or "").strip().upper()
    name = (request.form.get("name") or "").strip()
    if not code or not name:
        flash("Department code and name are required.", "danger")
        return redirect(url_for("admin.academics"))
    dup = Department.query.filter(
        or_(Department.code.ilike(code), Department.name.ilike(name)),
        Department.id != dept.id,
    ).first()
    if dup:
        flash("Another department already uses that code or name.", "danger")
        return redirect(url_for("admin.academics"))
    dept.code = code
    dept.name = name
    db.session.commit()
    flash(f"Updated department '{code}'.", "success")
    return redirect(url_for("admin.academics"))


@admin_bp.route("/academics/departments/<int:dept_id>/delete", methods=["POST"])
@role_required("admin")
def delete_department(dept_id: int):
    dept = db.get_or_404(Department, dept_id)
    Course.query.filter_by(department_id=dept.id).update(
        {Course.department_id: None}, synchronize_session=False
    )
    User.query.filter_by(department_id=dept.id).update(
        {User.department_id: None}, synchronize_session=False
    )
    db.session.delete(dept)
    db.session.commit()
    flash(f"Department '{dept.code}' deleted.", "info")
    return redirect(url_for("admin.academics"))


@admin_bp.route("/academics/semesters/add", methods=["POST"])
@role_required("admin")
def add_semester():
    number = request.form.get("number", type=int)
    name = (request.form.get("name") or "").strip()
    if number is None or not (1 <= number <= 12):
        flash("Semester number must be between 1 and 12.", "danger")
        return redirect(url_for("admin.academics"))
    if not name:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number if number < 20 else number % 10, "th")
        name = f"{number}{suffix} Semester"
    if Semester.query.filter(or_(Semester.number == number, Semester.name.ilike(name))).first():
        flash(f"Semester {number} already exists.", "danger")
        return redirect(url_for("admin.academics"))
    db.session.add(Semester(number=number, name=name))
    db.session.commit()
    flash(f"Added '{name}'.", "success")
    return redirect(url_for("admin.academics"))


@admin_bp.route("/academics/semesters/<int:sem_id>/delete", methods=["POST"])
@role_required("admin")
def delete_semester(sem_id: int):
    sem = db.get_or_404(Semester, sem_id)
    Course.query.filter_by(semester_id=sem.id).update(
        {Course.semester_id: None}, synchronize_session=False
    )
    User.query.filter_by(semester_id=sem.id).update(
        {User.semester_id: None}, synchronize_session=False
    )
    db.session.delete(sem)
    db.session.commit()
    flash(f"Deleted '{sem.name}'.", "info")
    return redirect(url_for("admin.academics"))


@admin_bp.route("/academics/sections/add", methods=["POST"])
@role_required("admin")
def add_section():
    name = (request.form.get("name") or "").strip().upper()
    if not name:
        flash("Section name is required.", "danger")
        return redirect(url_for("admin.academics"))
    if Section.query.filter(Section.name.ilike(name)).first():
        flash(f"Section '{name}' already exists.", "danger")
        return redirect(url_for("admin.academics"))
    db.session.add(Section(name=name))
    db.session.commit()
    flash(f"Section '{name}' created.", "success")
    return redirect(url_for("admin.academics"))


@admin_bp.route("/academics/sections/<int:sec_id>/delete", methods=["POST"])
@role_required("admin")
def delete_section(sec_id: int):
    sec = db.get_or_404(Section, sec_id)
    Course.query.filter_by(section_id=sec.id).update(
        {Course.section_id: None}, synchronize_session=False
    )
    User.query.filter_by(section_id=sec.id).update(
        {User.section_id: None}, synchronize_session=False
    )
    db.session.delete(sec)
    db.session.commit()
    flash(f"Section '{sec.name}' deleted.", "info")
    return redirect(url_for("admin.academics"))


# ---------------------------
# Manage Classrooms & Classroom-Level GPS / BLE Beacons
# ---------------------------
@admin_bp.route("/classrooms")
@role_required("admin")
def classrooms():
    room_list = Classroom.query.order_by(Classroom.name.asc()).all()
    return render_template("admin/classrooms.html", classrooms=room_list)


def _parse_classroom_gps():
    lat_raw = (request.form.get("latitude") or "").strip()
    lon_raw = (request.form.get("longitude") or "").strip()
    lat = None
    lon = None
    if lat_raw or lon_raw:
        if not (lat_raw and lon_raw):
            return None, None, "Provide both latitude and longitude together."
        try:
            lat = float(lat_raw)
            lon = float(lon_raw)
        except ValueError:
            return None, None, "Latitude and longitude must be valid decimal numbers."
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None, None, "Coordinates are out of valid bounds."
    return lat, lon, None


@admin_bp.route("/classrooms/add", methods=["POST"])
@role_required("admin")
def add_classroom():
    name = (request.form.get("name") or "").strip()
    building = (request.form.get("building") or "").strip() or None
    ble_uuid = (request.form.get("ble_beacon_uuid") or "").strip() or None
    try:
        radius = float(request.form.get("radius_meters") or 20.0)
        max_acc = float(request.form.get("max_accuracy_meters") or 50.0)
    except ValueError:
        flash("Radius and max GPS accuracy must be numeric.", "danger")
        return redirect(url_for("admin.classrooms"))

    if not name:
        flash("Classroom name is required.", "danger")
        return redirect(url_for("admin.classrooms"))
    if Classroom.query.filter(Classroom.name.ilike(name)).first():
        flash(f"Classroom '{name}' already exists.", "danger")
        return redirect(url_for("admin.classrooms"))
    if not (5 <= radius <= 5000):
        flash("Classroom geofence radius must be between 5 and 5,000 meters.", "danger")
        return redirect(url_for("admin.classrooms"))

    lat, lon, err = _parse_classroom_gps()
    if err:
        flash(err, "danger")
        return redirect(url_for("admin.classrooms"))

    room = Classroom(
        name=name,
        building=building,
        latitude=lat,
        longitude=lon,
        radius_meters=radius,
        max_accuracy_meters=max(5.0, min(500.0, max_acc)),
        ble_beacon_uuid=ble_uuid,
    )
    db.session.add(room)
    db.session.commit()
    flash(f"Classroom '{name}' created.", "success")
    return redirect(url_for("admin.classrooms"))


@admin_bp.route("/classrooms/<int:room_id>/edit", methods=["POST"])
@role_required("admin")
def edit_classroom(room_id: int):
    room = db.get_or_404(Classroom, room_id)
    name = (request.form.get("name") or "").strip()
    building = (request.form.get("building") or "").strip() or None
    ble_uuid = (request.form.get("ble_beacon_uuid") or "").strip() or None
    try:
        radius = float(request.form.get("radius_meters") or room.radius_meters)
        max_acc = float(request.form.get("max_accuracy_meters") or room.max_accuracy_meters)
    except ValueError:
        flash("Radius and max GPS accuracy must be numeric.", "danger")
        return redirect(url_for("admin.classrooms"))

    if not name:
        flash("Classroom name is required.", "danger")
        return redirect(url_for("admin.classrooms"))
    dup = Classroom.query.filter(Classroom.name.ilike(name), Classroom.id != room.id).first()
    if dup:
        flash(f"Another classroom already uses name '{name}'.", "danger")
        return redirect(url_for("admin.classrooms"))
    if not (5 <= radius <= 5000):
        flash("Classroom geofence radius must be between 5 and 5,000 meters.", "danger")
        return redirect(url_for("admin.classrooms"))

    lat, lon, err = _parse_classroom_gps()
    if err:
        flash(err, "danger")
        return redirect(url_for("admin.classrooms"))

    room.name = name
    room.building = building
    room.latitude = lat
    room.longitude = lon
    room.radius_meters = radius
    room.max_accuracy_meters = max(5.0, min(500.0, max_acc))
    room.ble_beacon_uuid = ble_uuid
    db.session.commit()
    flash(f"Updated classroom '{room.name}'.", "success")
    return redirect(url_for("admin.classrooms"))


@admin_bp.route("/classrooms/<int:room_id>/delete", methods=["POST"])
@role_required("admin")
def delete_classroom(room_id: int):
    room = db.get_or_404(Classroom, room_id)
    Course.query.filter_by(classroom_id=room.id).update(
        {Course.classroom_id: None}, synchronize_session=False
    )
    AttendanceSession.query.filter_by(classroom_id=room.id).update(
        {AttendanceSession.classroom_id: None}, synchronize_session=False
    )
    ClassSchedule.query.filter_by(classroom_id=room.id).update(
        {ClassSchedule.classroom_id: None}, synchronize_session=False
    )
    db.session.delete(room)
    db.session.commit()
    flash(f"Classroom '{room.name}' deleted.", "info")
    return redirect(url_for("admin.classrooms"))


# ---------------------------
# Registered Students Excel Sheet & Official Student Registry (Anti-Duplicate)
# ---------------------------
def _normalize_registry_roll(raw: object) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip()).upper()


@admin_bp.route("/students/export/excel")
@role_required("admin")
def export_registered_students_excel():
    """Export an Excel (.xlsx) sheet of all registered student accounts."""
    students = (
        User.query.filter_by(role="student")
        .order_by(User.student_roll_no.asc(), User.full_name.asc())
        .all()
    )
    headers = [
        "Roll No",
        "Full Name",
        "Email",
        "Department",
        "Semester",
        "Section",
        "Academic Session",
        "Email Verified",
        "Face Enrolled",
        "Status",
        "Registered At (PKT)",
    ]
    rows = [
        [
            s.student_roll_no or "",
            s.full_name,
            s.email,
            s.department_display,
            s.semester_obj.name if s.semester_obj else "",
            s.section_obj.name if s.section_obj else "",
            s.academic_session or "",
            "Yes" if s.email_verified else "Pending",
            "Enrolled" if s.has_face_enrolled else "Pending",
            s.status.title(),
            format_pkt(s.created_at, "%Y-%m-%d %H:%M PKT"),
        ]
        for s in students
    ]
    xlsx = build_excel_bytes("Registered Students", headers, rows)
    filename = f"registered_students_{pkt_now().strftime('%Y%m%d_%H%M%S')}_PKT.xlsx"
    return Response(
        xlsx,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@admin_bp.route("/students/registry")
@role_required("admin")
def student_registry():
    q = (request.args.get("q") or "").strip()
    reg_filter = (request.args.get("registered") or "").strip()
    campus = CampusSettings.get_current(current_app.config)

    query = StudentRegistry.query
    if q:
        like_q = f"%{q}%"
        query = query.filter(
            or_(
                StudentRegistry.roll_no.ilike(like_q),
                StudentRegistry.full_name.ilike(like_q),
                StudentRegistry.email.ilike(like_q),
            )
        )
    if reg_filter == "yes":
        query = query.filter(StudentRegistry.is_registered.is_(True))
    elif reg_filter == "no":
        query = query.filter(StudentRegistry.is_registered.is_(False))

    entries = query.order_by(StudentRegistry.roll_no.asc()).all()
    total_count = StudentRegistry.query.count()
    registered_count = StudentRegistry.query.filter_by(is_registered=True).count()
    pending_count = max(0, total_count - registered_count)
    total_user_students = User.query.filter_by(role="student").count()

    return render_template(
        "admin/student_registry.html",
        entries=entries,
        q=q,
        reg_filter=reg_filter,
        campus=campus,
        stats={
            "total": total_count,
            "registered": registered_count,
            "pending": pending_count,
            "user_students": total_user_students,
        },
    )


@admin_bp.route("/students/registry/template")
@role_required("admin")
def download_student_registry_template():
    """Download a sample .xlsx Excel template for uploading official university students."""
    headers = [
        "Roll No",
        "Full Name",
        "Email",
        "Department",
        "Semester",
        "Section",
        "Academic Session",
    ]
    sample_rows = [
        ["CS-2022-101", "Ayesha Siddiqui", "ayesha.siddiqui@university.edu", "CS", 7, "A", "2022-2026"],
        ["CS-2022-102", "Hamza Tariq", "hamza.tariq@university.edu", "CS", 7, "A", "2022-2026"],
    ]
    xlsx = build_excel_bytes("Student Registry Template", headers, sample_rows)
    return Response(
        xlsx,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=student_registry_template.xlsx"},
    )


@admin_bp.route("/students/registry/sync-existing", methods=["POST"])
@role_required("admin")
def sync_existing_students_to_registry():
    """Populate/sync all currently registered student accounts into the Excel Student Registry."""
    students = User.query.filter_by(role="student").all()
    added = 0
    linked = 0
    for st in students:
        roll = _normalize_registry_roll(st.student_roll_no)
        if not roll:
            continue
        entry = StudentRegistry.query.filter(StudentRegistry.roll_no.ilike(roll)).first()
        if entry is None:
            db.session.add(
                StudentRegistry(
                    roll_no=roll,
                    full_name=st.full_name,
                    email=st.email.lower(),
                    department_code=st.department_obj.code if st.department_obj else None,
                    semester_number=st.semester_obj.number if st.semester_obj else None,
                    section_name=st.section_obj.name if st.section_obj else None,
                    academic_session=st.academic_session,
                    is_registered=True,
                    registered_user_id=st.id,
                    registered_at=st.created_at,
                )
            )
            added += 1
        elif not entry.is_registered:
            entry.is_registered = True
            entry.registered_user_id = st.id
            entry.registered_at = st.created_at
            linked += 1
    db.session.commit()
    flash(
        f"Synced existing student accounts to Registry: {added} added, {linked} marked registered.",
        "success",
    )
    return redirect(url_for("admin.student_registry"))


@admin_bp.route("/students/registry/upload", methods=["POST"])
@role_required("admin")
def upload_student_registry_excel():
    """Import an Admin Excel (.xlsx) sheet of university students to prevent duplicate registrations."""
    file = request.files.get("excel_file")
    if not file or not file.filename:
        flash("Please choose an Excel (.xlsx) file to upload.", "danger")
        return redirect(url_for("admin.student_registry"))

    if not file.filename.lower().endswith(".xlsx"):
        flash("Only Excel (.xlsx) files are supported.", "danger")
        return redirect(url_for("admin.student_registry"))

    try:
        wb = load_workbook(filename=BytesIO(file.read()), read_only=True, data_only=True)
        ws = wb.active
        if ws is None:
            flash("The uploaded Excel workbook has no active worksheet.", "danger")
            return redirect(url_for("admin.student_registry"))
        all_rows = list(ws.iter_rows(values_only=True))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        flash("Could not read Excel file. Make sure it is a valid .xlsx workbook.", "danger")
        return redirect(url_for("admin.student_registry"))

    # Locate the header row (supports both raw sheets starting at row 1 and titled sheets like our template)
    header_idx = None
    col_map: dict[str, int] = {}
    for idx, row in enumerate(all_rows[:10]):
        normalized = [str(c or "").strip().lower() for c in row]
        if any("roll" in c or "registration" in c for c in normalized) and any(
            "name" in c for c in normalized
        ):
            header_idx = idx
            for col_i, label in enumerate(normalized):
                if "roll" in label or "registration" in label:
                    col_map["roll_no"] = col_i
                elif "name" in label:
                    col_map["full_name"] = col_i
                elif "email" in label:
                    col_map["email"] = col_i
                elif "dept" in label or "department" in label:
                    col_map["department"] = col_i
                elif "sem" in label:
                    col_map["semester"] = col_i
                elif "sec" in label:
                    col_map["section"] = col_i
                elif "session" in label:
                    col_map["session"] = col_i
            break

    if header_idx is None or "roll_no" not in col_map or "full_name" not in col_map:
        flash(
            "Excel sheet must contain at least 'Roll No' (or 'Registration Number') and 'Full Name' columns. Download the sample template for reference.",
            "danger",
        )
        return redirect(url_for("admin.student_registry"))

    added = 0
    skipped_duplicates = 0
    linked_existing = 0
    seen_rolls: set[str] = set()
    seen_emails: set[str] = set()

    def _cell(row_vals, key: str) -> str:
        c_idx = col_map.get(key)
        if c_idx is None or c_idx >= len(row_vals) or row_vals[c_idx] is None:
            return ""
        return str(row_vals[c_idx]).strip()

    for row in all_rows[header_idx + 1 :]:
        roll = _normalize_registry_roll(_cell(row, "roll_no"))
        full_name = _cell(row, "full_name")
        if not roll or not full_name:
            continue

        email = _cell(row, "email").lower() or None
        if roll in seen_rolls or (email and email in seen_emails):
            skipped_duplicates += 1
            continue
        seen_rolls.add(roll)
        if email:
            seen_emails.add(email)

        reg_clauses = [StudentRegistry.roll_no.ilike(roll)]
        if email:
            reg_clauses.append(StudentRegistry.email.ilike(email))
        existing_reg = StudentRegistry.query.filter(or_(*reg_clauses)).first()
        if existing_reg is not None:
            skipped_duplicates += 1
            continue

        # Check if student already has a User account -> mark immediately as registered
        user_clauses = [User.student_roll_no.ilike(roll)]
        if email:
            user_clauses.append(User.email.ilike(email))
        existing_user = User.query.filter(or_(*user_clauses)).first()

        raw_sem = _cell(row, "semester")
        sem_num = None
        if raw_sem:
            m = re.search(r"\d+", raw_sem)
            if m:
                sem_num = int(m.group(0))

        entry = StudentRegistry(
            roll_no=roll,
            full_name=full_name[:120],
            email=email[:150] if email else None,
            department_code=(_cell(row, "department").upper()[:30] or None),
            semester_number=sem_num,
            section_name=(_cell(row, "section").upper()[:20] or None),
            academic_session=(_cell(row, "session")[:32] or None),
            is_registered=existing_user is not None,
            registered_user_id=existing_user.id if existing_user else None,
            registered_at=existing_user.created_at if existing_user else None,
        )
        db.session.add(entry)
        added += 1
        if existing_user is not None:
            linked_existing += 1

    if request.form.get("enable_enforcement") == "1" and added > 0:
        campus = CampusSettings.get_current(current_app.config)
        campus.require_student_registry = True

    db.session.commit()
    flash(
        f"Excel import complete: {added} student(s) added ({linked_existing} already registered & linked), "
        f"{skipped_duplicates} duplicate row(s) skipped.",
        "success",
    )
    return redirect(url_for("admin.student_registry"))


@admin_bp.route("/students/registry/toggle", methods=["POST"])
@role_required("admin")
def toggle_student_registry_enforcement():
    campus = CampusSettings.get_current(current_app.config)
    campus.require_student_registry = not bool(campus.require_student_registry)
    db.session.commit()
    state = "ENABLED (only students listed in the Admin Excel sheet can register)" if campus.require_student_registry else "DISABLED (open registration with duplicate blocking)"
    flash(f"Strict Excel Student Registry enforcement is now {state}.", "info")
    return redirect(url_for("admin.student_registry"))


@admin_bp.route("/students/registry/<int:entry_id>/delete", methods=["POST"])
@role_required("admin")
def delete_student_registry_entry(entry_id: int):
    entry = db.get_or_404(StudentRegistry, entry_id)
    db.session.delete(entry)
    db.session.commit()
    flash(f"Removed '{entry.roll_no}' from the student Excel registry.", "info")
    return redirect(url_for("admin.student_registry"))
