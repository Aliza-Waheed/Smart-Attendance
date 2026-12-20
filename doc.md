COMPLETE WEBSITE DEVELOPMENT BLUEPRINT
AI-Based Smart Attendance Management System
English | Easy Step-by-Step FYP Guide | Version 1.0
Purpose of This Document
This document guides you from starting website development through building a basic working prototype, testing, and demonstration. Follow it to build the project in Cursor. First complete the basic website and attendance flow; integrate face recognition and geofencing in later phases. This is an implementation guide. The final SRS/thesis must be updated according to your supervisor’s official formatting requirements.
1. Project Overview
The system will manage university classroom attendance through a web application with Admin, Teacher, and Student roles. Each student will complete face enrollment once. The teacher will start an attendance session and generate a time-limited QR code/code. The student will submit the code, their face will be verified, and the browser location will be checked against the campus geofence. Attendance will be saved with a timestamp only if all validations pass.
1.1 Main Objectives
•	Reduce the time required for manual attendance.
•	Reduce proxy attendance through face verification and a session code.
•	Reject attendance requests made outside the campus boundary.
•	Provide attendance records and reports to teachers and administrators.
•	Keep the project simple, explainable, and manageable at FYP level.
1.2 Roles
Role	Permitted actions
Admin	View dashboard statistics; add, edit, or deactivate students/teachers; manage courses; view attendance reports.
Teacher	View assigned courses; start/close sessions; generate QR codes/codes; view attendance lists/history.
Student	View profile; enroll face; submit attendance code/QR; view personal attendance history.
2. Recommended Technology
Technology	Project mein use
Python	Backend programming language
Flask	Routes, login, backend logic
SQLite	Simple local database
HTML/CSS/Bootstrap	Page structure, styling, responsive UI
JavaScript	QR scanning, camera/location browser interaction
Flask-SQLAlchemy	Database models/ORM (beginner-friendly)
Flask-Login	Login session management
Werkzeug password hashing	Save passwords in hashed form
qrcode Python package	Generate QR images
OpenCV	Camera capture / face module integration in later phase
CSV	Simple attendance report export
Note: Test the library setup for face recognition first. Keep the face module separate from the app’s core login/attendance logic. Browser camera/location permissions generally work on localhost or HTTPS.
3. Website Pages / Screen List
Page	Role	Page contents
Login	All	Email/username, password, login button, error message
Admin Dashboard	Admin	Total students, teachers, courses, sessions, present counts
Manage Students	Admin	Student list; add/edit/deactivate; search
Manage Teachers	Admin	Teacher list; add/edit/deactivate
Manage Courses	Admin	Create/edit courses; assign teachers; enroll students
Attendance Reports	Admin	Filters by date/course/student; table; CSV download
Teacher Dashboard	Teacher	Assigned courses, recent sessions, attendance summary
Create Session	Teacher	Choose course, session title, code duration, start session
Session Detail	Teacher	QR/code, expiry countdown, attendance list, close session
Student Dashboard	Student	Face enrollment status, courses, attendance percentage/history
Face Enrollment	Student	Camera preview, capture/submit, enrollment status
Mark Attendance	Student	QR scan or code input, face check, location request, result
My Attendance	Student	Student’s own attendance records
4. Simple Database Design
Suggested tables. Define primary keys (id) and relationships in SQLAlchemy models during implementation.
Table	Fields (suggested)	Purpose
users	id, full_name, email, password_hash, role, student_roll_no, status, created_at	All users; roles Admin/Teacher/Student
courses	id, course_name, course_code, teacher_id, created_at	Course/class details
enrollments	id, student_id, course_id	Students ko courses ke sath link karna
face_profiles	id, student_id, face_data_path/encoding, enrolled_at	Enrolled face representation; restricted access
attendance_sessions	id, course_id, teacher_id, session_code, starts_at, expires_at, status	Teacher ke class sessions
attendance_records	id, session_id, student_id, marked_at, status, verification_result	Attendance record; session_id + student_id must be unique
Data privacy: face images/encodings are sensitive data. Use them only with the permission of demo participants, restrict access, and explain data handling in the project report.
5. Suggested Folder Structure
smart_attendance/
│
├── app/
│   ├── __init__.py
│   ├── models.py
│   ├── extensions.py
│   ├── auth/
│   │   ├── __init__.py
│   │   └── routes.py
│   ├── admin/
│   │   ├── __init__.py
│   │   └── routes.py
│   ├── teacher/
│   │   ├── __init__.py
│   │   └── routes.py
│   ├── student/
│   │   ├── __init__.py
│   │   └── routes.py
│   ├── attendance/
│   │   ├── __init__.py
│   │   └── routes.py
│   ├── templates/
│   │   ├── base.html
│   │   ├── auth/login.html
│   │   ├── admin/dashboard.html
│   │   ├── admin/students.html
│   │   ├── admin/teachers.html
│   │   ├── admin/courses.html
│   │   ├── teacher/dashboard.html
│   │   ├── teacher/session.html
│   │   ├── student/dashboard.html
│   │   ├── student/enroll_face.html
│   │   └── student/mark_attendance.html
│   └── static/
│       ├── css/style.css
│       ├── js/main.js
│       └── images/
│
├── instance/
│   └── attendance.db
├── config.py
├── run.py
├── requirements.txt
└── README.md
6. Development Roadmap (Recommended Order)
Phase 1 — Project setup
Create a folder in Cursor, set up a Python virtual environment, install Flask, and run the app to view the basic homepage.
Phase 2 — Database and login
Create user tables/models; hash passwords; implement login/logout; set roles; redirect to the dashboard according to role.
Phase 3 — Dashboard UI
Create a Bootstrap sidebar/navbar and placeholder dashboards for Admin, Teacher, and Student with a responsive layout.
Phase 4 — Admin CRUD
Add/edit/deactivate students; manage teachers; create courses; assign teachers; enroll students.
Phase 5 — Teacher session and code
The teacher selects a course, creates an attendance session, generates a unique code, sets its expiry, and closes the session.
Phase 6 — Student code submission
The student enters/scans the code; the backend checks the active session, course enrollment, expiry, and duplicate attendance.
Phase 7 — Attendance records
If checks pass, save the record with a timestamp; display it in Teacher/Admin tables and show each student their own records.
Phase 8 — QR scan
Convert the code into a QR image for scanning in the student’s browser; also provide manual code entry as a fallback.
Phase 9 — Face enrollment and verification
Capture the student’s face with the camera and save the enrollment; compare a live capture during attendance. Verify this feature first in a separate test app.
Phase 10 — Geofence
Configure campus latitude/longitude and radius; use browser geolocation; calculate distance on the backend and determine whether the location is inside/outside the boundary.
Phase 11 — Reports and polish
Add date/course filters, attendance percentage, CSV export, UI messages, and check mobile responsiveness.
Phase 12 — Testing and demo
Test valid/invalid QR codes, expiry, face mismatch, outside-campus location, duplicates, unauthorized roles, and database issues; prepare screenshots and a demo script.
7. Start karne ke liye Initial Setup Commands
Run the commands one by one in Windows (Cursor Terminal / PowerShell):
mkdir smart_attendance
cd smart_attendance
python -m venv venv
venv\Scripts\activate
python -m pip install Flask Flask-SQLAlchemy Flask-Login qrcode[pil]
pip freeze > requirements.txt
Then open this folder in Cursor. Select venv as the Python interpreter. After running these commands, you still need to create the project files; the commands alone do not create a complete website.
8. Cursor AI ko dene ke liye Prompts
Give Cursor one small task prompt at a time. Run and test each task before moving to the next prompt.
Prompt 1 — Flask starter
Create a beginner-friendly Flask app for my AI-Based Smart Attendance Management System. Use app factory pattern only if it remains simple. Create run.py, config.py, app/__init__.py, extensions.py, base.html, login.html, and a clean Bootstrap responsive UI. Explain files and run instructions. Do not add face recognition or geofencing yet.
Prompt 2 — Login roles
Add SQLite and SQLAlchemy User model with full_name, email, password_hash, role (admin/teacher/student), and status. Use Flask-Login and secure password hashing. Create login/logout and redirect users to role-specific dashboard. Enforce role access on backend routes. Provide a safe way to create a demo admin.
Prompt 3 — Dashboards
Create simple role-specific Admin, Teacher, and Student dashboards using Bootstrap cards and sidebar navigation. Use placeholder stats initially. Keep templates organized and do not break existing login.
Prompt 4 — Admin CRUD
Implement admin-only student, teacher, and course create/list/edit/deactivate pages. Validate inputs, use server-side role checks, and show flash messages. Add course-teacher assignment and student-course enrollment.
Prompt 5 — Session QR
Implement teacher-only attendance session creation for an assigned course. Generate a random unique time-limited code and QR image. Add session expiry and close-session feature. Keep a manual code fallback for students.
Prompt 6 — Student attendance flow
Implement student attendance submission. Validate logged-in student, enrollment in course, session active and unexpired, and duplicate prevention. For now, use placeholder face/location checks behind clearly marked functions so actual integrations can be added later.
Prompt 7 — Reports
Show attendance records for teacher's own sessions, admin all records, and student own records. Add filters and simple CSV export. Verify role-based data isolation.
Prompt 8 — Face and location integration
Integrate face enrollment/verification and browser geolocation as separate modules. Require explicit camera/location permission, handle denied permissions, document accuracy limitations, and never accept attendance if required validations fail. Do not claim spoof-proof liveness.
9. Attendance Workflow
1.	The Admin sets up user accounts and courses.
2.	The student logs in to their account and completes face enrollment.
3.	The teacher selects an assigned course and starts an attendance session.
4.	The system generates a unique QR code/code and expiry time.
5.	The student scans the QR code or enters the code.
6.	The system first checks the session code, expiry, course enrollment, and duplicate attendance.
7.	Face verification must be successful.
8.	The browser location is obtained and validated against the campus geofence.
9.	If all required checks pass, attendance is saved with a timestamp.
10.	Teachers/Admins can view the attendance list; students can view their own history.
10. Simple Geofence Logic
Store the campus latitude/longitude and radius (for example, a supervisor-approved radius) in the configuration. Send the browser location to the backend. The backend calculates the distance and accepts the location if it is within the radius; otherwise, it rejects it. Obtain the coordinates of the actual university through an authorized method; do not use dummy coordinates in this guide.
Important: Browser location permission/GPS accuracy can vary, and spoofing may be possible. Treat this as one validation layer, not absolute proof.
11. Face Recognition Scope ko Easy Rakhna
•	Capture a clear face image using the camera during student enrollment; provide multiple captures if required by the supervisor.
•	Run the selected recognition library in an isolated test script first, then integrate it into Flask.
•	During attendance, compare a fresh capture with the enrolled representation.
•	For low confidence, poor lighting, no face, or multiple faces, show an understandable message and define a rejection or manual-review path.
•	Keep advanced anti-spoofing/liveness as optional future work; do not claim that the prototype is a perfect anti-proxy system.
12. Testing Checklist
Test case	Expected result
Correct login for Admin	Admin dashboard opens
Student login	Student dashboard opens; admin pages are inaccessible
Teacher login	Teacher dashboard opens; only assigned course data is visible
Valid active code and all validations pass	Attendance is saved with a timestamp
Wrong or expired code	Attendance is rejected
Student not enrolled in course	Attendance is rejected
Face verification mismatch	Attendance is rejected
Location outside configured radius	Attendance is rejected
Student submits twice in same session	Second submission is rejected
Camera/location permission denied	A clear guidance/error message is displayed
CSV report filter	Only matching, authorized records are exported
13. Features ko Future Work mein Rakho
•	Develop a separate Android/iOS app.
•	Live CCTV attendance.
•	Train a deep-learning model from scratch.
•	Multi-campus support.
•	SMS/email notifications.
•	Advanced liveness detection and anti-spoofing technology.
•	Complex timetable integrations.
14. Group Members ke liye Work Division (Suggested)
Member workstream	Responsibilities
Member A — Backend & database	Flask setup, models, authentication, role permissions, admin CRUD
Member B — Frontend	Bootstrap layout, dashboards, forms, responsive pages
Member C — Attendance modules	QR/session, attendance workflow, reports, testing
Shared/integrated work	Face recognition, geofence, integration, documentation, demo. Adjust division according to actual group size and skills.
15. Deliverables
•	Working Flask website source code.
•	SRS and this development blueprint.
•	Database/ER diagram and use-case diagram.
•	Admin, Teacher, Student dashboards.
•	QR attendance workflow; face and geofence modules as agreed scope.
•	Testing checklist/results and screenshots.
•	Final thesis, presentation slides, and viva demo script.
16. Website Start karne ka Practical First-Day Checklist
11.	Open the smart_attendance folder in Cursor.
12.	Create and activate the virtual environment.
13.	Install the Flask packages.
14.	Use Cursor Prompt 1 to generate the starter files.
15.	Run the app in the terminal and check the homepage in the browser.
16.	Take a screenshot of the login page and UI.
17.	If an error occurs, fix it first. Move to the next phase only when the current phase is working.
17. Important Submission Note
This complete development blueprint has been prepared in English to help you start the project and implement it step by step. Use it as a working guide rather than a replacement for the official SRS/thesis. Confirm the SRS sections, face-recognition approach, campus geofence settings, group contributions, and privacy requirements with your supervisor.
