"""
Automated tests for:
  1. Student Profile page (Full Name, Roll No, Email, Department, Enrolled Courses, Face Status)
  2. Role-based access control on /student/profile and /change-password
  3. Change Password for Admin, Teacher, and Student (current password verification,
     confirmation check, strength validation, hashing, login verification)
  4. CSRF protection enforcement on /change-password POST
"""

import re
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app
from app.auth.routes import validate_password_strength
from app.extensions import db
from app.models import FaceProfile, User, utc_now
from app.seed import seed_initial_data
from app.services.rate_limit import login_rate_limiter
from config import TestingConfig


class ProfileAndChangePasswordTests(unittest.TestCase):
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

    # 1. Student Profile tests
    def test_student_profile_displays_all_required_details(self):
        self.login("ali.raza@student.edu", "Student@123")
        res = self.client.get("/student/profile")
        self.assertEqual(res.status_code, 200)

        body = res.data.decode("utf-8")
        self.assertIn("Ali Raza", body)
        self.assertIn("CS-2022-001", body)
        self.assertIn("ali.raza@student.edu", body)
        self.assertIn("Computer Science", body)
        self.assertIn("CS-401", body)
        self.assertIn("Artificial Intelligence", body)
        self.assertIn("SE-302", body)
        self.assertIn("Not Enrolled", body)
        self.assertIn("Change Password", body)

        # After enrolling face profile, status updates to Enrolled
        ali = User.query.filter_by(email="ali.raza@student.edu").first()
        assert ali is not None
        db.session.add(
            FaceProfile(
                student_id=ali.id,
                face_data_path="/tmp/student_ali.jpg",
                face_encoding='{"version": 2, "engine": "opencv-yunet-sface", "embedding": [0.1]}',
                samples_count=2,
                consent_given=True,
                enrolled_at=utc_now(),
                updated_at=utc_now(),
            )
        )
        db.session.commit()

        res_enrolled = self.client.get("/student/profile")
        self.assertEqual(res_enrolled.status_code, 200)
        self.assertIn(b"Enrolled", res_enrolled.data)
        self.assertIn(b"Samples Stored:", res_enrolled.data)

    def test_student_profile_rbac(self):
        # Unauthenticated redirects to login
        anon = self.client.get("/student/profile")
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login", anon.headers["Location"])

        # Admin forbidden
        self.login("admin@university.edu", "Admin@123")
        admin_res = self.client.get("/student/profile")
        self.assertEqual(admin_res.status_code, 403)
        self.logout()

        # Teacher forbidden
        self.login("ayesha.khan@university.edu", "Teacher@123")
        teacher_res = self.client.get("/student/profile")
        self.assertEqual(teacher_res.status_code, 403)

    # 2. Password strength helper unit test
    def test_password_strength_validator(self):
        self.assertTrue(validate_password_strength("short1!"))  # too short
        self.assertTrue(validate_password_strength("alllower1!"))  # missing uppercase
        self.assertTrue(validate_password_strength("ALLUPPER1!"))  # missing lowercase
        self.assertTrue(validate_password_strength("NoNumber!!"))  # missing number
        self.assertTrue(validate_password_strength("NoSymbol123"))  # missing special char
        self.assertEqual(validate_password_strength("StrongPass@2026"), [])

    # 3. Change Password validation & rejection tests
    def test_change_password_rejects_wrong_current_mismatch_and_weak(self):
        self.login("ali.raza@student.edu", "Student@123")
        ali = User.query.filter_by(email="ali.raza@student.edu").first()
        assert ali is not None
        original_hash = ali.password_hash

        # Wrong current password
        res_wrong = self.client.post(
            "/change-password",
            data={
                "current_password": "WrongPassword@1",
                "new_password": "NewStrong@2026",
                "confirm_password": "NewStrong@2026",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Current password is incorrect", res_wrong.data)
        db.session.refresh(ali)
        self.assertEqual(ali.password_hash, original_hash)

        # Mismatched confirm password
        res_mismatch = self.client.post(
            "/change-password",
            data={
                "current_password": "Student@123",
                "new_password": "NewStrong@2026",
                "confirm_password": "Different@2026",
            },
            follow_redirects=True,
        )
        self.assertIn(b"do not match", res_mismatch.data)
        db.session.refresh(ali)
        self.assertEqual(ali.password_hash, original_hash)

        # Weak new password
        res_weak = self.client.post(
            "/change-password",
            data={
                "current_password": "Student@123",
                "new_password": "weakpassword",
                "confirm_password": "weakpassword",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Password is too weak", res_weak.data)
        db.session.refresh(ali)
        self.assertEqual(ali.password_hash, original_hash)

        # Same as current password
        res_same = self.client.post(
            "/change-password",
            data={
                "current_password": "Student@123",
                "new_password": "Student@123",
                "confirm_password": "Student@123",
            },
            follow_redirects=True,
        )
        self.assertIn(b"different from your current password", res_same.data)

    # 4. Change Password end-to-end for Admin, Teacher, and Student
    def test_change_password_success_for_all_roles(self):
        role_cases = [
            ("admin@university.edu", "Admin@123", "AdminNew@2026", "/admin/dashboard"),
            ("ayesha.khan@university.edu", "Teacher@123", "TeacherNew@2026", "/teacher/dashboard"),
            ("ali.raza@student.edu", "Student@123", "StudentNew@2026", "/student/dashboard"),
        ]
        for email, old_pw, new_pw, dash_path in role_cases:
            # Login and verify sidebar has Change Password link
            dash = self.login(email, old_pw)
            self.assertEqual(dash.status_code, 200)
            self.assertIn(b"/change-password", dash.data)

            # Change password
            res = self.client.post(
                "/change-password",
                data={
                    "current_password": old_pw,
                    "new_password": new_pw,
                    "confirm_password": new_pw,
                },
                follow_redirects=True,
            )
            self.assertEqual(res.status_code, 200)
            self.assertIn(b"password has been changed successfully", res.data.lower())

            # Stored password must be hashed, not plaintext
            user = User.query.filter_by(email=email).first()
            assert user is not None
            self.assertNotEqual(user.password_hash, new_pw)
            self.assertTrue(user.check_password(new_pw))
            self.assertFalse(user.check_password(old_pw))

            # Verify logout + old password fails + new password succeeds
            self.logout()
            fail_login = self.login(email, old_pw)
            self.assertIn(b"Invalid credentials", fail_login.data)

            ok_login = self.login(email, new_pw)
            self.assertEqual(ok_login.status_code, 200)
            self.assertIn(b"Welcome back", ok_login.data)
            self.logout()

    # 5. CSRF enforcement on /change-password
    def test_change_password_csrf_protection(self):
        self.app.config["CSRF_ENABLED"] = True
        try:
            # Fetch login page to get CSRF token
            login_page = self.client.get("/login").data.decode("utf-8")
            m = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_page)
            assert m is not None
            csrf_token = m.group(1)

            self.client.post(
                "/login",
                data={
                    "csrf_token": csrf_token,
                    "identifier": "ali.raza@student.edu",
                    "password": "Student@123",
                },
                follow_redirects=True,
            )

            # POST without CSRF token must return 400
            no_csrf = self.client.post(
                "/change-password",
                data={
                    "current_password": "Student@123",
                    "new_password": "CsrfStrong@2026",
                    "confirm_password": "CsrfStrong@2026",
                },
            )
            self.assertEqual(no_csrf.status_code, 400)

            # POST with valid CSRF token succeeds
            with_csrf = self.client.post(
                "/change-password",
                data={
                    "csrf_token": csrf_token,
                    "current_password": "Student@123",
                    "new_password": "CsrfStrong@2026",
                    "confirm_password": "CsrfStrong@2026",
                },
                follow_redirects=True,
            )
            self.assertEqual(with_csrf.status_code, 200)
            self.assertIn(b"password has been changed successfully", with_csrf.data.lower())
        finally:
            self.app.config["CSRF_ENABLED"] = False


if __name__ == "__main__":
    unittest.main()
