from pathlib import Path

import pytest

from app import server as server_module
from app.database import Database
from app.models import Property


@pytest.fixture()
def isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "database").mkdir()
    session_dir = tmp_path / "flask_session"
    session_dir.mkdir()

    # Point SQLite migrations to the repository's migrations directory.
    repo_root = Path(__file__).resolve().parent.parent
    (tmp_path / "database" / "migrations").symlink_to(
        repo_root / "database" / "migrations"
    )

    db = Database()
    db.initialize()
    db.c.execute(
        "INSERT INTO user (name, email, password, admin, deleted) VALUES (?, ?, ?, ?, ?)",
        ("Alice", "alice@example.com", Database.hash("alicepass"), 0, 0),
    )
    db.c.execute(
        "INSERT INTO user (name, email, password, admin, deleted) VALUES (?, ?, ?, ?, ?)",
        ("Boss", "boss@example.com", Database.hash("bosspass"), 1, 0),
    )
    db.commit()
    alice_id = db.c.execute(
        "SELECT id FROM user WHERE email = ?", ("alice@example.com",)
    ).fetchone()[0]
    boss_id = db.c.execute(
        "SELECT id FROM user WHERE email = ?", ("boss@example.com",)
    ).fetchone()[0]
    db.c.execute(
        "INSERT INTO user_property (key, value, user_id) VALUES (?, ?, ?)",
        (Property.API_KEY.value, "alice-secret-api-key", alice_id),
    )
    db.commit()
    db.close()

    flask_app = server_module.app
    flask_app.config["TESTING"] = True
    flask_app.config["SESSION_FILE_DIR"] = str(session_dir)
    if hasattr(flask_app, "session_interface") and hasattr(
        flask_app.session_interface, "cache"
    ):
        flask_app.session_interface.cache._path = str(session_dir)

    return {
        "app": flask_app,
        "alice_id": alice_id,
        "boss_id": boss_id,
    }


def _login(client, email: str, password: str):
    resp = client.post(
        "/login",
        data={"email": email, "password": password},
        follow_redirects=False,
    )
    assert resp.status_code == 302


def test_active_user_session_remains_valid(isolated_app):
    client = isolated_app["app"].test_client()
    _login(client, "alice@example.com", "alicepass")

    resp = client.get("/api/projects")
    assert resp.status_code == 200
    assert resp.get_json() == {"projects": []}


def test_soft_deleted_user_session_is_revoked(isolated_app):
    client = isolated_app["app"].test_client()
    _login(client, "alice@example.com", "alicepass")
    assert client.get("/api/projects").status_code == 200

    db = Database()
    db.c.execute("UPDATE user SET deleted = 1 WHERE id = ?", (isolated_app["alice_id"],))
    db.commit()
    db.close()

    api_resp = client.get("/api/projects")
    assert api_resp.status_code == 401

    web_resp = client.get("/projects", follow_redirects=False)
    assert web_resp.status_code == 302
    assert web_resp.headers["Location"].endswith("/")

    with client.session_transaction() as sess:
        assert "user" not in sess
        assert "provider" not in sess


def test_hard_deleted_user_session_is_revoked(isolated_app):
    client = isolated_app["app"].test_client()
    _login(client, "alice@example.com", "alicepass")

    db = Database()
    db.c.execute("DELETE FROM user WHERE id = ?", (isolated_app["alice_id"],))
    db.commit()
    db.close()

    assert client.get("/api/projects").status_code == 401


def test_demoted_admin_loses_admin_access_immediately(isolated_app):
    client = isolated_app["app"].test_client()
    _login(client, "boss@example.com", "bosspass")
    assert client.get("/admin/users").status_code == 200

    db = Database()
    db.c.execute("UPDATE user SET admin = 0 WHERE id = ?", (isolated_app["boss_id"],))
    db.commit()
    db.close()

    admin_resp = client.get("/admin/users", follow_redirects=False)
    assert admin_resp.status_code == 302
    assert admin_resp.headers["Location"].endswith("/")

    # Regular authenticated access still succeeds for the demoted non-deleted user.
    assert client.get("/api/projects").status_code == 200


def test_unrelated_oauth_session_keys_preserved_on_revocation(isolated_app):
    client = isolated_app["app"].test_client()
    _login(client, "alice@example.com", "alicepass")

    with client.session_transaction() as sess:
        sess["_state_github_test"] = "oauth-nonce-123"

    db = Database()
    db.c.execute("UPDATE user SET deleted = 1 WHERE id = ?", (isolated_app["alice_id"],))
    db.commit()
    db.close()

    assert client.get("/api/projects").status_code == 401
    with client.session_transaction() as sess:
        assert "user" not in sess
        assert "provider" not in sess
        assert sess.get("_state_github_test") == "oauth-nonce-123"


def test_anonymous_and_static_requests_skip_database(isolated_app, monkeypatch):
    client = isolated_app["app"].test_client()

    def _boom():
        raise AssertionError("refresh_session_user should not open Database")

    monkeypatch.setattr(server_module, "Database", _boom)

    assert client.get("/login").status_code == 200
    static_resp = client.get("/static/nonexistent.css")
    assert static_resp.status_code == 404


def test_api_key_authentication_unaffected_without_session(isolated_app):
    client = isolated_app["app"].test_client()
    headers = {"x-api-key": "alice-secret-api-key"}
    assert client.get("/api/projects", headers=headers).status_code == 200

    db = Database()
    db.c.execute("UPDATE user SET deleted = 1 WHERE id = ?", (isolated_app["alice_id"],))
    db.commit()
    db.close()

    assert client.get("/api/projects", headers=headers).status_code == 401


def test_database_failure_fails_closed(isolated_app, monkeypatch):
    client = isolated_app["app"].test_client()
    _login(client, "alice@example.com", "alicepass")

    def _fail_db():
        raise RuntimeError("sqlite unavailable")

    monkeypatch.setattr(server_module, "Database", _fail_db)

    assert client.get("/api/projects").status_code == 401
    with client.session_transaction() as sess:
        assert "user" not in sess
        assert "provider" not in sess


def test_logout_remains_idempotent(isolated_app):
    client = isolated_app["app"].test_client()
    _login(client, "alice@example.com", "alicepass")

    assert client.get("/logout", follow_redirects=False).status_code == 302
    assert client.get("/logout", follow_redirects=False).status_code == 302
    assert client.get("/api/projects").status_code == 401
