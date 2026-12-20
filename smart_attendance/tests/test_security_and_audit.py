"""
Automated tests for:
  1. Failed Attendance Verification Audit Log (invalid code, expired code, no face,
     multiple faces, face mismatch, outside campus, PKT timestamps, GPS distance, no raw images)
  2. Admin Audit Logs page & filters
  3. Teacher Manual Review & Approval (mandatory reason, audit trail, cross-course 403)
  4. Security Improvements: POST-only logout, login brute-force rate limiting,
     SQLite PRAGMA foreign_keys=ON, and zero exposed demo passwords on login page
"""

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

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
from tests.test_face_module import (
    load_fixture_data_url,
    make_no_face_data_url,
    make_two_faces_data_url,
)


class SecurityAndAuditTests(unittest.TestCase):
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

    # 1. Failed verification audit log & Admin audit logs page
    def test_failed_attempts_audit_log_and_admin_filters(self):
        # Configure campus coordinates & create active + expired CS-401 sessions
        campus = CampusSettings.get_current(self.app.config)
        campus.latitude = 33.6844
        campus.longitude = 73.0479
        campus.radius_meters = 250.0
        db.session.commit()

        cs401 = Course.query.filter_by(course_code="CS-401").first()
        assert cs401 is not None
        now = utc_now()
        active_sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="Audit Active Session",
            session_code="AUD-OPEN1",
            starts_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(minutes=15),
            status="active",
        )
        expired_sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="Audit Expired Session",
            session_code="AUD-EXP01",
            starts_at=now - timedelta(hours=2),
            expires_at=now - timedelta(hours=1),
            status="active",
        )
        db.session.add_all([active_sess, expired_sess])
        db.session.commit()

        # Student Ali enrolls face
        self.login("ali.raza@student.edu", "Student@123")
        img_a = load_fixture_data_url("student_a.png")
        img_a_live = load_fixture_data_url("student_a.png", brightness=1.06, crop_margin=0.04)
        img_b = load_fixture_data_url("student_b.png")
        img_no_face = make_no_face_data_url()
        img_two_faces = make_two_faces_data_url()

        enr = self.client.post("/student/enroll-face", json={"consent": True, "images": [img_a]})
        self.assertEqual(enr.status_code, 200)

        # Trigger all 6 required rejection categories
        # 1) Invalid code
        self.client.post(
            "/attendance/submit",
            json={"session_code": "BAD-CODE", "latitude": 33.6844, "longitude": 73.0479},
        )
        # 2) Expired QR/code
        self.client.post(
            "/attendance/submit",
            json={"session_code": "AUD-EXP01", "latitude": 33.6844, "longitude": 73.0479},
        )
        # 3) No face detected
        self.client.post(
            "/attendance/submit",
            json={
                "session_code": "AUD-OPEN1",
                "face_image": img_no_face,
                "latitude": 33.6844,
                "longitude": 73.0479,
            },
        )
        # 4) Multiple faces
        self.client.post(
            "/attendance/submit",
            json={
                "session_code": "AUD-OPEN1",
                "face_image": img_two_faces,
                "latitude": 33.6844,
                "longitude": 73.0479,
            },
        )
        # 5) Face mismatch
        self.client.post(
            "/attendance/submit",
            json={
                "session_code": "AUD-OPEN1",
                "face_image": img_b,
                "latitude": 33.6844,
                "longitude": 73.0479,
            },
        )
        # 6) Outside campus
        self.client.post(
            "/attendance/submit",
            json={
                "session_code": "AUD-OPEN1",
                "face_image": img_a_live,
                "latitude": 33.7000,  # ~1.7 km away
                "longitude": 73.0479,
            },
        )
        self.logout()

        logs = AttendanceAuditLog.query.all()
        categories = {log.rejection_category for log in logs}
        for expected in (
            "invalid_code",
            "expired_code",
            "no_face",
            "multiple_faces",
            "face_mismatch",
            "outside_campus",
        ):
            self.assertIn(expected, categories, f"Missing audit log category: {expected}")

        # Verify outside_campus recorded actual GPS distance and NO raw image data is stored
        outside_log = AttendanceAuditLog.query.filter_by(rejection_category="outside_campus").first()
        assert outside_log is not None and outside_log.distance_meters is not None
        self.assertGreater(outside_log.distance_meters, 1000.0)
        for log in logs:
            self.assertNotIn("data:image", log.reason)

        # Verify Admin Audit Logs page renders PKT timestamps and filters cleanly
        self.login("admin@university.edu", "Admin@123")
        audit_res = self.client.get("/admin/audit-logs")
        self.assertEqual(audit_res.status_code, 200)
        self.assertIn(b"PKT", audit_res.data)
        self.assertIn(b"Face Mismatch", audit_res.data)
        self.assertIn(b"Outside Campus", audit_res.data)

        filtered = self.client.get("/admin/audit-logs?category=multiple_faces")
        self.assertEqual(filtered.status_code, 200)
        self.assertIn(b"Multiple Faces", filtered.data)
        self.assertNotIn(b"BAD-CODE", filtered.data)

    # 2. Teacher Manual Review & Cross-Course Authorization
    def test_teacher_manual_review_and_cross_course_protection(self):
        cs401 = Course.query.filter_by(course_code="CS-401").first()  # Dr. Ayesha Khan
        ali = User.query.filter_by(email="ali.raza@student.edu").first()
        assert cs401 is not None and ali is not None
        now = utc_now()
        sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="Manual Review Lecture",
            session_code="REV-001",
            starts_at=now - timedelta(minutes=5),
            expires_at=now + timedelta(minutes=10),
            status="active",
        )
        db.session.add(sess)
        db.session.flush()

        failed_log = AttendanceAuditLog(
            student_id=ali.id,
            course_id=cs401.id,
            session_id=sess.id,
            submitted_code="REV-001",
            event_type="rejected",
            rejection_category="face_mismatch",
            reason="Face verification failed due to poor lighting.",
            distance_meters=28.5,
            face_confidence=0.35,
            review_status="pending",
            created_at=now,
        )
        db.session.add(failed_log)
        db.session.commit()

        # Unauthorized Teacher (Prof. Bilal) must NOT see or approve Ayesha's course attempt
        self.login("bilal.ahmed@university.edu", "Teacher@123")
        bilal_page = self.client.get("/teacher/manual-review")
        self.assertEqual(bilal_page.status_code, 200)
        self.assertNotIn(b"REV-001", bilal_page.data)

        cross_approve = self.client.post(
            f"/teacher/manual-review/{failed_log.id}/approve",
            data={"approval_reason": "Unauthorized approval attempt"},
        )
        self.assertEqual(cross_approve.status_code, 403)
        self.logout()

        # Authorized Teacher (Dr. Ayesha) reviews attempt
        self.login("ayesha.khan@university.edu", "Teacher@123")
        ayesha_page = self.client.get("/teacher/manual-review")
        self.assertEqual(ayesha_page.status_code, 200)
        self.assertIn(b"REV-001", ayesha_page.data)

        # Empty reason rejected
        empty_reason = self.client.post(
            f"/teacher/manual-review/{failed_log.id}/approve",
            data={"approval_reason": "   "},
            follow_redirects=True,
        )
        self.assertIn(b"mandatory manual approval reason", empty_reason.data.lower())
        self.assertIsNone(
            AttendanceRecord.query.filter_by(session_id=sess.id, student_id=ali.id).first()
        )

        # Valid manual approval creates AttendanceRecord + audit record
        ok_approve = self.client.post(
            f"/teacher/manual-review/{failed_log.id}/approve",
            data={"approval_reason": "Verified Ali physically present in lecture hall B-204."},
            follow_redirects=True,
        )
        self.assertEqual(ok_approve.status_code, 200)
        self.assertIn(b"Manually approved attendance", ok_approve.data)

        rec = AttendanceRecord.query.filter_by(session_id=sess.id, student_id=ali.id).first()
        assert rec is not None
        self.assertIn("Manual approval by Dr. Ayesha Khan", rec.verification_result)
        self.assertIn("B-204", rec.verification_result)

        db.session.refresh(failed_log)
        self.assertEqual(failed_log.review_status, "approved")
        self.assertEqual(failed_log.reviewed_by_id, cs401.teacher_id)

        manual_audit = AttendanceAuditLog.query.filter_by(
            event_type="manual_approval", session_id=sess.id, student_id=ali.id
        ).first()
        assert manual_audit is not None
        assert manual_audit.review_reason is not None
        self.assertIn("B-204", manual_audit.review_reason)

    # 3. Security Improvements tests
    def test_post_only_logout(self):
        self.login("ali.raza@student.edu", "Student@123")
        get_logout = self.client.get("/logout")
        self.assertEqual(get_logout.status_code, 405)

        post_logout = self.client.post("/logout", follow_redirects=True)
        self.assertEqual(post_logout.status_code, 200)
        self.assertIn(b"signed out successfully", post_logout.data.lower())

    def test_login_brute_force_rate_limiting(self):
        # 5 failed attempts allowed; 6th attempt blocked with HTTP 429
        for _ in range(5):
            r = self.client.post(
                "/login",
                data={"identifier": "ali.raza@student.edu", "password": "WrongPassword!"},
            )
            self.assertEqual(r.status_code, 200)

        blocked = self.client.post(
            "/login",
            data={"identifier": "ali.raza@student.edu", "password": "Student@123"},
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertIn(b"Too many failed login attempts", blocked.data)

    def test_sqlite_foreign_keys_enabled(self):
        fk_val = db.session.execute(text("PRAGMA foreign_keys")).scalar()
        self.assertEqual(fk_val, 1)

        # Attempting to insert an enrollment referencing a non-existent course must fail
        with self.assertRaises(IntegrityError):
            db.session.execute(
                text(
                    "INSERT INTO enrollments (student_id, course_id, enrolled_at) "
                    "VALUES (99999, 99999, '2026-12-20 00:00:00')"
                )
            )
            db.session.commit()
        db.session.rollback()

    def test_login_page_has_no_exposed_demo_passwords(self):
        res = self.client.get("/login")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(res.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(res.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        html = res.data.decode("utf-8")
        self.assertNotIn("Admin@123", html)
        self.assertNotIn("Teacher@123", html)
        self.assertNotIn("Student@123", html)
        self.assertNotIn("data-pass", html)
        self.assertNotIn("demo-fill-btn", html)

    def test_malformed_teacher_id_does_not_crash(self):
        self.login("admin@university.edu", "Admin@123")
        res = self.client.post(
            "/admin/courses/add",
            data={
                "course_code": "CS-999",
                "course_name": "Invalid Teacher Course",
                "teacher_id": "not-a-number",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"Selected teacher is invalid", res.data)


if __name__ == "__main__":
    unittest.main()
