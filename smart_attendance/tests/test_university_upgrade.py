"""End-to-end automated tests for the University Smart Attendance Management System upgrade:
- Admin dynamic academic management (Departments, Semesters, Sections, Classrooms, Schedules)
- Student self-registration, eligible-only subject self-enrollment, and cross-group 403 blocking
- Anti-proxy multi-layer verification:
    * Dynamic rotating QR tokens (valid accepted, expired/revoked screenshot rejected & flagged suspicious)
    * Classroom-level 15m GPS geofencing & poor GPS accuracy rejection
    * Server-side PKT attendance time window enforcement
    * Impossible-travel detection & suspicious attempt flagging
    * Per-student submission rate limiting (429)
- Teacher schedules/roster, manual attendance correction with mandatory reason + audit log, Excel & PDF exports
- Admin attendance correction with audit log, low-attendance alerts, grouped analytics, Excel & PDF exports
"""

import io
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app
from app.extensions import db
from app.models import (
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    CampusSettings,
    Classroom,
    ClassSchedule,
    Course,
    Department,
    DynamicQRToken,
    Enrollment,
    Section,
    Semester,
    StudentRegistry,
    User,
    utc_now,
)
from app.seed import seed_initial_data
from app.services.anti_proxy_service import attendance_rate_limiter
from app.services.qr_service import issue_dynamic_qr_token
from app.services.rate_limit import login_rate_limiter
from config import TestingConfig


class UniversityUpgradeTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_face_dir = tempfile.mkdtemp(prefix="smart_att_upgrade_")
        login_rate_limiter.clear_all()
        attendance_rate_limiter.clear_all()

        class LocalTestConfig(TestingConfig):
            FACE_DATA_DIR = self.temp_face_dir

        self.app = create_app(LocalTestConfig)
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        seed_initial_data(self.app.config)

        # Disable face check for GPS/QR/anti-proxy workflow tests (real face tests live in test_app.py)
        campus = CampusSettings.get_current(self.app.config)
        campus.face_verification_enabled = False
        campus.geofence_enabled = True
        campus.latitude = 31.520400
        campus.longitude = 74.358700
        campus.radius_meters = 250.0
        db.session.commit()

    def tearDown(self):
        login_rate_limiter.clear_all()
        attendance_rate_limiter.clear_all()
        db.session.remove()
        db.drop_all()
        self.ctx.pop()
        shutil.rmtree(self.temp_face_dir, ignore_errors=True)

    def _login(self, identifier: str, password: str):
        return self.client.post(
            "/login",
            data={"identifier": identifier, "password": password},
            follow_redirects=True,
        )

    def _logout(self):
        return self.client.post("/logout", follow_redirects=True)

    # ------------------------------------------------------------------
    # 1. Admin Dynamic Academic Hierarchy, Classrooms & Schedules
    # ------------------------------------------------------------------
    def test_admin_dynamic_academics_classrooms_and_schedules(self):
        self._login("admin@university.edu", "Admin@123")

        # Create Department, Semester, Section dynamically
        res = self.client.post(
            "/admin/academics/departments/add",
            data={"code": "DS", "name": "Data Science"},
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        dept = Department.query.filter_by(code="DS").first()
        self.assertIsNotNone(dept)

        res = self.client.post(
            "/admin/academics/semesters/add",
            data={"number": "9", "name": "9th Semester"},
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        sem = Semester.query.filter_by(number=9).first()
        self.assertIsNotNone(sem)

        res = self.client.post(
            "/admin/academics/sections/add",
            data={"name": "D"},
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        sec = Section.query.filter_by(name="D").first()
        self.assertIsNotNone(sec)

        # Create Classroom with 15m GPS radius and max GPS accuracy 30m
        res = self.client.post(
            "/admin/classrooms/add",
            data={
                "name": "Lab AI-301",
                "building": "Innovation Block",
                "latitude": "31.521000",
                "longitude": "74.359000",
                "radius_meters": "15",
                "max_accuracy_meters": "30",
                "ble_beacon_uuid": "FDA50693-A4E2-4FB1-AFCF-C6EB07647825",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        room = Classroom.query.filter_by(name="Lab AI-301").first()
        self.assertIsNotNone(room)
        assert room is not None
        self.assertEqual(room.radius_meters, 15.0)
        self.assertEqual(room.max_accuracy_meters, 30.0)
        self.assertTrue(room.has_gps)

        # Create Subject bound to DS / 9th Semester / Section D / Lab AI-301
        teacher = User.query.filter_by(email="ayesha.khan@university.edu").first()
        assert teacher is not None and dept is not None and sem is not None and sec is not None
        res = self.client.post(
            "/admin/courses/add",
            data={
                "course_code": "DS-901",
                "course_name": "Deep Learning Systems",
                "department_id": str(dept.id),
                "semester_id": str(sem.id),
                "section_id": str(sec.id),
                "classroom_id": str(room.id),
                "teacher_id": str(teacher.id),
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        course = Course.query.filter_by(course_code="DS-901").first()
        self.assertIsNotNone(course)
        assert course is not None
        self.assertEqual(course.classroom_id, room.id)

        # Add Class Schedule with PKT attendance window
        res = self.client.post(
            f"/admin/courses/{course.id}/schedules/add",
            data={
                "day_of_week": "0",
                "start_time": "08:30",
                "end_time": "10:00",
                "attendance_open_time": "09:00",
                "attendance_close_time": "09:10",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        sched = ClassSchedule.query.filter_by(course_id=course.id).first()
        self.assertIsNotNone(sched)
        assert sched is not None
        self.assertEqual(sched.attendance_open_time, "09:00")
        self.assertEqual(sched.attendance_close_time, "09:10")

    # ------------------------------------------------------------------
    # 2. Student Registration & Eligible-Only Subject Self-Enrollment
    # ------------------------------------------------------------------
    def test_student_registration_and_eligible_subject_enrollment_boundary(self):
        cs_dept = Department.query.filter_by(code="CS").first()
        se_dept = Department.query.filter_by(code="SE").first()
        sem7 = Semester.query.filter_by(number=7).first()
        sec_a = Section.query.filter_by(name="A").first()
        sec_b = Section.query.filter_by(name="B").first()
        assert cs_dept and se_dept and sem7 and sec_a and sec_b

        # Create a subject in SE / Sem 7 / Sec B (ineligible for CS / Sem 7 / Sec A)
        other_course = Course(
            course_code="SE-777",
            course_name="Software Architecture B",
            department_id=se_dept.id,
            semester_id=sem7.id,
            section_id=sec_b.id,
        )
        db.session.add(other_course)
        db.session.commit()

        # Step 1: Send 6-digit email verification code for Bilal
        otp_res = self.client.post(
            "/send-verification-code",
            json={
                "email": "bilal.tariq@university.edu",
                "full_name": "Bilal Tariq",
                "student_roll_no": "CS-2022-099",
            },
        )
        self.assertEqual(otp_res.status_code, 200)
        otp_json = otp_res.get_json()
        self.assertTrue(otp_json["success"])
        dev_code = otp_json["dev_code"]
        self.assertEqual(len(dev_code), 6)

        # Register a new CS / 7th Semester / Section A student with verified email code
        res = self.client.post(
            "/register",
            data={
                "full_name": "Bilal Tariq",
                "student_roll_no": "CS-2022-099",
                "email": "bilal.tariq@university.edu",
                "verification_code": dev_code,
                "academic_session": "2022-2026",
                "department_id": str(cs_dept.id),
                "semester_id": str(sem7.id),
                "section_id": str(sec_a.id),
                "password": "StrongPass@99",
                "confirm_password": "StrongPass@99",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        # Should see CS-401 (eligible), should NOT see SE-777 (ineligible)
        self.assertIn("CS-401", body)
        self.assertNotIn("SE-777", body)

        ai_course = Course.query.filter_by(course_code="CS-401").first()
        assert ai_course is not None

        # Self-enroll in eligible CS-401 -> allowed
        res = self.client.post(
            f"/student/subjects/{ai_course.id}/enroll", follow_redirects=True
        )
        self.assertEqual(res.status_code, 200)
        student = User.query.filter_by(email="bilal.tariq@university.edu").first()
        assert student is not None
        self.assertIsNotNone(
            Enrollment.query.filter_by(student_id=student.id, course_id=ai_course.id).first()
        )

        # Direct POST trying to enroll in SE-777 (other dept/section) -> 403 Forbidden!
        res = self.client.post(f"/student/subjects/{other_course.id}/enroll")
        self.assertEqual(res.status_code, 403)
        self.assertIsNone(
            Enrollment.query.filter_by(student_id=student.id, course_id=other_course.id).first()
        )

        # Student dashboard renders upcoming schedules & academic profile
        dash = self.client.get("/student/dashboard")
        self.assertEqual(dash.status_code, 200)
        dash_text = dash.get_data(as_text=True)
        self.assertIn("Upcoming Class Schedules", dash_text)
        self.assertIn("CS-401", dash_text)

    # ------------------------------------------------------------------
    # 3. Anti-Proxy Verification: Rotating QR, Classroom 15m GPS, Accuracy,
    #    Server-Side PKT Time Window, Impossible Travel & Rate Limiting
    # ------------------------------------------------------------------
    def test_anti_proxy_rotating_qr_classroom_gps_accuracy_window_and_travel(self):
        # Assign classroom with strict 15m radius and 30m max GPS accuracy to CS-401
        room = Classroom(
            name="Room C-101",
            building="CS Block",
            latitude=31.522000,
            longitude=74.360000,
            radius_meters=15.0,
            max_accuracy_meters=30.0,
        )
        db.session.add(room)
        db.session.flush()

        ai_course = Course.query.filter_by(course_code="CS-401").first()
        teacher = User.query.filter_by(email="ayesha.khan@university.edu").first()
        student = User.query.filter_by(email="ali.raza@student.edu").first()
        assert ai_course and teacher and student
        ai_course.classroom_id = room.id
        db.session.commit()

        # Teacher starts session via portal and fetches rotating QR token
        self._login("ayesha.khan@university.edu", "Teacher@123")
        res = self.client.post(
            "/teacher/sessions/create",
            data={
                "course_id": str(ai_course.id),
                "title": "Anti-Proxy Lecture",
                "duration_minutes": "15",
                "classroom_id": str(room.id),
                "qr_rotation_seconds": "25",
                "allow_immediately": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        att_session = (
            AttendanceSession.query.filter_by(course_id=ai_course.id, title="Anti-Proxy Lecture")
            .order_by(AttendanceSession.id.desc())
            .first()
        )
        assert att_session is not None

        # Fetch active dynamic QR token JSON
        qr_res = self.client.get(f"/teacher/sessions/{att_session.id}/qr-token")
        self.assertEqual(qr_res.status_code, 200)
        qr_data = qr_res.get_json()
        self.assertTrue(qr_data["active"])
        first_token = qr_data["token"]
        self.assertTrue(first_token.startswith(f"DQR-{att_session.id}-"))

        # Force-rotate QR token (old token becomes revoked -> simulates shared screenshot!)
        qr_res2 = self.client.get(f"/teacher/sessions/{att_session.id}/qr-token?force=1")
        qr_data2 = qr_res2.get_json()
        second_token = qr_data2["token"]
        self.assertNotEqual(first_token, second_token)

        self._logout()
        self._login("ali.raza@student.edu", "Student@123")

        # (A) Reusing old screenshot token is rejected as qr_revoked & flagged suspicious
        r_old = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ai_course.id,
                "session_code": first_token,
                "latitude": 31.522000,
                "longitude": 74.360000,
                "gps_accuracy": 10.0,
            },
        )
        self.assertEqual(r_old.status_code, 400)
        self.assertFalse(r_old.get_json()["success"])
        revoked_log = (
            AttendanceAuditLog.query.filter_by(
                student_id=student.id, rejection_category="qr_revoked"
            )
            .order_by(AttendanceAuditLog.id.desc())
            .first()
        )
        self.assertIsNotNone(revoked_log)
        assert revoked_log is not None
        self.assertTrue(revoked_log.is_suspicious)

        # (B) Expired dynamic token is rejected as qr_expired_token & flagged suspicious
        exp_tok = DynamicQRToken(
            session_id=att_session.id,
            token=f"DQR-{att_session.id}-EXPIRED9999",
            issued_at=utc_now() - timedelta(seconds=90),
            expires_at=utc_now() - timedelta(seconds=60),
            is_revoked=False,
        )
        db.session.add(exp_tok)
        db.session.commit()
        r_exp = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ai_course.id,
                "session_code": exp_tok.token,
                "latitude": 31.522000,
                "longitude": 74.360000,
                "gps_accuracy": 10.0,
            },
        )
        self.assertEqual(r_exp.status_code, 400)
        self.assertIsNotNone(
            AttendanceAuditLog.query.filter_by(
                student_id=student.id, rejection_category="qr_expired_token", is_suspicious=True
            ).first()
        )

        # (C) Poor GPS accuracy (> 30m) is rejected as poor_gps_accuracy
        r_acc = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ai_course.id,
                "session_code": second_token,
                "latitude": 31.522000,
                "longitude": 74.360000,
                "gps_accuracy": 85.0,
            },
        )
        self.assertEqual(r_acc.status_code, 400)
        self.assertIsNotNone(
            AttendanceAuditLog.query.filter_by(
                student_id=student.id, rejection_category="poor_gps_accuracy"
            ).first()
        )

        # (D) Outside classroom 15m radius (~50m away) is rejected even though inside 250m campus!
        r_out = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ai_course.id,
                "session_code": second_token,
                "latitude": 31.522500,  # ~55m north of Room C-101
                "longitude": 74.360000,
                "gps_accuracy": 10.0,
            },
        )
        self.assertEqual(r_out.status_code, 400)
        self.assertIn("Room C-101", r_out.get_json()["message"])

        # (E) Server-side PKT time window: session opening in the future is rejected
        att_session.attendance_opens_at = utc_now() + timedelta(minutes=10)
        db.session.commit()
        r_early = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ai_course.id,
                "session_code": second_token,
                "latitude": 31.522000,
                "longitude": 74.360000,
                "gps_accuracy": 10.0,
            },
        )
        self.assertEqual(r_early.status_code, 400)
        self.assertIsNotNone(
            AttendanceAuditLog.query.filter_by(
                student_id=student.id, rejection_category="outside_time_window"
            ).first()
        )

        # Restore open window -> valid dynamic QR + inside 15m classroom + good accuracy PASSES!
        att_session.attendance_opens_at = utc_now() - timedelta(minutes=1)
        db.session.commit()
        fresh_tok = issue_dynamic_qr_token(att_session, force_new=True)
        r_ok = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ai_course.id,
                "session_code": fresh_tok.token,
                "latitude": 31.522020,  # ~2.2m from Room C-101
                "longitude": 74.360000,
                "gps_accuracy": 8.0,
            },
            headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/126.0"},
        )
        self.assertEqual(r_ok.status_code, 201)
        ok_json = r_ok.get_json()
        self.assertTrue(ok_json["success"])

        rec = AttendanceRecord.query.filter_by(
            session_id=att_session.id, student_id=student.id
        ).first()
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.qr_token_used, fresh_tok.token)
        self.assertEqual(rec.gps_accuracy_meters, 8.0)
        self.assertIn("Android", rec.device_info or "")

        # (F) Impossible travel: 2 seconds later, student submits from 10km away in another course!
        other_course = Course.query.filter_by(course_code="CS-410").first()
        assert other_course is not None
        if not Enrollment.query.filter_by(student_id=student.id, course_id=other_course.id).first():
            db.session.add(Enrollment(student_id=student.id, course_id=other_course.id))
            db.session.commit()
        far_room = Classroom(
            name="Remote Hall",
            latitude=31.612000,  # ~10 km north
            longitude=74.360000,
            radius_meters=50.0,
            max_accuracy_meters=50.0,
        )
        db.session.add(far_room)
        db.session.flush()
        sess2 = AttendanceSession(
            course_id=other_course.id,
            teacher_id=teacher.id,
            classroom_id=far_room.id,
            title="Far Session",
            session_code="ATT-FAR999",
            starts_at=utc_now(),
            expires_at=utc_now() + timedelta(minutes=15),
            status="active",
            is_allowed=True,
        )
        db.session.add(sess2)
        db.session.commit()
        tok2 = issue_dynamic_qr_token(sess2, force_new=True)
        r_travel = self.client.post(
            "/attendance/submit",
            json={
                "course_id": other_course.id,
                "session_code": tok2.token,
                "latitude": 31.612000,
                "longitude": 74.360000,
                "gps_accuracy": 10.0,
            },
        )
        self.assertEqual(r_travel.status_code, 400)
        self.assertIn("Suspicious", r_travel.get_json()["message"])
        self.assertIsNotNone(
            AttendanceAuditLog.query.filter_by(
                student_id=student.id, rejection_category="impossible_travel", is_suspicious=True
            ).first()
        )

    def test_attendance_submission_rate_limiting(self):
        self.app.config["ATTENDANCE_RATE_LIMIT_ENABLED"] = True
        self.app.config["ATTENDANCE_RATE_LIMIT_MAX"] = 2
        self._login("ali.raza@student.edu", "Student@123")

        for _ in range(2):
            r = self.client.post("/attendance/submit", json={"session_code": "ATT-NOPE11"})
            self.assertEqual(r.status_code, 404)

        # 3rd attempt within window triggers 429 rate limit
        r3 = self.client.post("/attendance/submit", json={"session_code": "ATT-NOPE11"})
        self.assertEqual(r3.status_code, 429)
        self.assertFalse(r3.get_json()["success"])

    # ------------------------------------------------------------------
    # 4. Teacher Corrections, Schedules, Exports & Admin Corrections / Exports
    # ------------------------------------------------------------------
    def test_teacher_and_admin_corrections_schedules_and_excel_pdf_exports(self):
        ai_course = Course.query.filter_by(course_code="CS-401").first()
        teacher = User.query.filter_by(email="ayesha.khan@university.edu").first()
        student = User.query.filter_by(email="ali.raza@student.edu").first()
        assert ai_course and teacher and student

        att_session = AttendanceSession(
            course_id=ai_course.id,
            teacher_id=teacher.id,
            title="Correction Lecture",
            session_code="ATT-CORR01",
            starts_at=utc_now(),
            expires_at=utc_now() + timedelta(minutes=15),
            status="active",
            is_allowed=True,
        )
        db.session.add(att_session)
        db.session.commit()

        # Teacher views schedules & rosters and manually corrects attendance with mandatory reason
        self._login("ayesha.khan@university.edu", "Teacher@123")
        sch_res = self.client.get("/teacher/schedules")
        self.assertEqual(sch_res.status_code, 200)
        self.assertIn("CS-401", sch_res.get_data(as_text=True))

        corr_res = self.client.post(
            f"/teacher/sessions/{att_session.id}/correct",
            data={
                "student_id": str(student.id),
                "status": "present",
                "reason": "Student present in class; camera hardware issue verified.",
            },
            follow_redirects=True,
        )
        self.assertEqual(corr_res.status_code, 200)
        rec = AttendanceRecord.query.filter_by(
            session_id=att_session.id, student_id=student.id
        ).first()
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.status, "present")
        self.assertIsNotNone(
            AttendanceAuditLog.query.filter_by(
                event_type="teacher_correction", student_id=student.id
            ).first()
        )

        # Teacher Excel & PDF exports produce valid binary files
        t_xlsx = self.client.get("/teacher/reports/export/excel")
        self.assertEqual(t_xlsx.status_code, 200)
        self.assertTrue(t_xlsx.data.startswith(b"PK"))

        t_pdf = self.client.get("/teacher/reports/export/pdf")
        self.assertEqual(t_pdf.status_code, 200)
        self.assertTrue(t_pdf.data.startswith(b"%PDF"))

        # Admin edits the attendance record (present -> late) with audit log + exports Excel/PDF
        self._logout()
        self._login("admin@university.edu", "Admin@123")

        admin_corr = self.client.post(
            f"/admin/reports/{rec.id}/edit",
            data={"status": "late", "reason": "Arrived 15 minutes after lecture started."},
            follow_redirects=True,
        )
        self.assertEqual(admin_corr.status_code, 200)
        db.session.refresh(rec)
        self.assertEqual(rec.status, "late")
        self.assertIsNotNone(
            AttendanceAuditLog.query.filter_by(
                event_type="admin_correction", student_id=student.id
            ).first()
        )

        # Admin reports page with grouped analytics & alerts
        rep = self.client.get("/admin/reports")
        self.assertEqual(rep.status_code, 200)
        rep_text = rep.get_data(as_text=True)
        self.assertIn("Department-Wise", rep_text)

        a_xlsx = self.client.get("/admin/reports/export/excel")
        self.assertEqual(a_xlsx.status_code, 200)
        self.assertTrue(a_xlsx.data.startswith(b"PK"))

        a_pdf = self.client.get("/admin/reports/export/pdf")
        self.assertEqual(a_pdf.status_code, 200)
        self.assertTrue(a_pdf.data.startswith(b"%PDF"))

    # ------------------------------------------------------------------
    # 5. Password Visibility Toggles, Email OTP Flow, Admin Excel Registry
    #    (Anti-Duplicate Registration) & Proxy/IP-Rotation Session Persistence
    # ------------------------------------------------------------------
    def test_password_visibility_email_otp_excel_registry_and_session_persistence(self):
        # A) Password visibility toggle buttons present on login & register
        login_html = self.client.get("/login").get_data(as_text=True)
        self.assertIn("data-toggle-password", login_html)
        reg_html = self.client.get("/register").get_data(as_text=True)
        self.assertIn('data-toggle-password="#password"', reg_html)
        self.assertIn('data-toggle-password="#confirm_password"', reg_html)

        # B) Admin uploads an Excel (.xlsx) sheet of official university students
        self._login("admin@university.edu", "Admin@123")

        # Session stays logged in across modules even if proxy remote IP changes every click!
        for idx, path in enumerate(
            [
                "/admin/dashboard",
                "/admin/students",
                "/admin/students/registry",
                "/admin/teachers",
                "/admin/courses",
                "/admin/academics",
                "/admin/classrooms",
                "/admin/reports",
                "/change-password",
            ]
        ):
            resp = self.client.get(
                path,
                environ_base={"REMOTE_ADDR": f"10.0.0.{idx + 10}"},
                headers={"X-Forwarded-For": f"198.51.100.{idx + 20}"},
            )
            self.assertEqual(resp.status_code, 200, f"Unexpected redirect/error on {path}")
            self.assertIn("no-store", resp.headers.get("Cache-Control", ""))

        # Build an in-memory .xlsx file with 1 valid student + 1 duplicate row
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["Roll No", "Full Name", "Email", "Department", "Semester", "Section", "Academic Session"])
        ws.append(["CS-2022-501", "Hira Kamran", "hira.kamran@university.edu", "CS", 7, "A", "2022-2026"])
        ws.append(["cs-2022-501", "Hira Duplicate", "hira.kamran@university.edu", "CS", 7, "A", "2022-2026"])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        upload_res = self.client.post(
            "/admin/students/registry/upload",
            data={
                "excel_file": (buf, "official_students.xlsx"),
                "enable_enforcement": "1",
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(upload_res.status_code, 200)
        self.assertEqual(StudentRegistry.query.filter_by(roll_no="CS-2022-501").count(), 1)
        self.assertTrue(CampusSettings.get_current(self.app.config).require_student_registry)

        # Admin can download template & export registered students Excel sheet
        tpl_res = self.client.get("/admin/students/registry/template")
        self.assertEqual(tpl_res.status_code, 200)
        self.assertTrue(tpl_res.data.startswith(b"PK"))

        exp_res = self.client.get("/admin/students/export/excel")
        self.assertEqual(exp_res.status_code, 200)
        self.assertTrue(exp_res.data.startswith(b"PK"))

        self._logout()

        cs_dept = Department.query.filter_by(code="CS").first()
        sem7 = Semester.query.filter_by(number=7).first()
        sec_a = Section.query.filter_by(name="A").first()
        assert cs_dept and sem7 and sec_a

        # C) Unlisted student is blocked while strict Excel registry enforcement is ON
        unlisted_res = self.client.post(
            "/register",
            data={
                "full_name": "Unknown Person",
                "student_roll_no": "CS-9999-999",
                "email": "unknown.person@university.edu",
                "academic_session": "2022-2026",
                "department_id": str(cs_dept.id),
                "semester_id": str(sem7.id),
                "section_id": str(sec_a.id),
                "password": "StrongPass@99",
                "confirm_password": "StrongPass@99",
            },
            follow_redirects=True,
        )
        self.assertIn("not found in the official student Excel sheet", unlisted_res.get_data(as_text=True))
        self.assertIsNone(User.query.filter_by(email="unknown.person@university.edu").first())

        # D) Official student submits /register without code -> redirected to /verify-email
        reg_res = self.client.post(
            "/register",
            data={
                "full_name": "Hira Kamran",
                "student_roll_no": "CS-2022-501",
                "email": "hira.kamran@university.edu",
                "academic_session": "2022-2026",
                "department_id": str(cs_dept.id),
                "semester_id": str(sem7.id),
                "section_id": str(sec_a.id),
                "password": "StrongPass@99",
                "confirm_password": "StrongPass@99",
            },
            follow_redirects=True,
        )
        self.assertEqual(reg_res.status_code, 200)
        reg_text = reg_res.get_data(as_text=True)
        self.assertIn("Enter Verification Code", reg_text)

        hira = User.query.filter_by(email="hira.kamran@university.edu").first()
        assert hira is not None
        self.assertFalse(hira.email_verified)

        # Wrong verification code fails
        bad_verify = self.client.post(
            "/verify-email",
            data={"email": "hira.kamran@university.edu", "verification_code": "000000"},
            follow_redirects=True,
        )
        self.assertIn("Incorrect verification code", bad_verify.get_data(as_text=True))

        # Resend / read preview code from session and verify email!
        with self.client.session_transaction() as sess:
            code = sess.get("_dev_otp_preview")
        self.assertIsNotNone(code)
        good_verify = self.client.post(
            "/verify-email",
            data={"email": "hira.kamran@university.edu", "verification_code": code},
            follow_redirects=True,
        )
        self.assertEqual(good_verify.status_code, 200)
        db.session.refresh(hira)
        self.assertTrue(hira.email_verified)

        # Registry entry is now marked registered & locked
        reg_entry = StudentRegistry.query.filter_by(roll_no="CS-2022-501").first()
        assert reg_entry is not None
        self.assertTrue(reg_entry.is_registered)

        # E) Duplicate registration attempt for same student is BLOCKED!
        self._logout()
        dup_res = self.client.post(
            "/register",
            data={
                "full_name": "Hira Kamran Again",
                "student_roll_no": "cs-2022-501",
                "email": "hira.second@university.edu",
                "academic_session": "2022-2026",
                "department_id": str(cs_dept.id),
                "semester_id": str(sem7.id),
                "section_id": str(sec_a.id),
                "password": "StrongPass@99",
                "confirm_password": "StrongPass@99",
            },
            follow_redirects=True,
        )
        self.assertIn("already registered", dup_res.get_data(as_text=True))
        self.assertIsNone(User.query.filter_by(email="hira.second@university.edu").first())


if __name__ == "__main__":
    unittest.main()
