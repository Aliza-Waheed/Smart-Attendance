"""
Tests for:
  1. Real Campus Geofencing (no dummy coordinates, Admin SQLite save, inside/outside distance)
  2. Pakistan Standard Time (Asia/Karachi, UTC+5) across dashboards, CSVs, date filters & session expiry
"""

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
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
from app.services.geofence_service import calculate_distance_meters, verify_geofence
from app.time_utils import PKT_TZ, format_pkt, pkt_date_to_utc_range, to_pkt
from config import Config, TestingConfig


class GeofenceAndPKTTests(unittest.TestCase):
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

    # ---------------------------
    # Geofence Unit & Integration Tests
    # ---------------------------
    def test_no_dummy_campus_coordinates_by_default(self):
        self.assertIsNone(Config.CAMPUS_LATITUDE)
        self.assertIsNone(Config.CAMPUS_LONGITUDE)

        campus = CampusSettings.get_current(self.app.config)
        self.assertIsNone(campus.latitude)
        self.assertIsNone(campus.longitude)
        self.assertFalse(campus.is_geofence_configured)

        # Unconfigured campus rejects verification cleanly
        res = verify_geofence(
            student_lat=33.6844,
            student_lon=73.0479,
            campus_lat=campus.latitude,
            campus_lon=campus.longitude,
            radius_meters=campus.radius_meters,
            enabled=True,
        )
        self.assertFalse(res.passed)
        self.assertIsNone(res.distance_meters)
        self.assertIn("not configured", res.message.lower())

    def test_geofence_inside_and_outside_campus(self):
        campus_lat, campus_lon = 33.684400, 73.047900
        radius = 250.0

        # Inside (~111m north of campus center)
        inside = verify_geofence(
            student_lat=33.685400,
            student_lon=73.047900,
            campus_lat=campus_lat,
            campus_lon=campus_lon,
            radius_meters=radius,
            enabled=True,
        )
        self.assertTrue(inside.passed)
        assert inside.distance_meters is not None
        self.assertGreater(inside.distance_meters, 90.0)
        self.assertLess(inside.distance_meters, 130.0)
        self.assertIn("inside campus boundary", inside.message.lower())

        # Outside (~556m north of campus center)
        outside = verify_geofence(
            student_lat=33.689400,
            student_lon=73.047900,
            campus_lat=campus_lat,
            campus_lon=campus_lon,
            radius_meters=radius,
            enabled=True,
        )
        self.assertFalse(outside.passed)
        assert outside.distance_meters is not None
        self.assertGreater(outside.distance_meters, 500.0)
        self.assertIn("rejected", outside.message.lower())

        # Exact center is 0m
        self.assertEqual(round(calculate_distance_meters(campus_lat, campus_lon, campus_lat, campus_lon), 4), 0.0)

    def test_admin_saves_real_campus_settings_to_sqlite(self):
        self.login("admin@university.edu", "Admin@123")

        # Enabling geofence without coordinates is rejected
        bad_res = self.client.post(
            "/admin/settings",
            data={
                "campus_name": "Islamabad Main Campus",
                "latitude": "",
                "longitude": "",
                "radius_meters": "300",
                "geofence_enabled": "on",
                "face_verification_enabled": "on",
                "face_match_threshold": "40",
            },
            follow_redirects=True,
        )
        self.assertEqual(bad_res.status_code, 200)
        self.assertIn(b"set the university campus GPS location", bad_res.data)
        campus = CampusSettings.get_current(self.app.config)
        self.assertFalse(campus.is_geofence_configured)

        # Saving valid real coordinates + radius persists in SQLite
        ok_res = self.client.post(
            "/admin/settings",
            data={
                "campus_name": "Islamabad Main Campus",
                "latitude": "33.684400",
                "longitude": "73.047900",
                "radius_meters": "350",
                "geofence_enabled": "on",
                "face_verification_enabled": "on",
                "face_match_threshold": "42",
            },
            follow_redirects=True,
        )
        self.assertEqual(ok_res.status_code, 200)
        self.assertIn(b"Campus GPS Configured", ok_res.data)

        db.session.expire_all()
        saved = CampusSettings.get_current(self.app.config)
        self.assertTrue(saved.is_geofence_configured)
        self.assertEqual(saved.campus_name, "Islamabad Main Campus")
        self.assertAlmostEqual(saved.latitude, 33.6844, places=4)
        self.assertAlmostEqual(saved.longitude, 73.0479, places=4)
        self.assertEqual(saved.radius_meters, 350.0)
        self.assertAlmostEqual(saved.face_match_threshold, 0.42, places=3)

    # ---------------------------
    # PKT (Asia/Karachi) & Session Expiry Tests
    # ---------------------------
    def test_pkt_conversion_and_midnight_rollover(self):
        # 2026-12-19 20:30:00 UTC -> 2026-12-20 01:30:00 PKT (UTC+5)
        utc_dt = datetime(2026, 12, 19, 20, 30, 0)
        pkt_dt = to_pkt(utc_dt)
        assert pkt_dt is not None
        self.assertEqual(pkt_dt.tzinfo, PKT_TZ)
        self.assertEqual(pkt_dt.utcoffset(), timedelta(hours=5))
        self.assertEqual(format_pkt(utc_dt), "2026-12-20 01:30:00 PKT")

        # Date range for 2026-12-20 PKT must include 2026-12-19 20:30:00 UTC
        bounds = pkt_date_to_utc_range("2026-12-20")
        assert bounds is not None
        start_utc, end_utc = bounds
        self.assertEqual(start_utc, datetime(2026, 12, 19, 19, 0, 0))
        self.assertEqual(end_utc, datetime(2026, 12, 20, 19, 0, 0))
        self.assertTrue(start_utc <= utc_dt < end_utc)

    def test_pkt_displayed_on_dashboards_reports_and_csv(self):
        cs401 = Course.query.filter_by(course_code="CS-401").first()
        ali = User.query.filter_by(email="ali.raza@student.edu").first()
        assert cs401 is not None and ali is not None

        # 2026-12-19 20:45:00 UTC == 2026-12-20 01:45:00 PKT
        marked_utc = datetime(2026, 12, 19, 20, 45, 0)
        sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="PKT Verification Lecture",
            session_code="PKT-TEST1",
            starts_at=datetime(2026, 12, 19, 20, 40, 0),
            expires_at=datetime(2026, 12, 19, 20, 55, 0),
            status="closed",
        )
        db.session.add(sess)
        db.session.flush()
        db.session.add(
            AttendanceRecord(
                session_id=sess.id,
                student_id=ali.id,
                marked_at=marked_utc,
                status="present",
                verification_result="Face 88.5% (opencv-yunet-sface) | Geofence 34.2m / 250m",
                face_confidence=0.885,
                distance_meters=34.2,
            )
        )
        db.session.commit()

        # Admin dashboard, report filter by PKT date (2026-12-20), and CSV export
        self.login("admin@university.edu", "Admin@123")
        dash = self.client.get("/admin/dashboard")
        self.assertIn(b"2026-12-20 01:45 PKT", dash.data)

        rep = self.client.get("/admin/reports?date_from=2026-12-20&date_to=2026-12-20")
        self.assertIn(b"2026-12-20 01:45:00 PKT", rep.data)
        self.assertIn(b"34.2m", rep.data)

        csv_res = self.client.get("/admin/reports/export?date_from=2026-12-20&date_to=2026-12-20")
        csv_text = csv_res.data.decode("utf-8")
        self.assertIn("Date (PKT),Time (PKT)", csv_text)
        self.assertIn("2026-12-20,01:45:00 PKT", csv_text)
        self.logout()

        # Teacher session detail, live JSON, and CSV export
        self.login("ayesha.khan@university.edu", "Teacher@123")
        sess_page = self.client.get(f"/teacher/sessions/{sess.id}")
        self.assertIn(b"01:45:00 PKT", sess_page.data)
        self.assertIn(b"01:55:00 PKT", sess_page.data)

        live_json = self.client.get(f"/teacher/sessions/{sess.id}/live").get_json()
        self.assertEqual(live_json["records"][0]["marked_at"], "01:45:00 PKT")

        t_csv = self.client.get("/teacher/reports/export").data.decode("utf-8")
        self.assertIn("Date (PKT),Time (PKT)", t_csv)
        self.assertIn("2026-12-20,01:45:00 PKT", t_csv)
        self.logout()

        # Student dashboard, history, and CSV export
        self.login("ali.raza@student.edu", "Student@123")
        s_dash = self.client.get("/student/dashboard")
        self.assertIn(b"2026-12-20 01:45 PKT", s_dash.data)

        s_hist = self.client.get("/student/my-attendance?date_from=2026-12-20&date_to=2026-12-20")
        self.assertIn(b"2026-12-20 01:45:00 PKT", s_hist.data)

        s_csv = self.client.get("/student/my-attendance/export").data.decode("utf-8")
        self.assertIn("Date (PKT),Time (PKT)", s_csv)
        self.assertIn("2026-12-20,01:45:00 PKT", s_csv)

    def test_session_expiry_without_timezone_errors(self):
        cs401 = Course.query.filter_by(course_code="CS-401").first()
        assert cs401 is not None
        now = utc_now()

        active_sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="Active Now",
            session_code="EXP-ACT1",
            starts_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(minutes=9),
            status="active",
        )
        expired_sess = AttendanceSession(
            course_id=cs401.id,
            teacher_id=cs401.teacher_id,
            title="Expired Just Now",
            session_code="EXP-OLD1",
            starts_at=now - timedelta(minutes=15),
            expires_at=now - timedelta(seconds=5),
            status="active",
        )
        db.session.add_all([active_sess, expired_sess])
        db.session.commit()

        self.assertFalse(active_sess.is_expired)
        self.assertTrue(active_sess.is_open)
        self.assertGreater(active_sess.remaining_seconds, 0)
        self.assertEqual(active_sess.effective_status, "active")

        self.assertTrue(expired_sess.is_expired)
        self.assertFalse(expired_sess.is_open)
        self.assertEqual(expired_sess.remaining_seconds, 0)
        self.assertEqual(expired_sess.effective_status, "expired")

        # Expired code rejected on both /validate-code and /submit
        self.login("ali.raza@student.edu", "Student@123")
        val_res = self.client.post("/attendance/validate-code", json={"session_code": "EXP-OLD1"})
        self.assertEqual(val_res.status_code, 400)
        self.assertIn("expired", val_res.get_json()["message"].lower())

        sub_res = self.client.post("/attendance/submit", json={"session_code": "EXP-OLD1"})
        self.assertEqual(sub_res.status_code, 400)
        self.assertIn("expired", sub_res.get_json()["message"].lower())


if __name__ == "__main__":
    unittest.main()
