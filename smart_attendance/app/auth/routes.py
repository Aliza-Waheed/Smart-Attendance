import re

from flask import current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import or_

from app.auth import auth_bp
from app.decorators import role_required
from app.extensions import db
from app.models import Department, Section, Semester, User
from app.services.rate_limit import login_rate_limiter


def validate_password_strength(password: str) -> list[str]:
    """Return a list of password policy violations (empty list means strong password)."""
    errors: list[str] = []
    if len(password) < 8:
        errors.append("at least 8 characters")
    if not re.search(r"[A-Z]", password):
        errors.append("at least one uppercase letter (A-Z)")
    if not re.search(r"[a-z]", password):
        errors.append("at least one lowercase letter (a-z)")
    if not re.search(r"\d", password):
        errors.append("at least one number (0-9)")
    if not re.search(r"[^A-Za-z0-9]", password):
        errors.append("at least one special character (e.g. @, #, $, !)")
    return errors


def _dashboard_endpoint_for_role(role: str) -> str:
    return {
        "admin": "admin.dashboard",
        "teacher": "teacher.dashboard",
        "student": "student.dashboard",
    }.get(role, "auth.login")


@auth_bp.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for(_dashboard_endpoint_for_role(current_user.role)))
    return redirect(url_for("auth.login"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for(_dashboard_endpoint_for_role(current_user.role)))

    if request.method == "POST":
        identifier = (request.form.get("identifier") or request.form.get("email") or "").strip()
        password = request.form.get("password") or ""
        remember = bool(request.form.get("remember"))
        client_ip = request.remote_addr or "unknown"

        if not identifier or not password:
            flash("Please enter both your email/roll number and password.", "danger")
            return render_template("auth/login.html", identifier=identifier)

        if current_app.config.get("LOGIN_RATE_LIMIT_ENABLED", True):
            blocked, retry_after = login_rate_limiter.check_blocked(
                ip=client_ip,
                identifier=identifier,
                max_attempts=int(current_app.config.get("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", 5)),
                window_seconds=int(current_app.config.get("LOGIN_RATE_LIMIT_WINDOW_SECONDS", 300)),
                ip_max_attempts=int(current_app.config.get("LOGIN_RATE_LIMIT_IP_MAX", 20)),
            )
            if blocked:
                flash(
                    f"Too many failed login attempts. Please wait {retry_after} seconds before trying again.",
                    "danger",
                )
                return render_template("auth/login.html", identifier=identifier), 429

        user = User.query.filter(
            or_(
                User.email.ilike(identifier),
                User.student_roll_no.ilike(identifier),
            )
        ).first()

        if not user or not user.check_password(password):
            if current_app.config.get("LOGIN_RATE_LIMIT_ENABLED", True):
                login_rate_limiter.record_failure(client_ip, identifier)
            flash("Invalid credentials. Please check your email/roll number and password.", "danger")
            return render_template("auth/login.html", identifier=identifier)

        if not user.is_active:
            flash("Your account is deactivated. Please contact the system administrator.", "warning")
            return render_template("auth/login.html", identifier=identifier)

        login_rate_limiter.reset_account(client_ip, identifier)
        login_user(user, remember=remember)
        flash(f"Welcome back, {user.full_name}!", "success")

        if user.role == "student" and not user.is_academic_profile_complete:
            flash("Please complete your academic profile before accessing the dashboard.", "info")
            return redirect(url_for("student.complete_profile"))

        next_page = request.args.get("next")
        if next_page and next_page.startswith("/") and not next_page.startswith("//"):
            return redirect(next_page)
        return redirect(url_for(_dashboard_endpoint_for_role(user.role)))

    return render_template("auth/login.html", identifier="")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for(_dashboard_endpoint_for_role(current_user.role)))

    departments = Department.query.order_by(Department.code.asc()).all()
    semesters = Semester.query.order_by(Semester.number.asc()).all()
    sections = Section.query.order_by(Section.name.asc()).all()

    form_data = {
        "full_name": "",
        "student_roll_no": "",
        "email": "",
        "department_id": "",
        "semester_id": "",
        "section_id": "",
        "academic_session": "",
    }

    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        student_roll_no = (request.form.get("student_roll_no") or "").strip().upper()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or ""
        department_id = request.form.get("department_id", type=int)
        semester_id = request.form.get("semester_id", type=int)
        section_id = request.form.get("section_id", type=int)
        academic_session = (request.form.get("academic_session") or "").strip()

        form_data = {
            "full_name": full_name,
            "student_roll_no": student_roll_no,
            "email": email,
            "department_id": str(department_id or ""),
            "semester_id": str(semester_id or ""),
            "section_id": str(section_id or ""),
            "academic_session": academic_session,
        }

        def _render_err(msg: str):
            flash(msg, "danger")
            return render_template(
                "auth/register.html",
                departments=departments,
                semesters=semesters,
                sections=sections,
                form_data=form_data,
            )

        if not all([full_name, student_roll_no, email, password, confirm_password, academic_session]):
            return _render_err("All registration fields are required.")

        if not department_id or not semester_id or not section_id:
            return _render_err("Please select your Department, Current Semester, and Section.")

        dept = db.session.get(Department, department_id)
        sem = db.session.get(Semester, semester_id)
        sec = db.session.get(Section, section_id)
        if not dept or not sem or not sec:
            return _render_err("Selected Department, Semester, or Section is invalid.")

        if password != confirm_password:
            return _render_err("Password and confirm password do not match.")

        strength_errors = validate_password_strength(password)
        if strength_errors:
            return _render_err(
                "Password is too weak. It must contain " + ", ".join(strength_errors) + "."
            )

        if User.query.filter(User.email.ilike(email)).first():
            return _render_err("An account with this email address already exists.")

        if User.query.filter(User.student_roll_no.ilike(student_roll_no)).first():
            return _render_err("A student with this Registration Number already exists.")

        student = User(
            full_name=full_name,
            email=email,
            role="student",
            student_roll_no=student_roll_no,
            department=dept.name,
            department_id=dept.id,
            semester_id=sem.id,
            section_id=sec.id,
            academic_session=academic_session,
            profile_completed=True,
            status="active",
        )
        student.set_password(password)
        db.session.add(student)
        db.session.commit()

        login_user(student)
        flash(
            f"Registration complete! Now select and enroll in your {dept.code} — {sem.name} (Section {sec.name}) subjects.",
            "success",
        )
        return redirect(url_for("student.subjects"))

    return render_template(
        "auth/register.html",
        departments=departments,
        semesters=semesters,
        sections=sections,
        form_data=form_data,
    )


@auth_bp.route("/change-password", methods=["GET", "POST"])
@role_required("admin", "teacher", "student")
def change_password():
    dashboard_url = url_for(_dashboard_endpoint_for_role(current_user.role))

    if request.method == "POST":
        current_password = request.form.get("current_password") or ""
        new_password = request.form.get("new_password") or ""
        confirm_password = request.form.get("confirm_password") or ""

        if not current_password or not new_password or not confirm_password:
            flash("All password fields are required.", "danger")
            return render_template("auth/change_password.html", dashboard_url=dashboard_url)

        if not current_user.check_password(current_password):
            flash("Current password is incorrect. Password was not changed.", "danger")
            return render_template("auth/change_password.html", dashboard_url=dashboard_url)

        if new_password != confirm_password:
            flash("New password and confirm password do not match.", "danger")
            return render_template("auth/change_password.html", dashboard_url=dashboard_url)

        if new_password == current_password:
            flash("New password must be different from your current password.", "danger")
            return render_template("auth/change_password.html", dashboard_url=dashboard_url)

        strength_errors = validate_password_strength(new_password)
        if strength_errors:
            flash(
                "Password is too weak. It must contain " + ", ".join(strength_errors) + ".",
                "danger",
            )
            return render_template("auth/change_password.html", dashboard_url=dashboard_url)

        current_user.set_password(new_password)
        db.session.commit()
        flash("Your password has been changed successfully.", "success")
        return redirect(url_for("auth.change_password"))

    return render_template("auth/change_password.html", dashboard_url=dashboard_url)


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been signed out successfully.", "info")
    return redirect(url_for("auth.login"))
