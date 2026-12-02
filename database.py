"""SQLite schema, connection handling and demo seed data for PVMS."""
import sqlite3
from datetime import datetime, timedelta, date

from flask import g, current_app
from werkzeug.security import generate_password_hash

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users(
    user_id TEXT PRIMARY KEY, name TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin','faculty','student','external')),
    email TEXT, pw_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    department TEXT, batch_year INTEGER);
CREATE TABLE IF NOT EXISTS projects(
    project_id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
    title_key TEXT NOT NULL UNIQUE, tech_stack TEXT, abstract TEXT,
    status TEXT NOT NULL DEFAULT 'Pending'
        CHECK(status IN ('Pending','Revise','Rejected','Accepted','Scheduled','Evaluated')),
    guide_id TEXT NOT NULL REFERENCES users(user_id), feedback TEXT,
    department TEXT, batch_year INTEGER, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS team_roster(
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    student_id TEXT NOT NULL UNIQUE REFERENCES users(user_id),
    PRIMARY KEY(project_id, student_id));
CREATE TABLE IF NOT EXISTS documents(
    doc_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    phase TEXT NOT NULL, filename TEXT NOT NULL, stored_name TEXT NOT NULL,
    size_bytes INTEGER NOT NULL, uploaded_by TEXT NOT NULL, uploaded_at TEXT NOT NULL,
    feedback TEXT);
CREATE TABLE IF NOT EXISTS phases(phase TEXT PRIMARY KEY, deadline TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS availability(
    user_id TEXT NOT NULL REFERENCES users(user_id), slot_date TEXT NOT NULL,
    slot TEXT NOT NULL, PRIMARY KEY(user_id, slot_date, slot));
CREATE TABLE IF NOT EXISTS viva_slots(
    slot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL UNIQUE REFERENCES projects(project_id),
    slot_date TEXT NOT NULL, slot TEXT NOT NULL, lab_id TEXT NOT NULL,
    internal_id TEXT NOT NULL REFERENCES users(user_id),
    external_id TEXT NOT NULL REFERENCES users(user_id),
    UNIQUE(slot_date, slot, lab_id));
CREATE TABLE IF NOT EXISTS rubric(
    rubric_id INTEGER PRIMARY KEY AUTOINCREMENT, criterion TEXT NOT NULL UNIQUE,
    max_marks REAL NOT NULL CHECK(max_marks > 0));
CREATE TABLE IF NOT EXISTS evaluations(
    eval_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    evaluator_id TEXT NOT NULL REFERENCES users(user_id),
    evaluator_type TEXT NOT NULL CHECK(evaluator_type IN ('internal','external')),
    scores_json TEXT NOT NULL, comments TEXT, total REAL NOT NULL, max_total REAL NOT NULL,
    submitted_at TEXT NOT NULL, UNIQUE(project_id, evaluator_id));
CREATE TABLE IF NOT EXISTS results(
    project_id INTEGER PRIMARY KEY REFERENCES projects(project_id),
    internal_pct REAL NOT NULL, external_pct REAL NOT NULL,
    final_score REAL NOT NULL, grade TEXT NOT NULL, locked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notifications(
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(user_id),
    message TEXT NOT NULL, created_at TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0);

-- FR6.3: scores and aggregated results are permanently locked at database level.
CREATE TRIGGER IF NOT EXISTS results_no_update BEFORE UPDATE ON results
BEGIN SELECT RAISE(ABORT, 'Result is permanently locked'); END;
CREATE TRIGGER IF NOT EXISTS results_no_delete BEFORE DELETE ON results
BEGIN SELECT RAISE(ABORT, 'Result is permanently locked'); END;
CREATE TRIGGER IF NOT EXISTS evals_no_update BEFORE UPDATE ON evaluations
BEGIN SELECT RAISE(ABORT, 'Evaluation is permanently locked'); END;
CREATE TRIGGER IF NOT EXISTS evals_no_delete BEFORE DELETE ON evaluations
BEGIN SELECT RAISE(ABORT, 'Evaluation is permanently locked'); END;
"""

DEFAULT_SETTINGS = {
    "max_team_size": "4",
    "max_file_mb": "10",
    "internal_weight": "50",          # % weight of internal guide marks in the final grade
    "viva_slots": "10:00-10:30,10:30-11:00,11:00-11:30,11:30-12:00,14:00-14:30,14:30-15:00",
    "labs": "LAB-1,LAB-2,LAB-3",
}
PHASES = ["Synopsis", "Mid-Term Report", "Final Report", "Source Code"]
RUBRIC = [("Problem Understanding", 10), ("Design & Methodology", 10),
          ("Implementation & Demo", 10), ("Documentation", 10), ("Viva / Q&A", 10)]


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_app(app):
    app.teardown_appcontext(close_db)


def init_db(seed=True):
    db = get_db()
    db.executescript(SCHEMA)
    for k, v in DEFAULT_SETTINGS.items():
        db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    if db.execute("SELECT COUNT(*) FROM rubric").fetchone()[0] == 0:
        db.executemany("INSERT INTO rubric(criterion,max_marks) VALUES(?,?)", RUBRIC)
    if db.execute("SELECT COUNT(*) FROM phases").fetchone()[0] == 0:
        far = (datetime.now() + timedelta(days=60)).strftime("%Y-%m-%dT23:59")
        db.executemany("INSERT INTO phases(phase,deadline) VALUES(?,?)", [(p, far) for p in PHASES])
    db.commit()
    if seed and db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        seed_demo(db)


_HASH_CACHE = {}


def _user(db, uid, name, role, pw, dept=None, batch=None):
    if pw not in _HASH_CACHE:                      # hash each distinct demo password once
        _HASH_CACHE[pw] = generate_password_hash(pw)
    db.execute("INSERT INTO users(user_id,name,role,email,pw_hash,department,batch_year) VALUES(?,?,?,?,?,?,?)",
               (uid, name, role, f"{uid.lower()}@example.edu", _HASH_CACHE[pw], dept, batch))


def seed_demo(db):
    """Demo accounts (password 'pass123'; admin uses 'admin123') and sample projects."""
    from services import submit_evaluation  # local import avoids a circular import
    _user(db, "admin", "System Administrator", "admin", "admin123")
    for uid, nm in [("F001", "Dr. Anita Sen"), ("F002", "Prof. Rahul Das"), ("F003", "Dr. Meera Iyer")]:
        _user(db, uid, nm, "faculty", "pass123", "CSE")
    for uid, nm in [("X001", "Dr. Suresh Rao"), ("X002", "Dr. Kavita Nair")]:
        _user(db, uid, nm, "external", "pass123", "External")
    for i, nm in enumerate(["Aarav Mehta", "Diya Sharma", "Kabir Nandi", "Isha Roy",
                            "Rohan Paul", "Sneha Ghosh", "Vikram Sinha", "Tara Bose"], 1):
        _user(db, f"S260{i}", nm, "student", "pass123", "CSE", 2026)
    for uid, nm in [("S2501", "Neel Dutta"), ("S2502", "Pooja Rao")]:
        _user(db, uid, nm, "student", "pass123", "CSE", 2025)

    now = datetime.now().isoformat(timespec="seconds")

    def proj(title, status, guide, members, batch, tech):
        cur = db.execute(
            "INSERT INTO projects(title,title_key,tech_stack,abstract,status,guide_id,department,batch_year,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (title, title.lower(), tech, f"{title}: demo abstract for the seeded project.", status, guide, "CSE", batch, now))
        pid = cur.lastrowid
        db.executemany("INSERT INTO team_roster(project_id,student_id) VALUES(?,?)", [(pid, m) for m in members])
        return pid

    proj("Smart Attendance Tracker", "Pending", "F001", ["S2601", "S2602"], 2026, "Python, Flask, SQLite")
    proj("Campus Event Portal", "Accepted", "F002", ["S2603", "S2604"], 2026, "Python, Django, MySQL")
    proj("Library Chatbot", "Accepted", "F001", ["S2605", "S2606"], 2026, "Python, NLP, React")
    old = proj("Hostel Allocation System", "Scheduled", "F003", ["S2501", "S2502"], 2025, "Java, Spring, Postgres")

    slots = [s for s in DEFAULT_SETTINGS["viva_slots"].split(",")]
    d = date.today() + timedelta(days=1)
    added = 0
    while added < 10:                                   # next 10 weekdays
        if d.weekday() < 5:
            for uid in ("F001", "F002", "F003", "X001", "X002"):
                db.executemany("INSERT INTO availability(user_id,slot_date,slot) VALUES(?,?,?)",
                               [(uid, d.isoformat(), s) for s in slots])
            added += 1
        d += timedelta(days=1)

    past = (date.today() - timedelta(days=30)).isoformat()
    db.execute("INSERT INTO viva_slots(project_id,slot_date,slot,lab_id,internal_id,external_id) VALUES(?,?,?,?,?,?)",
               (old, past, slots[0], "LAB-1", "F003", "X001"))
    db.commit()
    rubric = db.execute("SELECT rubric_id FROM rubric ORDER BY rubric_id").fetchall()
    submit_evaluation(db, old, "F003", {str(r[0]): v for r, v in zip(rubric, [8, 8, 8, 8, 8])}, "Solid work; good documentation.")
    submit_evaluation(db, old, "X001", {str(r[0]): v for r, v in zip(rubric, [9, 8, 8, 9, 8])}, "Good demo and clear answers.")
    db.commit()
