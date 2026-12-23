from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
login_manager = LoginManager()
login_manager.login_view = "auth.login"  # type: ignore[assignment]
login_manager.login_message = "Please sign in to access this page."
login_manager.login_message_category = "warning"
# Disable IP-hash session invalidation so rotating reverse-proxy / Vercel edge IPs never log users out
login_manager.session_protection = None  # type: ignore[assignment]
