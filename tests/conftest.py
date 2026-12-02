import io
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import database  # noqa: E402
from app import create_app  # noqa: E402

ROLE = {"A": "admin", "a": "admin", "F": "faculty", "X": "external", "S": "student"}


class Client:
    """Thin wrapper around Flask's test client that handles the CSRF token."""

    def __init__(self, app):
        self.app, self.c = app, app.test_client()
        self._csrf()

    def _csrf(self):
        with self.c.session_transaction() as s:
            s["csrf"] = "tok"

    def login(self, uid, pw=None, role=None):
        pw = pw or ("admin123" if uid == "admin" else "pass123")
        r = self.c.post("/login", data={"user_id": uid, "password": pw, "role": role or ROLE[uid[0]],
                                        "csrf_token": "tok"}, follow_redirects=True)
        self._csrf()
        return r

    def post(self, url, files=None, **data):
        data["csrf_token"] = "tok"
        if url == "/logout":
            r = self.c.post(url, data=data, follow_redirects=True)
            self._csrf()               # the login page issues a fresh token, as a browser would
            return r
        if files:
            data.update(files)
            return self.c.post(url, data=data, content_type="multipart/form-data", follow_redirects=True)
        return self.c.post(url, data=data, follow_redirects=True)

    def get(self, url, **kw):
        return self.c.get(url, follow_redirects=kw.pop("follow", True))

    def text(self, r):
        return r.get_data(as_text=True)


@pytest.fixture
def app(tmp_path):
    return create_app({"DATABASE": str(tmp_path / "t.db"), "UPLOAD_DIR": str(tmp_path / "up"),
                       "TESTING": True, "SECRET_KEY": "test"})


@pytest.fixture
def client(app):
    return Client(app)


@pytest.fixture
def q(app):
    """Run a read query against the test database."""
    def run(sql, *args):
        with app.app_context():
            return database.get_db().execute(sql, args).fetchall()
    return run


@pytest.fixture
def run_sql(app):
    def run(sql, *args):
        with app.app_context():
            db = database.get_db()
            db.execute(sql, args)
            db.commit()
    return run


def pdf(size=100):
    return (io.BytesIO(b"%PDF-1.4 " + b"x" * size), "report.pdf")


def window():
    return (date.today() + timedelta(days=1)).isoformat(), (date.today() + timedelta(days=14)).isoformat()
