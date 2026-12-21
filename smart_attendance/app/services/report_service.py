"""
Subject-wise attendance reporting & analytics service.
Computes total classes, present classes, absent classes, and attendance percentage
per student per subject without duplicating logic across Admin, Teacher, and Student portals.
"""

from app.models import (
    AttendanceRecord,
    AttendanceSession,
    Course,
    Enrollment,
    User,
    utc_now,
)
from app.time_utils import pkt_date_to_utc_range


def build_subject_wise_summary(
    course_id: int | None = None,
    student_id: int | None = None,
    teacher_id: int | None = None,
) -> list[dict]:
    """
    Return per-(student, subject) attendance statistics:
      - course, student
      - total_classes, present_classes, absent_classes, attendance_percentage
    """
    enr_query = (
        Enrollment.query.join(Course, Enrollment.course_id == Course.id)
        .join(User, Enrollment.student_id == User.id)
    )
    if course_id:
        enr_query = enr_query.filter(Course.id == course_id)
    if student_id:
        enr_query = enr_query.filter(User.id == student_id)
    if teacher_id:
        enr_query = enr_query.filter(Course.teacher_id == teacher_id)

    enrollments = enr_query.order_by(
        Course.course_code.asc(), User.student_roll_no.asc(), User.full_name.asc()
    ).all()

    if not enrollments:
        return []

    course_ids = sorted({e.course_id for e in enrollments})
    session_counts: dict[int, int] = {
        cid: AttendanceSession.query.filter_by(course_id=cid).count() for cid in course_ids
    }

    rows: list[dict] = []
    for enr in enrollments:
        total_classes = session_counts.get(enr.course_id, 0)
        present_classes = (
            AttendanceRecord.query.join(AttendanceSession)
            .filter(
                AttendanceSession.course_id == enr.course_id,
                AttendanceRecord.student_id == enr.student_id,
                AttendanceRecord.status == "present",
            )
            .count()
        )
        absent_classes = max(0, total_classes - present_classes)
        pct = round((present_classes / total_classes) * 100, 1) if total_classes > 0 else 0.0
        rows.append(
            {
                "course": enr.course,
                "student": enr.student,
                "total_classes": total_classes,
                "present_classes": present_classes,
                "absent_classes": absent_classes,
                "attendance_percentage": pct,
            }
        )
    return rows


def build_student_session_history(
    student_id: int,
    course_id: int | None = None,
    date_from: str = "",
    date_to: str = "",
    limit: int | None = None,
) -> list[dict]:
    """
    Build complete session-by-session Present/Absent history across a student's enrolled subjects.
    """
    enrolled_ids = [
        e.course_id for e in Enrollment.query.filter_by(student_id=student_id).all()
    ]
    if not enrolled_ids:
        return []

    sess_query = AttendanceSession.query.filter(AttendanceSession.course_id.in_(enrolled_ids))
    if course_id:
        sess_query = sess_query.filter(AttendanceSession.course_id == course_id)
    if date_from:
        bounds = pkt_date_to_utc_range(date_from)
        if bounds:
            sess_query = sess_query.filter(AttendanceSession.starts_at >= bounds[0])
    if date_to:
        bounds = pkt_date_to_utc_range(date_to)
        if bounds:
            sess_query = sess_query.filter(AttendanceSession.starts_at < bounds[1])

    sess_query = sess_query.order_by(AttendanceSession.starts_at.desc())
    if limit is not None:
        sess_query = sess_query.limit(limit)

    sessions = sess_query.all()
    if not sessions:
        return []

    session_ids = [s.id for s in sessions]
    records_by_session = {
        r.session_id: r
        for r in AttendanceRecord.query.filter(
            AttendanceRecord.student_id == student_id,
            AttendanceRecord.session_id.in_(session_ids),
        ).all()
    }

    history: list[dict] = []
    for s in sessions:
        rec = records_by_session.get(s.id)
        if rec is not None:
            status = "present"
            timestamp = rec.marked_at
        elif s.is_open:
            status = "open"
            timestamp = s.starts_at
        else:
            status = "absent"
            timestamp = s.starts_at

        history.append(
            {
                "session": s,
                "course": s.course,
                "record": rec,
                "status": status,
                "timestamp": timestamp,
            }
        )
    return history


def build_course_live_overview(courses: list[Course]) -> list[dict]:
    """Return subject-level overview including current active/paused session and average turnout."""
    now = utc_now()
    overview: list[dict] = []
    for course in courses:
        total_sessions = AttendanceSession.query.filter_by(course_id=course.id).count()
        enrolled_count = course.student_count
        present_total = (
            AttendanceRecord.query.join(AttendanceSession)
            .filter(
                AttendanceSession.course_id == course.id,
                AttendanceRecord.status == "present",
            )
            .count()
        )
        possible_marks = total_sessions * enrolled_count
        avg_pct = round((present_total / possible_marks) * 100, 1) if possible_marks > 0 else 0.0

        current_session = (
            AttendanceSession.query.filter(
                AttendanceSession.course_id == course.id,
                AttendanceSession.status == "active",
                AttendanceSession.expires_at >= now,
            )
            .order_by(AttendanceSession.starts_at.desc())
            .first()
        )
        overview.append(
            {
                "course": course,
                "total_sessions": total_sessions,
                "enrolled_count": enrolled_count,
                "present_total": present_total,
                "avg_percentage": avg_pct,
                "current_session": current_session,
            }
        )
    return overview
