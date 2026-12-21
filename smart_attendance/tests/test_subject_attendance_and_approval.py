"""
Automated tests for:
  1. Teacher Approval Attendance (Start paused, Allow, Stop/Pause, Close, cross-teacher 403)
  2. Separate Subject-Wise Attendance (AI, ML, CV, DB) & Subject Selection validation
  3. Subject-Wise Reports (Total, Present, Absent, Percentage) for Admin, Teacher, and Student
  4. Student Dashboard & My Attendance Present/Absent history
"""

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app
from app.extensions import db
from app.models import (
    AttendanceAuditLog,
    AttendanceRecord,
    AttendanceSession,
    CampusSettings,
    Course,
    User,
    utc_now,
)
from app.seed import seed_initial_data
from app.services.rate_limit import login_rate_limiter
from config import TestingConfig
from tests.test_face_module import load_fixture_data_url


class SubjectAttendanceAndApprovalTests(unittest.TestCase):
    def setUp(self):
        login_rate_limiter.clear_all()
        self.tmp_face_dir = tempfile.TemporaryDirectory()

        class LocalTestConfig(TestingConfig):
            FACE_DATA_DIR = self.tmp_face_dir.name

        self.app = create_app(LocalTestConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        seed_initial_data(self.app.config, include_demo_data=True)
        self.client = self.app.test_client()

    def tearDown(self):
        login_rate_limiter.clear_all()
        db.session.remove()
        db.drop_all()
        self.ctx.pop()
        self.tmp_face_dir.cleanup()

    def login(self, email: str, password: str):
        return self.client.post(
            "/login",
            data={"identifier": email, "password": password},
            follow_redirects=True,
        )

    def logout(self):
        return self.client.post("/logout", follow_redirects=True)

    # 1. Teacher Approval Attendance lifecycle (Paused -> Allowed -> Stopped -> Closed)
    def test_teacher_approval_allow_stop_close_lifecycle(self):
        cs401 = Course.query.filter_by(course_code="CS-401").first()
        assert cs401 is not None

        # Teacher starts session in PAUSED mode (allow_immediately=0)
        self.login("ayesha.khan@university.edu", "Teacher@123")
        create_res = self.client.post(
            "/teacher/sessions/create",
            data={
                "course_id": str(cs401.id),
                "title": "AI Approval Test",
                "duration_minutes": "15",
                "allow_immediately": "0",
            },
            follow_redirects=True,
        )
        self.assertEqual(create_res.status_code, 200)
        sess = AttendanceSession.query.filter_by(title="AI Approval Test").first()
        assert sess is not None
        self.assertFalse(sess.is_allowed)
        self.assertFalse(sess.is_open)
        self.assertEqual(sess.effective_status, "paused")
        self.logout()

        # Unauthorized teacher (Prof. Bilal) cannot allow or stop Dr. Ayesha's session
        self.login("bilal.ahmed@university.edu", "Teacher@123")
        self.assertEqual(self.client.post(f"/teacher/sessions/{sess.id}/allow").status_code, 403)
        self.assertEqual(self.client.post(f"/teacher/sessions/{sess.id}/stop").status_code, 403)
        self.logout()

        # Student sees paused status and CANNOT mark attendance before teacher allows
        self.login("ali.raza@student.edu", "Student@123")
        st_paused = self.client.get(f"/attendance/subject-status/{cs401.id}").get_json()
        self.assertFalse(st_paused["allowed"])
        self.assertEqual(st_paused["status"], "paused")

        val_paused = self.client.post(
            "/attendance/validate-code",
            json={"course_id": cs401.id, "session_code": sess.session_code},
        )
        self.assertEqual(val_paused.status_code, 400)
        self.assertIn("not allowed", val_paused.get_json()["message"].lower())

        sub_paused = self.client.post(
            "/attendance/submit",
            json={"course_id": cs401.id, "session_code": sess.session_code},
        )
        self.assertEqual(sub_paused.status_code, 400)
        self.assertIn("not allowed", sub_paused.get_json()["message"].lower())

        audit = AttendanceAuditLog.query.filter_by(rejection_category="teacher_not_allowed").first()
        assert audit is not None
        self.logout()

        # Teacher clicks Allow Attendance -> status becomes active/open
        self.login("ayesha.khan@university.edu", "Teacher@123")
        allow_res = self.client.post(
            f"/teacher/sessions/{sess.id}/allow", follow_redirects=True
        )
        self.assertEqual(allow_res.status_code, 200)
        db.session.refresh(sess)
        self.assertTrue(sess.is_allowed)
        self.assertTrue(sess.is_open)
        self.assertEqual(sess.effective_status, "active")

        # Teacher clicks Stop/Pause -> students blocked again
        self.client.post(f"/teacher/sessions/{sess.id}/stop", follow_redirects=True)
        db.session.refresh(sess)
        self.assertFalse(sess.is_allowed)
        self.assertFalse(sess.is_open)

        # Teacher closes session permanently
        self.client.post(f"/teacher/sessions/{sess.id}/close", follow_redirects=True)
        db.session.refresh(sess)
        self.assertEqual(sess.status, "closed")
        self.assertFalse(sess.is_allowed)

    # 2. Subject selection & separate subject-wise attendance recording
    def test_subject_selection_mismatch_and_separate_subject_records(self):
        campus = CampusSettings.get_current(self.app.config)
        campus.latitude = 33.6844
        campus.longitude = 73.0479
        campus.radius_meters = 300.0
        db.session.commit()

        ai_course = Course.query.filter_by(course_code="CS-401").first()
        ml_course = Course.query.filter_by(course_code="CS-410").first()
        assert ai_course is not None and ml_course is not None

        now = utc_now()
        ai_sess = AttendanceSession(
            course_id=ai_course.id,
            teacher_id=ai_course.teacher_id,
            title="AI Lecture 1",
            session_code="AI-SUBJ01",
            starts_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(minutes=15),
            status="active",
            is_allowed=True,
        )
        ml_sess = AttendanceSession(
            course_id=ml_course.id,
            teacher_id=ml_course.teacher_id,
            title="ML Lecture 1",
            session_code="ML-SUBJ01",
            starts_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(minutes=15),
            status="active",
            is_allowed=True,
        )
        db.session.add_all([ai_sess, ml_sess])
        db.session.commit()

        # Student enrolls face
        self.login("ali.raza@student.edu", "Student@123")
        img_a = load_fixture_data_url("student_a.png")
        img_live = load_fixture_data_url("student_a.png", brightness=1.05, crop_margin=0.04)
        self.assertEqual(
            self.client.post(
                "/student/enroll-face", json={"consent": True, "images": [img_a]}
            ).status_code,
            200,
        )

        # Selecting ML subject while submitting AI code -> rejected with Subject Mismatch
        mismatch = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ml_course.id,
                "session_code": "AI-SUBJ01",
                "face_image": img_live,
                "latitude": 33.6844,
                "longitude": 73.0479,
            },
        )
        self.assertEqual(mismatch.status_code, 400)
        self.assertIn("subject mismatch", mismatch.get_json()["message"].lower())
        self.assertIsNotNone(
            AttendanceAuditLog.query.filter_by(rejection_category="subject_mismatch").first()
        )

        # Selecting AI subject with AI code -> succeeds ONLY for AI
        ok_ai = self.client.post(
            "/attendance/submit",
            json={
                "course_id": ai_course.id,
                "session_code": "AI-SUBJ01",
                "face_image": img_live,
                "latitude": 33.6844,
                "longitude": 73.0479,
            },
        )
        self.assertEqual(ok_ai.status_code, 201)

        ali = User.query.filter_by(email="ali.raza@student.edu").first()
        assert ali is not None
        ai_count = (
            AttendanceRecord.query.join(AttendanceSession)
            .filter(AttendanceSession.course_id == ai_course.id, AttendanceRecord.student_id == ali.id)
            .count()
        )
        ml_count = (
            AttendanceRecord.query.join(AttendanceSession)
            .filter(AttendanceSession.course_id == ml_course.id, AttendanceRecord.student_id == ali.id)
            .count()
        )
        self.assertEqual(ai_count, 1)
        self.assertEqual(ml_count, 0)

    # 3. Subject-wise reports (Total, Present, Absent, Percentage) across Admin, Teacher, Student
    def test_subject_wise_reports_and_csv_exports(self):
        ai_course = Course.query.filter_by(course_code="CS-401").first()
        ml_course = Course.query.filter_by(course_code="CS-410").first()
        cv_course = Course.query.filter_by(course_code="CS-420").first()
        ali = User.query.filter_by(email="ali.raza@student.edu").first()
        assert ai_course is not None and ml_course is not None and cv_course is not None and ali is not None

        now = utc_now()
        # 2 closed AI sessions (Ali present in 1, absent in 1 -> 50.0%)
        ai_s1 = AttendanceSession(
            course_id=ai_course.id,
            teacher_id=ai_course.teacher_id,
            title="AI Class 1",
            session_code="RPT-AI1",
            starts_at=now - timedelta(days=2),
            expires_at=now - timedelta(days=2) + timedelta(minutes=15),
            status="closed",
            is_allowed=False,
        )
        ai_s2 = AttendanceSession(
            course_id=ai_course.id,
            teacher_id=ai_course.teacher_id,
            title="AI Class 2",
            session_code="RPT-AI2",
            starts_at=now - timedelta(days=1),
            expires_at=now - timedelta(days=1) + timedelta(minutes=15),
            status="closed",
            is_allowed=False,
        )
        # 1 closed ML session (Ali absent -> 0.0%)
        ml_s1 = AttendanceSession(
            course_id=ml_course.id,
            teacher_id=ml_course.teacher_id,
            title="ML Class 1",
            session_code="RPT-ML1",
            starts_at=now - timedelta(days=1),
            expires_at=now - timedelta(days=1) + timedelta(minutes=15),
            status="closed",
            is_allowed=False,
        )
        db.session.add_all([ai_s1, ai_s2, ml_s1])
        db.session.flush()
        db.session.add(
            AttendanceRecord(
                session_id=ai_s1.id,
                student_id=ali.id,
                marked_at=now - timedelta(days=2),
                status="present",
                verification_result="Verified",
            )
        )
        db.session.commit()

        # Student dashboard & My Attendance show Present + Absent history and 50.0% / 0.0%
        self.login("ali.raza@student.edu", "Student@123")
        s_dash = self.client.get("/student/dashboard").data.decode("utf-8")
        self.assertIn("CS-401", s_dash)
        self.assertIn("CS-410", s_dash)
        self.assertIn("50.0%", s_dash)
        self.assertIn("Present", s_dash)
        self.assertIn("Absent", s_dash)

        s_csv = self.client.get("/student/my-attendance/subject-summary/export").data.decode("utf-8")
        self.assertIn("CS-401,Artificial Intelligence,2,1,1,50.0", s_csv)
        self.assertIn("CS-410,Machine Learning,1,0,1,0.0", s_csv)
        self.logout()

        # Teacher (Dr. Ayesha) sees AI & ML summaries, NOT Prof. Bilal's CV subject
        self.login("ayesha.khan@university.edu", "Teacher@123")
        t_dash = self.client.get("/teacher/dashboard").data.decode("utf-8")
        self.assertIn("CS-401", t_dash)
        self.assertIn("CS-410", t_dash)
        self.assertNotIn("CS-420", t_dash)

        t_csv = self.client.get("/teacher/reports/subject-summary/export").data.decode("utf-8")
        self.assertIn("CS-401,Artificial Intelligence,CS-2022-001,Ali Raza,2,1,1,50.0", t_csv)
        self.assertNotIn("CS-420", t_csv)
        self.logout()

        # Admin sees ALL subjects including AI, ML, and CV
        self.login("admin@university.edu", "Admin@123")
        a_dash = self.client.get("/admin/dashboard").data.decode("utf-8")
        self.assertIn("Machine Learning", a_dash)
        self.assertIn("Computer Vision", a_dash)

        a_csv = self.client.get("/admin/reports/subject-summary/export").data.decode("utf-8")
        self.assertIn("CS-401,Artificial Intelligence,Dr. Ayesha Khan,CS-2022-001,Ali Raza,2,1,1,50.0", a_csv)
        self.assertIn("CS-410,Machine Learning,Dr. Ayesha Khan,CS-2022-001,Ali Raza,1,0,1,0.0", a_csv)
        self.assertIn("CS-420,Computer Vision", a_csv)


if __name__ == "__main__":
    unittest.main()
