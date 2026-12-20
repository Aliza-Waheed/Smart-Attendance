# SmartAttend AI — AI-Based Smart Attendance Management System

A complete, responsive Flask web application for managing university classroom attendance with **Admin**, **Teacher**, and **Student** portals, time-limited **QR / Session Codes**, consent-based **Face Enrollment & Verification**, **Campus Geofence Validation**, and **CSV Attendance Reporting**.

---

## Features by Role

### Admin Portal
- **Dashboard**: Real-time KPIs (total students, enrolled face profiles, teachers, courses, open sessions, verified attendance marks) and recent activity in **PKT (`Asia/Karachi`, UTC+5)**.
- **Manage Students**: Add, edit (including Department), search, filter, activate/deactivate students, and reset face profiles (removes both DB record and private face image file).
- **Manage Teachers**: Add, edit, search, and activate/deactivate faculty accounts.
- **Manage Courses**: Create, edit, and delete courses; assign faculty instructors; enroll or unenroll students in courses.
- **Attendance Reports**: Filter records by course, student, and PKT date range; export filtered results to **CSV** (with Pakistan Standard Time).
- **Audit Logs**: Review rejected attendance attempts (face mismatch, no face, multiple faces, outside campus, expired/invalid code) and teacher manual approvals with filters; no raw webcam images are stored.
- **Campus Geofence & AI Settings**: Configure university campus coordinates via browser GPS or manual entry (zero dummy coordinates), allowed radius (meters), and SFace cosine similarity threshold.
- **Change Password**: Secure password update with current password check, strength validation, and CSRF protection.

### Teacher Portal
- **Dashboard**: Assigned courses overview, recent sessions (PKT), and turnout statistics.
- **Create Session**: Select an assigned course, enter lecture title and expiry duration (1–180 minutes), and generate a unique session code + high-contrast QR code.
- **Session Detail**: Displays scannable QR image, copyable manual fallback code, downloadable QR PNG, live JavaScript expiry countdown, auto-refreshing live Present & Not Yet Marked lists, immediate **Close Session**, and CSV export.
- **Manual Review**: Review failed attendance attempts strictly for assigned courses and approve attendance manually with a mandatory reason recorded in both `attendance_records` and `attendance_audit_logs`.
- **Attendance Reports & Change Password**: Role-isolated PKT reports with CSV export and secure password change.

### Student Portal
- **Dashboard**: Face enrollment status banner, enrolled courses with per-course attendance progress bars, overall attendance percentage, active sessions indicator, and recent PKT history.
- **My Profile**: View Full Name, Roll Number, Email, Department, Enrolled Courses, and Face Enrollment Status.
- **Face Enrollment**: Browser webcam capture with alignment oval guide, 1–3 multi-sample averaging using **OpenCV YuNet + SFace**, explicit privacy consent checkbox, and clear camera permission error handling.
- **Mark Attendance**: Step-by-step verification workflow:
  1. In-browser QR scanner (`html5-qrcode`) **or** manual session code fallback.
  2. Live webcam face capture verified against the student's enrolled 128-D SFace embedding (rejects 0 faces, multiple faces, and mismatches).
  3. Browser Geolocation checked via Haversine distance against Admin-configured campus boundary, displaying exact distance in meters.
  4. Backend validates active/unexpired session, enrollment, duplicate prevention, face verification, and geofence before saving a timestamped record (logging rejected metadata to the audit log).
- **My Attendance & Change Password**: Personal filterable PKT history with CSV download and secure password change.

---

## Project Structure

```text
smart_attendance/
├── app/
│   ├── __init__.py            # Flask app factory, blueprints, CSRF, CLI commands
│   ├── extensions.py          # SQLAlchemy & Flask-Login extensions
│   ├── models.py              # User, Course, Enrollment, FaceProfile, AttendanceSession, AttendanceRecord, CampusSettings
│   ├── decorators.py          # @role_required & session CSRF protection
│   ├── seed.py                # Safe initial admin & FYP demo data seeding
│   ├── services/
│   │   ├── face_service.py    # Decoupled face enrollment & verification (OpenCV optional, Pillow built-in)
│   │   ├── geofence_service.py# Haversine distance & campus boundary validation
│   │   └── qr_service.py      # Random code & QR PNG/base64 generator
│   ├── auth/                  # Login, logout, role redirect
│   ├── admin/                 # Admin dashboard, CRUD, reports, geofence settings
│   ├── teacher/               # Teacher dashboard, QR sessions, live status, reports
│   ├── student/               # Student dashboard, face enrollment, mark attendance, history
│   ├── attendance/            # /attendance/validate-code and /attendance/submit
│   ├── templates/             # Responsive Bootstrap 5 Jinja2 templates
│   └── static/                # Custom CSS, camera/QR/attendance JS modules
├── instance/
│   ├── attendance.db          # SQLite database (auto-created on startup)
│   └── face_data/             # Restricted private storage for reference face crops
├── tests/
│   ├── test_face_module.py    # Isolated face recognition unit tests
│   └── test_app.py            # End-to-end automated tests for all roles & edge cases
├── config.py
├── run.py
└── requirements.txt
```

---

## Quick Start (Windows PowerShell)

> **Python Compatibility Note:** OpenCV (`opencv-contrib-python`) requires **Python 3.10–3.12** on Windows (Python 3.15 is not yet supported by OpenCV wheels). A dedicated **Python 3.12 virtual environment** is configured at `smart_attendance\venv`.

1. **Fastest option (one click):** Double-click `start_website.bat` in the project root, or run from PowerShell:
   ```powershell
   cd smart_attendance
   .\venv\Scripts\activate
   python run.py
   ```
2. **To recreate the virtual environment from scratch (using `uv` or Python 3.12):**
   ```powershell
   cd smart_attendance
   uv venv --python 3.12 venv
   uv pip install --python venv\Scripts\python.exe -r requirements.txt
   ```
3. Open your browser at **http://127.0.0.1:5000** (camera and browser geolocation permissions work on `localhost` / `127.0.0.1` and `HTTPS`).

---

## Default Demo Accounts (Auto-Seeded on First Launch)

| Role | Email / Roll No | Password |
| :--- | :--- | :--- |
| **Admin** | `admin@university.edu` | `Admin@123` |
| **Teacher 1** | `ayesha.khan@university.edu` | `Teacher@123` |
| **Teacher 2** | `bilal.ahmed@university.edu` | `Teacher@123` |
| **Student 1** | `ali.raza@student.edu` / `CS-2022-001` | `Student@123` |
| **Student 2** | `fatima.noor@student.edu` / `CS-2022-002` | `Student@123` |
| **Student 3** | `usman.tariq@student.edu` / `CS-2022-003` | `Student@123` |
| **Student 4** | `zainab.malik@student.edu` / `CS-2022-004` | `Student@123` |

---

## Running Automated Tests

```powershell
python -m unittest discover -s tests -v
```

---

## Privacy & Prototype Limitations

- **Face Data Privacy**: Reference face thumbnails are stored inside `instance/face_data/` (outside `app/static/`), never exposed as public URLs, and require explicit student consent before enrollment.
- **Face Recognition Engine**: Uses **OpenCV `FaceDetectorYN` (YuNet ONNX)** to detect single vs. missing vs. multiple faces and **OpenCV `FaceRecognizerSF` (SFace ONNX)** to extract 128-dimensional facial embeddings and compute real cosine similarity (no fake scores or pixel-matching fallbacks). Lighting extremes, occlusions, or printed photo spoofing remain known prototype limitations; advanced liveness detection is future work.
- **Geofence Accuracy**: Browser geolocation depends on device GPS/Wi-Fi accuracy and serves as one layered control rather than absolute location proof. Update campus coordinates from **Admin → Geofence & AI Settings** before live classroom demonstrations.
