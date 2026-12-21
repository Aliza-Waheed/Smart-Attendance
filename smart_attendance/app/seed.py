from app.extensions import db
from app.models import (
    CampusSettings,
    Course,
    Enrollment,
    User,
)


def seed_initial_data(app_config=None, include_demo_data: bool = True) -> dict:
    """Safely create default admin and optional demo accounts/courses for FYP demonstration."""
    summary = {"created_users": 0, "created_courses": 0, "created_enrollments": 0}

    # Ensure campus settings row exists
    CampusSettings.get_current(app_config)

    # 1. Admin account (always ensured if no admin exists)
    admin = User.query.filter_by(role="admin").first()
    if not admin:
        admin = User(
            full_name="System Administrator",
            email="admin@university.edu",
            role="admin",
            department="Administration",
            status="active",
        )
        admin.set_password("Admin@123")
        db.session.add(admin)
        summary["created_users"] += 1

    if not include_demo_data:
        db.session.commit()
        return summary

    # Only seed demo teachers/students/courses if no teachers exist yet
    if User.query.filter_by(role="teacher").count() == 0:
        teacher1 = User(
            full_name="Dr. Ayesha Khan",
            email="ayesha.khan@university.edu",
            role="teacher",
            department="Computer Science",
            status="active",
        )
        teacher1.set_password("Teacher@123")

        teacher2 = User(
            full_name="Prof. Bilal Ahmed",
            email="bilal.ahmed@university.edu",
            role="teacher",
            department="Computer Science",
            status="active",
        )
        teacher2.set_password("Teacher@123")

        db.session.add_all([teacher1, teacher2])
        db.session.flush()
        summary["created_users"] += 2

        students_spec = [
            ("Ali Raza", "ali.raza@student.edu", "CS-2022-001", "Computer Science"),
            ("Fatima Noor", "fatima.noor@student.edu", "CS-2022-002", "Computer Science"),
            ("Usman Tariq", "usman.tariq@student.edu", "CS-2022-003", "Software Engineering"),
            ("Zainab Malik", "zainab.malik@student.edu", "CS-2022-004", "Computer Science"),
        ]
        students = []
        for full_name, email, roll_no, dept in students_spec:
            s = User(
                full_name=full_name,
                email=email,
                role="student",
                student_roll_no=roll_no,
                department=dept,
                status="active",
            )
            s.set_password("Student@123")
            students.append(s)
        db.session.add_all(students)
        db.session.flush()
        summary["created_users"] += len(students)

        course1 = Course(
            course_name="Artificial Intelligence",
            course_code="CS-401",
            teacher_id=teacher1.id,
        )
        course2 = Course(
            course_name="Software Engineering",
            course_code="SE-302",
            teacher_id=teacher1.id,
        )
        course3 = Course(
            course_name="Database Systems",
            course_code="CS-305",
            teacher_id=teacher2.id,
        )
        course4 = Course(
            course_name="Machine Learning",
            course_code="CS-410",
            teacher_id=teacher1.id,
        )
        course5 = Course(
            course_name="Computer Vision",
            course_code="CS-420",
            teacher_id=teacher2.id,
        )
        db.session.add_all([course1, course2, course3, course4, course5])
        db.session.flush()
        summary["created_courses"] += 5

        # Enroll students across subjects
        for s in students:
            db.session.add(Enrollment(student_id=s.id, course_id=course1.id))
            db.session.add(Enrollment(student_id=s.id, course_id=course4.id))
            summary["created_enrollments"] += 2
        for s in students[:3]:
            db.session.add(Enrollment(student_id=s.id, course_id=course2.id))
            summary["created_enrollments"] += 1
        for s in students[1:]:
            db.session.add(Enrollment(student_id=s.id, course_id=course3.id))
            db.session.add(Enrollment(student_id=s.id, course_id=course5.id))
            summary["created_enrollments"] += 2

    db.session.commit()
    return summary
