from app.extensions import db
from app.models import (
    CampusSettings,
    Classroom,
    ClassSchedule,
    Course,
    Department,
    Enrollment,
    Section,
    Semester,
    User,
)


def _seed_academic_structure() -> dict:
    """Ensure base dynamic academic entities (Departments, Semesters, Sections, Classrooms) exist."""
    depts = {}
    for code, name in [
        ("CS", "Computer Science"),
        ("SE", "Software Engineering"),
        ("IT", "Information Technology"),
    ]:
        d = Department.query.filter_by(code=code).first()
        if not d:
            d = Department(code=code, name=name)
            db.session.add(d)
            db.session.flush()
        depts[code] = d

    sems = {}
    ordinal_names = {
        1: "1st Semester",
        2: "2nd Semester",
        3: "3rd Semester",
        4: "4th Semester",
        5: "5th Semester",
        6: "6th Semester",
        7: "7th Semester",
        8: "8th Semester",
    }
    for num, label in ordinal_names.items():
        sem = Semester.query.filter_by(number=num).first()
        if not sem:
            sem = Semester(number=num, name=label)
            db.session.add(sem)
            db.session.flush()
        sems[num] = sem

    secs = {}
    for sec_name in ("A", "B", "C"):
        sec = Section.query.filter_by(name=sec_name).first()
        if not sec:
            sec = Section(name=sec_name)
            db.session.add(sec)
            db.session.flush()
        secs[sec_name] = sec

    rooms = {}
    for room_name, building in [
        ("Room B-204", "CS Academic Block"),
        ("Lab CS-101", "Computing Labs"),
        ("Room A-105", "Engineering Block"),
    ]:
        rm = Classroom.query.filter_by(name=room_name).first()
        if not rm:
            rm = Classroom(
                name=room_name,
                building=building,
                latitude=None,
                longitude=None,
                radius_meters=20.0,
                max_accuracy_meters=50.0,
            )
            db.session.add(rm)
            db.session.flush()
        rooms[room_name] = rm

    return {"depts": depts, "sems": sems, "secs": secs, "rooms": rooms}


def seed_initial_data(app_config=None, include_demo_data: bool = True) -> dict:
    """Safely create default admin, dynamic academic entities, and optional demo records."""
    summary = {"created_users": 0, "created_courses": 0, "created_enrollments": 0}

    CampusSettings.get_current(app_config)
    acad = _seed_academic_structure()
    cs_dept = acad["depts"]["CS"]
    se_dept = acad["depts"]["SE"]
    sem7 = acad["sems"][7]
    sec_a = acad["secs"]["A"]
    room_b204 = acad["rooms"]["Room B-204"]
    lab_cs101 = acad["rooms"]["Lab CS-101"]
    room_a105 = acad["rooms"]["Room A-105"]

    # 1. Admin account (always ensured if no admin exists)
    admin = User.query.filter_by(role="admin").first()
    if not admin:
        admin = User(
            full_name="System Administrator",
            email="admin@university.edu",
            role="admin",
            department="Administration",
            profile_completed=True,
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
            department_id=cs_dept.id,
            profile_completed=True,
            status="active",
        )
        teacher1.set_password("Teacher@123")

        teacher2 = User(
            full_name="Prof. Bilal Ahmed",
            email="bilal.ahmed@university.edu",
            role="teacher",
            department="Computer Science",
            department_id=cs_dept.id,
            profile_completed=True,
            status="active",
        )
        teacher2.set_password("Teacher@123")

        db.session.add_all([teacher1, teacher2])
        db.session.flush()
        summary["created_users"] += 2

        students_spec = [
            ("Ali Raza", "ali.raza@student.edu", "CS-2022-001", cs_dept),
            ("Fatima Noor", "fatima.noor@student.edu", "CS-2022-002", cs_dept),
            ("Usman Tariq", "usman.tariq@student.edu", "CS-2022-003", se_dept),
            ("Zainab Malik", "zainab.malik@student.edu", "CS-2022-004", cs_dept),
        ]
        students = []
        for full_name, email, roll_no, dept in students_spec:
            s = User(
                full_name=full_name,
                email=email,
                role="student",
                student_roll_no=roll_no,
                department=dept.name,
                department_id=dept.id,
                semester_id=sem7.id,
                section_id=sec_a.id,
                academic_session="2022-2026",
                profile_completed=True,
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
            department_id=cs_dept.id,
            semester_id=sem7.id,
            section_id=sec_a.id,
            classroom_id=room_b204.id,
        )
        course2 = Course(
            course_name="Software Engineering",
            course_code="SE-302",
            teacher_id=teacher1.id,
            department_id=cs_dept.id,
            semester_id=sem7.id,
            section_id=sec_a.id,
            classroom_id=room_a105.id,
        )
        course3 = Course(
            course_name="Database Systems",
            course_code="CS-305",
            teacher_id=teacher2.id,
            department_id=cs_dept.id,
            semester_id=sem7.id,
            section_id=sec_a.id,
            classroom_id=lab_cs101.id,
        )
        course4 = Course(
            course_name="Machine Learning",
            course_code="CS-410",
            teacher_id=teacher1.id,
            department_id=cs_dept.id,
            semester_id=sem7.id,
            section_id=sec_a.id,
            classroom_id=lab_cs101.id,
        )
        course5 = Course(
            course_name="Computer Vision",
            course_code="CS-420",
            teacher_id=teacher2.id,
            department_id=cs_dept.id,
            semester_id=sem7.id,
            section_id=sec_a.id,
            classroom_id=room_b204.id,
        )
        db.session.add_all([course1, course2, course3, course4, course5])
        db.session.flush()
        summary["created_courses"] += 5

        # Sample weekly schedules with PKT attendance windows
        db.session.add_all(
            [
                ClassSchedule(
                    course_id=course1.id,
                    classroom_id=room_b204.id,
                    day_of_week=0,  # Monday
                    start_time="08:30",
                    end_time="10:00",
                    attendance_open_time="09:00",
                    attendance_close_time="09:10",
                ),
                ClassSchedule(
                    course_id=course4.id,
                    classroom_id=lab_cs101.id,
                    day_of_week=1,  # Tuesday
                    start_time="10:30",
                    end_time="12:00",
                    attendance_open_time="10:35",
                    attendance_close_time="10:50",
                ),
                ClassSchedule(
                    course_id=course3.id,
                    classroom_id=lab_cs101.id,
                    day_of_week=2,  # Wednesday
                    start_time="11:00",
                    end_time="12:30",
                    attendance_open_time="11:05",
                    attendance_close_time="11:20",
                ),
                ClassSchedule(
                    course_id=course5.id,
                    classroom_id=room_b204.id,
                    day_of_week=3,  # Thursday
                    start_time="14:00",
                    end_time="15:30",
                    attendance_open_time="14:05",
                    attendance_close_time="14:20",
                ),
            ]
        )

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
    else:
        # Backfill academic links on existing pre-upgrade users/courses without overwriting edits
        for st in User.query.filter_by(role="student").all():
            if st.department_id is None:
                st.department_id = cs_dept.id
            if st.semester_id is None:
                st.semester_id = sem7.id
            if st.section_id is None:
                st.section_id = sec_a.id
        for c in Course.query.all():
            if c.department_id is None:
                c.department_id = cs_dept.id
            if c.semester_id is None:
                c.semester_id = sem7.id
            if c.section_id is None:
                c.section_id = sec_a.id
            if c.classroom_id is None:
                c.classroom_id = room_b204.id

    db.session.commit()
    return summary
