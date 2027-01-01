from datetime import datetime
from flask import Flask, request, session
from flask_session import Session
from .config import log
from .database import Database
from .models import User
from .scheduler import scheduler
from .oauth import oauth
from .routes import (
    admin_blueprint,
    basic_blueprint, 
    settings_blueprint, 
    project_blueprint, 
    object_blueprint, 
    api_project_bp, 
    api_integration_bp, 
    api_object_bp
)

app = Flask(__name__, template_folder='template')
app.config["SESSION_PERMANENT"] = False
app.config["SESSION_TYPE"] = "filesystem"
app.register_blueprint(basic_blueprint)
app.register_blueprint(admin_blueprint)
app.register_blueprint(settings_blueprint)
app.register_blueprint(project_blueprint)
app.register_blueprint(object_blueprint)
app.register_blueprint(api_project_bp)
app.register_blueprint(api_object_bp)
app.register_blueprint(api_integration_bp)
app.scheduler = scheduler
app.oauth = oauth
oauth.init_app(app)
Session(app)


@app.before_request
def refresh_session_user():
    """Revalidate the cached session user against live database state."""
    if request.endpoint == "static":
        return

    user = session.get("user")
    if user is None:
        return

    if not isinstance(user, User) or getattr(user, "id", None) is None:
        session.pop("user", None)
        session.pop("provider", None)
        return

    db = None
    try:
        db = Database()
        valid = user.reload_from_db(db, with_properties=False)
    except Exception as exc:
        log.warning("Failed to revalidate session user: %s", exc)
        session.pop("user", None)
        session.pop("provider", None)
        return
    finally:
        if db is not None:
            db.close()

    if not valid or user.deleted or user.is_system:
        session.pop("user", None)
        session.pop("provider", None)
        return

    session["user"] = user
    session.modified = True
