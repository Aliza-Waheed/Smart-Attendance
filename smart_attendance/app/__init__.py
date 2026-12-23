import sqlite3
from pathlib import Path

import click
from config import Config
from flask import Flask, render_template, request
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from werkzeug.middleware.proxy_fix import ProxyFix

from app.decorators import get_csrf_token, validate_csrf
from app.extensions import db, login_manager
from app.models import CampusSettings
from app.seed import seed_initial_data
from app.time_utils import format_pkt, pkt_now


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
    """Enforce SQLite FOREIGN KEY constraints on every database connection."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def create_app(config_class=Config) -> Flask:
    instance_dir = getattr(config_class, "INSTANCE_DIR", None)
    app = (
        Flask(__name__, instance_path=str(instance_dir), instance_relative_config=True)
        if instance_dir is not None
        else Flask(__name__, instance_relative_config=True)
    )
    app.config.from_object(config_class)

    # Trust reverse proxy headers (HTTPS scheme, client IP, host) on Vercel / cloud proxies
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)  # type: ignore[assignment]

    # Ensure instance and restricted face_data directories exist
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    Path(app.config["FACE_DATA_DIR"]).mkdir(parents=True, exist_ok=True)

    # Initialize extensions
    db.init_app(app)
    login_manager.init_app(app)

    # Register blueprints
    from app.admin import admin_bp
    from app.attendance import attendance_bp
    from app.auth import auth_bp
    from app.student import student_bp
    from app.teacher import teacher_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(teacher_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(attendance_bp)

    # CSRF validation on state-changing requests
    app.before_request(validate_csrf)

    # Standard HTTP security & cache-control headers (never cache dynamic auth pages on CDN)
    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if not request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
            response.headers["Pragma"] = "no-cache"
        return response

    # Template helpers & PKT (Asia/Karachi) Jinja2 filters
    @app.template_filter("pkt_datetime")
    def pkt_datetime_filter(dt):
        return format_pkt(dt, "%Y-%m-%d %H:%M:%S PKT")

    @app.template_filter("pkt_short")
    def pkt_short_filter(dt):
        return format_pkt(dt, "%Y-%m-%d %H:%M PKT")

    @app.template_filter("pkt_time")
    def pkt_time_filter(dt):
        return format_pkt(dt, "%H:%M:%S PKT")

    @app.template_filter("pkt_date")
    def pkt_date_filter(dt):
        return format_pkt(dt, "%Y-%m-%d")

    @app.context_processor
    def inject_globals():
        return {
            "csrf_token": get_csrf_token,
            "current_year": pkt_now().year,
            "campus_name": app.config.get("CAMPUS_NAME", "University Campus"),
        }

    # Custom error pages
    @app.errorhandler(400)
    def bad_request(error):
        return render_template("errors/400.html", error=error), 400

    @app.errorhandler(403)
    def forbidden(error):
        return render_template("errors/403.html", error=error), 403

    @app.errorhandler(404)
    def not_found(error):
        return render_template("errors/404.html", error=error), 404

    # CLI commands
    @app.cli.command("init-db")
    def init_db_command():
        """Create all database tables and ensure default admin account exists."""
        db.create_all()
        summary = seed_initial_data(app.config, include_demo_data=True)
        click.echo(f"Database initialized. Seed summary: {summary}")

    @app.cli.command("seed-admin")
    def seed_admin_command():
        """Ensure only the default admin account and campus settings exist."""
        db.create_all()
        summary = seed_initial_data(app.config, include_demo_data=False)
        click.echo(f"Admin check complete: {summary}")

    def _ensure_schema_columns():
        """Non-destructively add new columns to existing SQLite tables if missing."""
        if not str(app.config.get("SQLALCHEMY_DATABASE_URI", "")).startswith("sqlite"):
            return

        def add_missing(table: str, specs: list[tuple[str, str]]) -> bool:
            cols = {
                row[1]
                for row in db.session.execute(text(f"PRAGMA table_info({table})")).fetchall()
            }
            if not cols:
                return False
            changed = False
            for col_name, col_ddl in specs:
                if col_name not in cols:
                    db.session.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_ddl}"))
                    changed = True
            return changed

        changed_users = add_missing(
            "users",
            [
                ("department", "VARCHAR(120) DEFAULT 'Computer Science'"),
                ("department_id", "INTEGER"),
                ("semester_id", "INTEGER"),
                ("section_id", "INTEGER"),
                ("academic_session", "VARCHAR(32) DEFAULT '2022-2026'"),
                ("profile_completed", "BOOLEAN NOT NULL DEFAULT 1"),
                ("email_verified", "BOOLEAN NOT NULL DEFAULT 1"),
            ],
        )
        if changed_users:
            db.session.execute(
                text(
                    "UPDATE users SET department = 'Administration' "
                    "WHERE role = 'admin' AND department IS NULL"
                )
            )
            db.session.execute(
                text("UPDATE users SET department = 'Computer Science' WHERE department IS NULL")
            )

        add_missing(
            "courses",
            [
                ("department_id", "INTEGER"),
                ("semester_id", "INTEGER"),
                ("section_id", "INTEGER"),
                ("classroom_id", "INTEGER"),
            ],
        )
        add_missing(
            "attendance_sessions",
            [
                ("is_allowed", "BOOLEAN NOT NULL DEFAULT 1"),
                ("classroom_id", "INTEGER"),
                ("attendance_opens_at", "DATETIME"),
                ("qr_rotation_seconds", "INTEGER NOT NULL DEFAULT 25"),
            ],
        )
        add_missing(
            "attendance_records",
            [
                ("gps_accuracy_meters", "FLOAT"),
                ("device_info", "VARCHAR(255)"),
                ("qr_token_used", "VARCHAR(64)"),
                ("updated_by_id", "INTEGER"),
                ("updated_reason", "VARCHAR(300)"),
                ("updated_at", "DATETIME"),
            ],
        )
        add_missing(
            "campus_settings",
            [
                ("require_student_registry", "BOOLEAN NOT NULL DEFAULT 0"),
            ],
        )
        add_missing(
            "attendance_audit_logs",
            [
                ("gps_accuracy_meters", "FLOAT"),
                ("latitude", "FLOAT"),
                ("longitude", "FLOAT"),
                ("device_info", "VARCHAR(255)"),
                ("is_suspicious", "BOOLEAN NOT NULL DEFAULT 0"),
            ],
        )
        db.session.commit()

    # Auto-initialize tables and default demo data on first non-testing startup
    if not app.config.get("TESTING"):
        with app.app_context():
            db.create_all()
            _ensure_schema_columns()
            seed_initial_data(app.config, include_demo_data=True)
            CampusSettings.get_current(app.config)

    return app
