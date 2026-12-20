"""
Comprehensive automated verification suite covering every test case in
Section 12 of doc.md (AI-Based Smart Attendance Management System).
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
    AttendanceRecord,
    AttendanceSession,
    CampusSettings,
    Course,
    User,
    utc_now,
)
from app.seed import seed_initial_data
from config import TestingConfig
from tests.test_face_module import (
    load_fixture_data_url,
    make_no_face_data_url,
    make_two_faces_data_url,
)


class SmartAttendanceTestCase(unittest.TestCase):
    def setUp(self):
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

    # 1. Role login & access control tests
    def test_admin_login_and_dashboard(self):
        res = self.login("admin@university.edu", "Admin@123")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"Admin Dashboard", res.data)

    def test_student_login_and_admin_forbidden(self):
        res = self.login("ali.raza@student.edu", "Student@123")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"Student Dashboard", res.data)

        # Student must NOT access admin or teacher pages
        admin_res = self.client.get("/admin/dashboard")
        self.assertEqual(admin_res.status_code, 403)
        teacher_res = self.client.get("/teacher/dashboard")
        self.assertEqual(teacher_res.status_code, 403)

    def test_teacher_login_and_course_isolation(self):
        self.login("ayesha.khan@university.edu", "Teacher@123")
        res = self.client.get("/teacher/dashboard")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"CS-401", res.data)
        self.assertNotIn(b"CS-305", res.data)  # Belongs to Prof. Bilal Ahmed

        # Create session as Bilal and ensure Ayesha cannot open it
        bilal = User.query.filter_by(email="bilal.ahmed@university.edu").first()
        cs305 = Course.query.filter_by(course_code="CS-305").first()
        assert bilal is not None and cs305 is not None
        now = utc_now()
        bilal_session = AttendanceSession(
            course_id=cs305.id,
            teacher_id=bilal.id,
            title="DB Lecture",
            session_code="DB-PRIVATE1",
            starts_at=now,
            expires_at=now + timedelta(minutes=15),
            status="active",
        )
        db.session.add(bilal_session)
        db.session.commit()

        forbidden_res = self.client.get(f"/teacher/sessions/{bilal_session.id}")
        self.assertEqual(forbidden_res.status_code, 403)

    # 2. Admin CRUD test
    def test_admin_crud_students_teachers_courses(self):
        self.login("admin@university.edu", "Admin@123")

        # Add student
        res = self.client.post(
            "/admin/students/add",
            data={
                "full_name": "Sara Iqbal",
                "student_roll_no": "CS-2022-099",
                "email": "sara.iqbal@student.edu",
                "password": "Password123",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        sara = User.query.filter_by(email="sara.iqbal@student.edu").first()
        assert sara is not None

        # Deactivate student -> cannot login
        self.client.post(f"/admin/students/{sara.id}/toggle-status", follow_redirects=True)
        db.session.refresh(sara)
        self.assertEqual(sara.status, "inactive")

        # Add teacher & course
        self.client.post(
            "/admin/teachers/add",
            data={
                "full_name": "Dr. Tariq Mehmood",
                "email": "tariq@university.edu",
                "password": "Password123",
            },
            follow_redirects=True,
        )
        tariq = User.query.filter_by(email="tariq@university.edu").first()
        assert tariq is not None

        self.client.post(
            "/admin/courses/add",
            data={
                "course_code": "CS-499",
                "course_name": "Computer Vision",
                "teacher_id": str(tariq.id),
            },
            follow_redirects=True,
        )
        cv_course = Course.query.filter_by(course_code="CS-499").first()
        assert cv_course is not None
        self.assertEqual(cv_course.teacher_id, tariq.id)

    # 3. Complete Attendance Workflow Tests (Valid, Expired, Unenrolled, Face Mismatch, Outside Geofence, Duplicate, Missing Permissions)
    def test_full_attendance_validations(self):
        # Step A: Teacher creates a live session for CS-401
        self.login("ayesha.khan@university.edu", "Teacher@123")
        cs401 = Course.query.filter_by(course_code="CS-401").first()
        assert cs401 is not None
        res = self.client.post(
            "/teacher/sessions/create",
            data={
                "course_id": str(cs401.id),
                "title": "Lecture 02 — Search Agents",
                "duration_minutes": "15",
            },
            follow_redirects=True,
        )
        self.assertEqual(res.status_code, 200)
        active_sess = AttendanceSession.query.filter_by(title="Lecture 02 — Search Agents").first()
        assert active_sess is not None
        self.assertTrue(active_sess.is_open)

        # QR PNG endpoint returns valid PNG
        qr_res = self.client.get(f"/teacher/sessions/{active_sess.id}/qr.png")
        self.assertEqual(qr_res.status_code, 200)
        self.assertEqual(qr_res.mimetype, "image/png")

        self.logout()

        # Step B: Student Ali Raza enrolls face
        self.login("ali.raza@student.edu", "Student@123")
        person_a_img = load_fixture_data_url("student_a.png")
        person_a_live = load_fixture_data_url("student_a.png", brightness=1.08, crop_margin=0.05)
        person_b_img = load_fixture_data_url("student_b.png")
        no_face_img = make_no_face_data_url()
        two_faces_img = make_two_faces_data_url()

        # Missing consent rejected
        no_consent = self.client.post(
            "/student/enroll-face",
            json={"consent": False, "images": [person_a_img]},
        )
        self.assertEqual(no_consent.status_code, 400)

        # No-face & multi-face enrollment rejected
        no_face_enroll = self.client.post(
            "/student/enroll-face",
            json={"consent": True, "images": [no_face_img]},
        )
        self.assertEqual(no_face_enroll.status_code, 400)
        self.assertIn("no face", no_face_enroll.get_json()["message"].lower())

        multi_face_enroll = self.client.post(
            "/student/enroll-face",
            json={"consent": True, "images": [two_faces_img]},
        )
        self.assertEqual(multi_face_enroll.status_code, 400)
        self.assertIn("multiple faces", multi_face_enroll.get_json()["message"].lower())

        # Valid enrollment succeeds
        enroll_res = self.client.post(
            "/student/enroll-face",
            json={"consent": True, "images": [person_a_img]},
        )
        self.assertEqual(enroll_res.status_code, 200)
        self.assertTrue(enroll_res.get_json()["success"])
        self.assertEqual(enroll_res.get_json()["engine"], "opencv-yunet-sface")

        campus = CampusSettings.get_current(self.app.config)
        # Default campus must have NO dummy coordinates and reject until Admin configures it
        self.assertFalse(campus.is_geofence_configured)
        unconfigured_res = self.client.post(
            "/attendance/submit",
            json={
                "session_code": active_sess.session_code,
                "face_image": person_a_live,
                "latitude": 33.6844,
                "longitude": 73.0479,
            },
        )
        self.assertEqual(unconfigured_res.status_code, 400)
        self.assertIn("not configured", unconfigured_res.get_json()["message"].lower())

        # Admin configures campus coordinates & radius in SQLite
        campus.latitude = 33.6844
        campus.longitude = 73.0479
        campus.radius_meters = 300.0
        db.session.commit()

        # Case 1: Wrong code rejected
        wrong_code = self.client.post(
            "/attendance/submit",
            json={
                "session_code": "INVALID-999",
                "face_image": person_a_live,
                "latitude": campus.latitude,
                "longitude": campus.longitude,
            },
        )
        self.assertEqual(wrong_code.status_code, 404)
        self.assertFalse(wrong_code.get_json()["success"])

        # Case 2A: Face mismatch (different person) rejected
        face_fail = self.client.post(
            "/attendance/submit",
            json={
                "session_code": active_sess.session_code,
                "face_image": person_b_img,
                "latitude": campus.latitude,
                "longitude": campus.longitude,
            },
        )
        self.assertEqual(face_fail.status_code, 400)
        self.assertFalse(face_fail.get_json()["checks"]["face"]["passed"])

        # Case 2B: Multiple faces during attendance rejected
        multi_fail = self.client.post(
            "/attendance/submit",
            json={
                "session_code": active_sess.session_code,
                "face_image": two_faces_img,
                "latitude": campus.latitude,
                "longitude": campus.longitude,
            },
        )
        self.assertEqual(multi_fail.status_code, 400)
        self.assertIn("multiple faces", multi_fail.get_json()["message"].lower())

        # Case 3: Location outside campus radius rejected
        geo_fail = self.client.post(
            "/attendance/submit",
            json={
                "session_code": active_sess.session_code,
                "face_image": person_a_live,
                "latitude": campus.latitude + 0.15,  # ~16 km away
                "longitude": campus.longitude + 0.15,
            },
        )
        self.assertEqual(geo_fail.status_code, 400)
        self.assertFalse(geo_fail.get_json()["checks"]["geofence"]["passed"])

        # Case 4: Missing location (permission denied) rejected with clear guidance
        no_geo = self.client.post(
            "/attendance/submit",
            json={
                "session_code": active_sess.session_code,
                "face_image": person_a_live,
                "latitude": None,
                "longitude": None,
            },
        )
        self.assertEqual(no_geo.status_code, 400)
        self.assertIn("location", no_geo.get_json()["message"].lower())

        # Case 5: Valid active code + matching face + inside campus -> SAVED!
        valid_res = self.client.post(
            "/attendance/submit",
            json={
                "session_code": active_sess.session_code,
                "face_image": person_a_live,
                "latitude": campus.latitude + 0.0002,
                "longitude": campus.longitude + 0.0002,
            },
        )
        self.assertEqual(valid_res.status_code, 201)
        data = valid_res.get_json()
        self.assertTrue(data["success"])
        self.assertIn("marked_at", data["record"])
        self.assertIn("opencv-yunet-sface", data["record"]["verification_result"])

        # Case 6: Duplicate submission in same session -> REJECTED (409)
        dup_res = self.client.post(
            "/attendance/submit",
            json={
                "session_code": active_sess.session_code,
                "face_image": person_a_live,
                "latitude": campus.latitude,
                "longitude": campus.longitude,
            },
        )
        self.assertEqual(dup_res.status_code, 409)
        self.assertFalse(dup_res.get_json()["checks"]["duplicate"]["passed"])

        # Case 7: Unenrolled course rejected (Ali is NOT enrolled in CS-305)
        bilal = User.query.filter_by(email="bilal.ahmed@university.edu").first()
        cs305 = Course.query.filter_by(course_code="CS-305").first()
        assert bilal is not None and cs305 is not None
        now = utc_now()
        other_sess = AttendanceSession(
            course_id=cs305.id,
            teacher_id=bilal.id,
            title="DB Active",
            session_code="DB-OPEN01",
            starts_at=now,
            expires_at=now + timedelta(minutes=15),
            status="active",
        )
        db.session.add(other_sess)
        db.session.commit()

        unenrolled_res = self.client.post(
            "/attendance/submit",
            json={
                "session_code": "DB-OPEN01",
                "face_image": person_a_live,
                "latitude": campus.latitude,
                "longitude": campus.longitude,
            },
        )
        self.assertEqual(unenrolled_res.status_code, 403)
        self.assertFalse(unenrolled_res.get_json()["checks"]["enrollment"]["passed"])

        # Case 8: Expired session rejected
        expired_sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="Expired Lecture",
            session_code="AI-EXPIRED",
            starts_at=now - timedelta(hours=2),
            expires_at=now - timedelta(hours=1),
            status="active",
        )
        db.session.add(expired_sess)
        db.session.commit()

        exp_res = self.client.post(
            "/attendance/submit",
            json={
                "session_code": "AI-EXPIRED",
                "face_image": person_a_live,
                "latitude": campus.latitude,
                "longitude": campus.longitude,
            },
        )
        self.assertEqual(exp_res.status_code, 400)
        self.assertIn("expired", exp_res.get_json()["message"].lower())

    # 4. CSV export filtering & authorization test
    def test_csv_report_filtering_and_isolation(self):
        # Create one real session + attendance record for Ali in CS-401
        cs401 = Course.query.filter_by(course_code="CS-401").first()
        assert cs401 is not None
        ali = User.query.filter_by(email="ali.raza@student.edu").first()
        assert ali is not None
        now = utc_now()
        sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="CSV Test Lecture",
            session_code="AI-CSV01",
            starts_at=now,
            expires_at=now + timedelta(minutes=15),
            status="closed",
        )
        db.session.add(sess)
        db.session.flush()
        db.session.add(
            AttendanceRecord(
                session_id=sess.id,
                student_id=ali.id,
                marked_at=now,
                status="present",
                verification_result="Face verified (opencv-yunet-sface)",
                face_confidence=0.78,
                distance_meters=12.0,
            )
        )
        db.session.commit()

        # Admin export filtered by course
        self.login("admin@university.edu", "Admin@123")
        csv_res = self.client.get(f"/admin/reports/export?course_id={cs401.id}")
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("text/csv", csv_res.content_type)
        csv_text = csv_res.data.decode("utf-8")
        self.assertIn("CS-401", csv_text)
        self.assertIn("Ali Raza", csv_text)
        self.logout()

        # Teacher export only contains own sessions (Bilal has 0 records)
        self.login("bilal.ahmed@university.edu", "Teacher@123")
        bilal_csv = self.client.get("/teacher/reports/export")
        self.assertEqual(bilal_csv.status_code, 200)
        self.assertNotIn("CS-401", bilal_csv.data.decode("utf-8"))
        self.logout()

        # Student export only contains own records (Zainab has 0 records)
        self.login("zainab.malik@student.edu", "Student@123")
        zainab_csv = self.client.get("/student/my-attendance/export")
        self.assertEqual(zainab_csv.status_code, 200)
        self.assertNotIn("Ali Raza", zainab_csv.data.decode("utf-8"))

    # 5. All blueprint screens render cleanly + session close & campus settings
    def test_all_screens_and_session_close(self):
        # Admin screens + settings update
        self.login("admin@university.edu", "Admin@123")
        for path in [
            "/admin/dashboard",
            "/admin/students",
            "/admin/teachers",
            "/admin/courses",
            "/admin/reports",
            "/admin/settings",
        ]:
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"Failed GET {path}")

        set_res = self.client.post(
            "/admin/settings",
            data={
                "campus_name": "Engineering Campus",
                "latitude": "31.5000",
                "longitude": "74.3000",
                "radius_meters": "350",
                "geofence_enabled": "on",
                "face_verification_enabled": "on",
                "face_match_threshold": "75",
            },
            follow_redirects=True,
        )
        self.assertEqual(set_res.status_code, 200)
        self.assertIn(b"Engineering Campus", set_res.data)
        self.logout()

        # Teacher screens + close session
        self.login("ayesha.khan@university.edu", "Teacher@123")
        for path in [
            "/teacher/dashboard",
            "/teacher/sessions",
            "/teacher/sessions/create",
            "/teacher/reports",
        ]:
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"Failed GET {path}")

        cs401 = Course.query.filter_by(course_code="CS-401").first()
        assert cs401 is not None
        self.client.post(
            "/teacher/sessions/create",
            data={"course_id": str(cs401.id), "title": "Close Test", "duration_minutes": "10"},
            follow_redirects=True,
        )
        sess = AttendanceSession.query.filter_by(title="Close Test").first()
        assert sess is not None
        live_res = self.client.get(f"/teacher/sessions/{sess.id}/live")
        self.assertEqual(live_res.status_code, 200)
        live_payload = live_res.get_json()
        self.assertTrue(live_payload["is_open"])
        self.assertEqual(live_payload["absent_count"], 4)
        self.assertEqual(len(live_payload["absent_students"]), 4)

        self.client.post(f"/teacher/sessions/{sess.id}/close", follow_redirects=True)
        db.session.refresh(sess)
        self.assertEqual(sess.status, "closed")
        self.logout()

        # Student screens + closed session rejection
        self.login("ali.raza@student.edu", "Student@123")
        for path in [
            "/student/dashboard",
            "/student/enroll-face",
            "/student/mark-attendance",
            "/student/my-attendance",
        ]:
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, f"Failed GET {path}")

        closed_res = self.client.post(
            "/attendance/submit",
            json={"session_code": sess.session_code},
        )
        self.assertEqual(closed_res.status_code, 400)
        self.assertIn("closed", closed_res.get_json()["message"].lower())


if __name__ == "__main__":
    unittest.main()
