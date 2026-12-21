import sqlite3
from pathlib import Path

import click
from config import Config
from flask import Flask, render_template
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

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

    # Standard HTTP security headers
    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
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
        user_cols = [
            row[1] for row in db.session.execute(text("PRAGMA table_info(users)")).fetchall()
        ]
        if user_cols and "department" not in user_cols:
            db.session.execute(
                text(
                    "ALTER TABLE users ADD COLUMN department VARCHAR(120) DEFAULT 'Computer Science'"
                )
            )
            db.session.execute(
                text(
                    "UPDATE users SET department = 'Administration' "
                    "WHERE role = 'admin' AND department IS NULL"
                )
            )
            db.session.execute(
                text("UPDATE users SET department = 'Computer Science' WHERE department IS NULL")
            )
            db.session.commit()

        sess_cols = [
            row[1]
            for row in db.session.execute(
                text("PRAGMA table_info(attendance_sessions)")
            ).fetchall()
        ]
        if sess_cols and "is_allowed" not in sess_cols:
            db.session.execute(
                text("ALTER TABLE attendance_sessions ADD COLUMN is_allowed BOOLEAN NOT NULL DEFAULT 1")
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
