import re
from datetime import timedelta

from flask import (
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import or_

from app.auth import auth_bp
from app.decorators import role_required
from app.extensions import db
from app.models import (
    CampusSettings,
    Department,
    EmailVerificationCode,
    Section,
    Semester,
    StudentRegistry,
    User,
    store_auth_session_snapshot,
    utc_now,
)
from app.services.email_service import (
    generate_verification_code,
    is_smtp_configured,
    send_verification_email,
)
from app.services.rate_limit import login_rate_limiter


def _normalize_roll_no(raw: str) -> str:
    return re.sub(r"\s+", "", (raw or "").strip()).upper()


def _is_valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or ""))


def _issue_email_otp(email: str, full_name: str = "") -> tuple[bool, str, bool, str]:
    """Create and send a fresh 6-digit OTP for `email`. Returns (ok, msg, via_smtp, code)."""
    clean_email = email.strip().lower()
    # Invalidate older unused codes for this email
    EmailVerificationCode.query.filter_by(
        email=clean_email, purpose="registration", is_used=False
    ).update({EmailVerificationCode.is_used: True}, synchronize_session=False)

    code = generate_verification_code()
    expiry_mins = int(current_app.config.get("EMAIL_OTP_EXPIRY_MINUTES", 10))
    otp = EmailVerificationCode(
        email=clean_email,
        code_hash="",
        purpose="registration",
        expires_at=utc_now() + timedelta(minutes=expiry_mins),
        attempts=0,
        is_used=False,
    )
    otp.set_code(code)
    db.session.add(otp)
    db.session.commit()

    ok, msg, via_smtp = send_verification_email(clean_email, full_name, code, current_app.config)
    return ok, msg, via_smtp, code


def _verify_email_otp(email: str, code: str, consume: bool = True) -> tuple[bool, str]:
    clean_email = (email or "").strip().lower()
    clean_code = (code or "").strip()
    if not clean_code or not re.match(r"^\d{6}$", clean_code):
        return False, "Please enter the valid 6-digit verification code."

    otp = (
        EmailVerificationCode.query.filter_by(
            email=clean_email, purpose="registration", is_used=False
        )
        .order_by(EmailVerificationCode.created_at.desc())
        .first()
    )
    if otp is None:
        return False, "No active verification code found for this email. Click 'Send Code' first."
    if otp.is_expired:
        otp.is_used = True
        db.session.commit()
        return False, "Verification code has expired. Please request a new code."
    if otp.attempts >= 5:
        otp.is_used = True
        db.session.commit()
        return False, "Too many invalid attempts. Please request a new verification code."

    if not otp.verify_code(clean_code):
        otp.attempts += 1
        db.session.commit()
        remaining = max(0, 5 - otp.attempts)
        return False, f"Incorrect verification code ({remaining} attempt(s) remaining)."

    if consume:
        otp.is_used = True
        db.session.commit()
    return True, "Email verified successfully."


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

        if user.role == "student" and not user.email_verified:
            ok, msg, via_smtp, code = _issue_email_otp(user.email, user.full_name)
            session["_pending_verify_email"] = user.email
            if not via_smtp and current_app.config.get("EMAIL_SHOW_DEV_CODE_WHEN_UNCONFIGURED", True):
                session["_dev_otp_preview"] = code
            else:
                session.pop("_dev_otp_preview", None)
            flash(
                "Please verify your email address before signing in. " + msg,
                "warning" if ok else "danger",
            )
            return redirect(url_for("auth.verify_email"))

        login_rate_limiter.reset_account(client_ip, identifier)
        login_user(user, remember=remember)
        store_auth_session_snapshot(user)
        flash(f"Welcome back, {user.full_name}!", "success")

        if user.role == "student" and not user.is_academic_profile_complete:
            flash("Please complete your academic profile before accessing the dashboard.", "info")
            return redirect(url_for("student.complete_profile"))

        next_page = request.args.get("next")
        if next_page and next_page.startswith("/") and not next_page.startswith("//"):
            return redirect(next_page)
        return redirect(url_for(_dashboard_endpoint_for_role(user.role)))

    return render_template("auth/login.html", identifier="")


@auth_bp.route("/send-verification-code", methods=["POST"])
def send_verification_code_api():
    """AJAX endpoint: generate and send a 6-digit email verification code during registration."""
    payload = request.get_json(silent=True) or request.form
    email = (payload.get("email") or "").strip().lower()
    full_name = (payload.get("full_name") or "").strip()
    roll_no = _normalize_roll_no(payload.get("student_roll_no") or "")

    if not _is_valid_email(email):
        return jsonify({"success": False, "message": "Please enter a valid university email address."}), 400

    if User.query.filter(User.email.ilike(email)).first():
        return (
            jsonify(
                {
                    "success": False,
                    "message": "This email is already registered. One student cannot register multiple times.",
                }
            ),
            409,
        )

    if roll_no:
        if User.query.filter(User.student_roll_no.ilike(roll_no)).first():
            return (
                jsonify(
                    {
                        "success": False,
                        "message": "This Registration Number is already registered. Multiple registrations are not allowed.",
                    }
                ),
                409,
            )
        reg_entry = StudentRegistry.query.filter(StudentRegistry.roll_no.ilike(roll_no)).first()
        if reg_entry and reg_entry.is_registered:
            return (
                jsonify(
                    {
                        "success": False,
                        "message": "This student is already marked registered in the Admin Excel sheet.",
                    }
                ),
                409,
            )

    ok, msg, via_smtp, code = _issue_email_otp(email, full_name)
    if not ok:
        return jsonify({"success": False, "message": msg}), 500

    resp = {
        "success": True,
        "message": msg,
        "delivered_via_smtp": via_smtp,
    }
    if not via_smtp and current_app.config.get("EMAIL_SHOW_DEV_CODE_WHEN_UNCONFIGURED", True):
        resp["dev_code"] = code
    return jsonify(resp)


@auth_bp.route("/verify-email-code", methods=["POST"])
def verify_email_code_api():
    """AJAX endpoint: verify the 6-digit code inline on the registration form."""
    payload = request.get_json(silent=True) or request.form
    email = (payload.get("email") or "").strip().lower()
    code = (payload.get("code") or "").strip()

    if not _is_valid_email(email):
        return jsonify({"success": False, "message": "Please enter a valid email address first."}), 400

    ok, msg = _verify_email_otp(email, code, consume=False)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    session["_verified_email"] = email
    return jsonify({"success": True, "message": msg})


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for(_dashboard_endpoint_for_role(current_user.role)))

    departments = Department.query.order_by(Department.code.asc()).all()
    semesters = Semester.query.order_by(Semester.number.asc()).all()
    sections = Section.query.order_by(Section.name.asc()).all()
    campus = CampusSettings.get_current(current_app.config)

    form_data = {
        "full_name": "",
        "student_roll_no": "",
        "email": "",
        "department_id": "",
        "semester_id": "",
        "section_id": "",
        "academic_session": "",
        "verification_code": "",
    }

    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        student_roll_no = _normalize_roll_no(request.form.get("student_roll_no") or "")
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        confirm_password = request.form.get("confirm_password") or ""
        department_id = request.form.get("department_id", type=int)
        semester_id = request.form.get("semester_id", type=int)
        section_id = request.form.get("section_id", type=int)
        academic_session = (request.form.get("academic_session") or "").strip()
        verification_code = (request.form.get("verification_code") or "").strip()

        form_data = {
            "full_name": full_name,
            "student_roll_no": student_roll_no,
            "email": email,
            "department_id": str(department_id or ""),
            "semester_id": str(semester_id or ""),
            "section_id": str(section_id or ""),
            "academic_session": academic_session,
            "verification_code": verification_code,
        }

        def _render_err(msg: str):
            flash(msg, "danger")
            return render_template(
                "auth/register.html",
                departments=departments,
                semesters=semesters,
                sections=sections,
                form_data=form_data,
                require_registry=campus.require_student_registry,
                smtp_configured=is_smtp_configured(current_app.config),
            )

        if not all([full_name, student_roll_no, email, password, confirm_password, academic_session]):
            return _render_err("All registration fields are required.")

        if not _is_valid_email(email):
            return _render_err("Please enter a valid university email address.")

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

        # Anti-duplicate check #1: existing User records (email or roll number)
        if User.query.filter(User.email.ilike(email)).first():
            return _render_err(
                "An account with this email address already exists. One student cannot register multiple times."
            )

        if User.query.filter(User.student_roll_no.ilike(student_roll_no)).first():
            return _render_err(
                "A student with this Registration Number is already registered. Multiple registrations are not allowed."
            )

        # Anti-duplicate check #2: Admin Excel Student Registry validation
        reg_by_roll = StudentRegistry.query.filter(
            StudentRegistry.roll_no.ilike(student_roll_no)
        ).first()
        reg_by_email = StudentRegistry.query.filter(
            StudentRegistry.email.ilike(email)
        ).first()

        if (reg_by_roll and reg_by_roll.is_registered) or (
            reg_by_email and reg_by_email.is_registered
        ):
            return _render_err(
                "This student is already marked as registered in the official Admin Excel sheet. Multiple registrations are blocked."
            )

        if reg_by_roll and reg_by_roll.email and reg_by_roll.email.lower() != email:
            return _render_err(
                "This Registration Number is linked to a different official university email in the Admin Excel sheet."
            )

        if reg_by_email and reg_by_email.roll_no.upper() != student_roll_no:
            return _render_err(
                "This email is linked to a different Registration Number in the Admin Excel sheet."
            )

        if campus.require_student_registry and reg_by_roll is None:
            return _render_err(
                "Your Registration Number is not found in the official student Excel sheet uploaded by Admin. Please contact Administration."
            )

        # Check email verification (either pre-verified inline or submitted 6-digit code)
        email_is_verified = False
        if verification_code:
            otp_ok, otp_msg = _verify_email_otp(email, verification_code, consume=True)
            if not otp_ok:
                return _render_err(otp_msg)
            email_is_verified = True
        elif session.get("_verified_email") == email:
            # Consume the verified OTP record if still open
            EmailVerificationCode.query.filter_by(
                email=email, purpose="registration", is_used=False
            ).update({EmailVerificationCode.is_used: True}, synchronize_session=False)
            email_is_verified = True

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
            email_verified=email_is_verified,
            status="active",
        )
        student.set_password(password)
        db.session.add(student)
        db.session.flush()

        # Sync with Admin Excel Student Registry (create or mark registered so student cannot register again)
        registry_entry = reg_by_roll or reg_by_email
        if registry_entry is not None:
            registry_entry.is_registered = True
            registry_entry.registered_user_id = student.id
            registry_entry.registered_at = utc_now()
            if not registry_entry.email:
                registry_entry.email = email
        else:
            db.session.add(
                StudentRegistry(
                    roll_no=student_roll_no,
                    full_name=full_name,
                    email=email,
                    department_code=dept.code,
                    semester_number=sem.number,
                    section_name=sec.name,
                    academic_session=academic_session,
                    is_registered=True,
                    registered_user_id=student.id,
                    registered_at=utc_now(),
                )
            )
        db.session.commit()
        session.pop("_verified_email", None)

        if not email_is_verified:
            ok, msg, via_smtp, code = _issue_email_otp(email, full_name)
            session["_pending_verify_email"] = email
            if not via_smtp and current_app.config.get("EMAIL_SHOW_DEV_CODE_WHEN_UNCONFIGURED", True):
                session["_dev_otp_preview"] = code
            else:
                session.pop("_dev_otp_preview", None)
            flash(
                "Account created! Enter the 6-digit verification code sent to your email to activate your account. "
                + msg,
                "info" if ok else "warning",
            )
            return redirect(url_for("auth.verify_email"))

        login_user(student)
        store_auth_session_snapshot(student)
        flash(
            f"Email verified & registration complete! Select and enroll in your {dept.code} — {sem.name} (Section {sec.name}) subjects.",
            "success",
        )
        return redirect(url_for("student.subjects"))

    return render_template(
        "auth/register.html",
        departments=departments,
        semesters=semesters,
        sections=sections,
        form_data=form_data,
        require_registry=campus.require_student_registry,
        smtp_configured=is_smtp_configured(current_app.config),
    )


@auth_bp.route("/verify-email", methods=["GET", "POST"])
def verify_email():
    if current_user.is_authenticated and getattr(current_user, "email_verified", True):
        return redirect(url_for(_dashboard_endpoint_for_role(current_user.role)))

    pending_email = (
        request.form.get("email")
        or request.args.get("email")
        or session.get("_pending_verify_email")
        or ""
    ).strip().lower()
    dev_otp_preview = session.get("_dev_otp_preview")

    if request.method == "POST":
        code = (request.form.get("verification_code") or "").strip()
        if not pending_email:
            flash("Please enter your registered university email address.", "danger")
            return render_template(
                "auth/verify_email.html",
                email=pending_email,
                dev_otp_preview=dev_otp_preview,
                smtp_configured=is_smtp_configured(current_app.config),
            )

        user = User.query.filter(User.email.ilike(pending_email)).first()
        if not user:
            flash("No pending account found for that email address.", "danger")
            return render_template(
                "auth/verify_email.html",
                email=pending_email,
                dev_otp_preview=dev_otp_preview,
                smtp_configured=is_smtp_configured(current_app.config),
            )

        ok, msg = _verify_email_otp(user.email, code, consume=True)
        if not ok:
            flash(msg, "danger")
            return render_template(
                "auth/verify_email.html",
                email=pending_email,
                dev_otp_preview=dev_otp_preview,
                smtp_configured=is_smtp_configured(current_app.config),
            )

        user.email_verified = True
        db.session.commit()
        session.pop("_pending_verify_email", None)
        session.pop("_dev_otp_preview", None)

        login_user(user)
        store_auth_session_snapshot(user)
        flash("Email verified successfully! Welcome to SmartAttend AI.", "success")
        if user.role == "student":
            return redirect(url_for("student.subjects"))
        return redirect(url_for(_dashboard_endpoint_for_role(user.role)))

    return render_template(
        "auth/verify_email.html",
        email=pending_email,
        dev_otp_preview=dev_otp_preview,
        smtp_configured=is_smtp_configured(current_app.config),
    )


@auth_bp.route("/verify-email/resend", methods=["POST"])
def resend_verification_email():
    email = (request.form.get("email") or session.get("_pending_verify_email") or "").strip().lower()
    if not email:
        flash("Please provide your email address to resend the verification code.", "danger")
        return redirect(url_for("auth.verify_email"))

    user = User.query.filter(User.email.ilike(email)).first()
    if not user:
        flash("No account found for that email address.", "danger")
        return redirect(url_for("auth.verify_email"))

    if user.email_verified:
        flash("Your email is already verified. Please sign in.", "info")
        return redirect(url_for("auth.login"))

    ok, msg, via_smtp, code = _issue_email_otp(user.email, user.full_name)
    session["_pending_verify_email"] = user.email
    if not via_smtp and current_app.config.get("EMAIL_SHOW_DEV_CODE_WHEN_UNCONFIGURED", True):
        session["_dev_otp_preview"] = code
    else:
        session.pop("_dev_otp_preview", None)
    flash(msg, "success" if ok else "danger")
    return redirect(url_for("auth.verify_email"))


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
    session.pop("_auth_snapshot", None)
    session.pop("_verified_email", None)
    session.pop("_pending_verify_email", None)
    session.pop("_dev_otp_preview", None)
    flash("You have been signed out successfully.", "info")
    return redirect(url_for("auth.login"))
