"""Business logic for the Project Viva Management System (PVMS).

Every function takes an open sqlite3 connection and raises ValidationError with the
exact user-facing message defined in the SRS error clauses.  Callers commit/rollback.
"""
import io
import json
import os
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone

from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

ALLOWED_EXT = {".pdf", ".zip"}
SLOT_RE = re.compile(r"^\d{2}:\d{2}-\d{2}:\d{2}$")
GRADE_BANDS = [(90, "O"), (80, "E"), (70, "A"), (60, "B"), (50, "C"), (40, "D"), (0, "F")]


class ValidationError(Exception):
    """A business-rule violation whose message is shown to the user."""


# ------------------------------------------------------------------ helpers
def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def get_setting(db, key, default=None):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key, value):
    db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))


def notify(db, user_ids, message):
    for uid in set(user_ids):
        db.execute("INSERT INTO notifications(user_id,message,created_at) VALUES(?,?,?)", (uid, message, now_iso()))


def team_ids(db, project_id):
    return [r["student_id"] for r in db.execute("SELECT student_id FROM team_roster WHERE project_id=?", (project_id,))]


def parse_list(text):
    return [t.strip() for t in re.split(r"[,\n;]+", text or "") if t.strip()]


# --------------------------------------------------------- FR1 authentication
def authenticate(db, user_id, password, role):
    u = db.execute("SELECT * FROM users WHERE user_id=?", ((user_id or "").strip(),)).fetchone()
    if not u or u["role"] != role or not check_password_hash(u["pw_hash"], password or ""):
        raise ValidationError("Invalid credentials")
    if not u["active"]:
        raise ValidationError("Account disabled")
    return u


# ----------------------------------------------- FR2 team & project registration
def _title_key(title):
    return re.sub(r"\s+", " ", title.strip()).lower()


def register_project(db, student_id, title, tech_stack, abstract, member_ids, guide_id):
    title, tech_stack, abstract = (title or "").strip(), (tech_stack or "").strip(), (abstract or "").strip()
    if not (title and tech_stack and abstract):
        raise ValidationError("Title, tech stack and abstract are required")
    members = []
    for m in [student_id] + [x.strip() for x in member_ids]:
        if m and m not in members:
            members.append(m)
    if len(members) > int(get_setting(db, "max_team_size", 4)):
        raise ValidationError("Maximum team size exceeded")
    for m in members:
        u = db.execute("SELECT role,active FROM users WHERE user_id=?", (m,)).fetchone()
        if not u or u["role"] != "student" or not u["active"]:
            raise ValidationError(f"Unknown or inactive student ID: {m}")
        if db.execute("SELECT 1 FROM team_roster WHERE student_id=?", (m,)).fetchone():
            raise ValidationError(f"Student {m} is already part of a team")
    guide = db.execute("SELECT 1 FROM users WHERE user_id=? AND role='faculty' AND active=1", (guide_id,)).fetchone()
    if not guide:
        raise ValidationError("Select a valid internal guide")
    if db.execute("SELECT 1 FROM projects WHERE title_key=?", (_title_key(title),)).fetchone():
        raise ValidationError("Duplicate project title")
    lead = db.execute("SELECT department,batch_year FROM users WHERE user_id=?", (student_id,)).fetchone()
    cur = db.execute(
        "INSERT INTO projects(title,title_key,tech_stack,abstract,status,guide_id,department,batch_year,created_at)"
        " VALUES(?,?,?,?,'Pending',?,?,?,?)",
        (title, _title_key(title), tech_stack, abstract, guide_id, lead["department"], lead["batch_year"], now_iso()))
    pid = cur.lastrowid
    db.executemany("INSERT INTO team_roster(project_id,student_id) VALUES(?,?)", [(pid, m) for m in members])
    notify(db, [guide_id], f"New project proposal awaiting your assessment: {title}")
    return pid


def get_student_project(db, student_id):
    return db.execute("SELECT p.* FROM projects p JOIN team_roster t ON t.project_id=p.project_id "
                      "WHERE t.student_id=?", (student_id,)).fetchone()


def resubmit_project(db, student_id, title, tech_stack, abstract):
    p = get_student_project(db, student_id)
    if not p or p["status"] != "Revise":
        raise ValidationError("Only proposals marked 'Revise' can be resubmitted")
    if not ((title or "").strip() and (tech_stack or "").strip() and (abstract or "").strip()):
        raise ValidationError("Title, tech stack and abstract are required")
    dup = db.execute("SELECT project_id FROM projects WHERE title_key=? AND project_id!=?",
                     (_title_key(title), p["project_id"])).fetchone()
    if dup:
        raise ValidationError("Duplicate project title")
    db.execute("UPDATE projects SET title=?,title_key=?,tech_stack=?,abstract=?,status='Pending' WHERE project_id=?",
               (title.strip(), _title_key(title), tech_stack.strip(), abstract.strip(), p["project_id"]))
    notify(db, [p["guide_id"]], f"Revised proposal resubmitted: {title.strip()}")


# ------------------------------------------------------ FR3 proposal assessment
DECISIONS = {"Accept": "Accepted", "Reject": "Rejected", "Revise": "Revise"}


def assess_proposal(db, faculty_id, project_id, decision, feedback):
    p = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not p or p["guide_id"] != faculty_id:
        raise ValidationError("You are not the internal guide of this project")
    if p["status"] != "Pending":
        raise ValidationError("This proposal is not awaiting assessment")
    if decision not in DECISIONS:
        raise ValidationError("Choose Accept, Reject or Revise")
    feedback = (feedback or "").strip()
    if decision == "Reject" and not feedback:
        raise ValidationError("Feedback required for rejected proposals.")
    db.execute("UPDATE projects SET status=?,feedback=? WHERE project_id=?", (DECISIONS[decision], feedback, project_id))
    msg = f"Your proposal '{p['title']}' was marked {DECISIONS[decision]}."
    notify(db, team_ids(db, project_id), msg + (f" Feedback: {feedback}" if feedback else ""))


# ------------------------------------------------------- FR4 document submission
def save_document(db, student_id, phase, file_storage, upload_dir):
    p = get_student_project(db, student_id)
    if not p:
        raise ValidationError("Register your team and project first")
    if p["status"] not in ("Accepted", "Scheduled"):
        raise ValidationError("Documents can be submitted only after the proposal is accepted")
    ph = db.execute("SELECT * FROM phases WHERE phase=?", (phase,)).fetchone()
    if not ph:
        raise ValidationError("Select a valid submission phase")
    if ph["deadline"] and datetime.now() > datetime.fromisoformat(ph["deadline"]):
        raise ValidationError("Submission deadline passed")
    if not file_storage or not file_storage.filename:
        raise ValidationError("Choose a file to upload")
    name = secure_filename(file_storage.filename)
    if os.path.splitext(name)[1].lower() not in ALLOWED_EXT:
        raise ValidationError("Only PDF or ZIP files are allowed")
    file_storage.stream.seek(0, os.SEEK_END)
    size = file_storage.stream.tell()
    file_storage.stream.seek(0)
    if size > float(get_setting(db, "max_file_mb", 10)) * 1024 * 1024:
        raise ValidationError("File size limit exceeded")
    stored = f"{uuid.uuid4().hex}_{name}"
    os.makedirs(upload_dir, exist_ok=True)
    file_storage.save(os.path.join(upload_dir, stored))
    db.execute("INSERT INTO documents(project_id,phase,filename,stored_name,size_bytes,uploaded_by,uploaded_at)"
               " VALUES(?,?,?,?,?,?,?)", (p["project_id"], phase, name, stored, size, student_id, now_iso()))
    notify(db, [p["guide_id"]], f"New {phase} document uploaded for '{p['title']}'")


# --------------------------------------------------------- FR5 viva scheduling
def _lookup(db, uid):
    return db.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()


def examiner_free(db, uid, d, slot):
    """Return None if the examiner can take the slot, otherwise the reason."""
    u = _lookup(db, uid)
    name = u["name"] if u else uid
    if not db.execute("SELECT 1 FROM availability WHERE user_id=? AND slot_date=? AND slot=?", (uid, d, slot)).fetchone():
        return f"{name} has not marked {d} {slot} as available"
    if db.execute("SELECT 1 FROM viva_slots WHERE slot_date=? AND slot=? AND (internal_id=? OR external_id=?)",
                  (d, slot, uid, uid)).fetchone():
        return f"{name} already has a viva at {d} {slot}"
    return None


def check_slot(db, project_id, d, slot, lab, internal_id, external_id):
    p = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if not p or p["status"] != "Accepted":
        raise ValidationError("Only accepted projects without a viva slot can be scheduled")
    if not SLOT_RE.match(slot or ""):
        raise ValidationError("Invalid time slot format (use HH:MM-HH:MM)")
    try:
        date.fromisoformat(d)
    except (TypeError, ValueError):
        raise ValidationError("Invalid date")
    if not lab:
        raise ValidationError("Lab room ID is required")
    ext = _lookup(db, external_id)
    if not ext or ext["role"] != "external" or not ext["active"]:
        raise ValidationError("Select a valid external examiner")
    if db.execute("SELECT 1 FROM viva_slots WHERE slot_date=? AND slot=? AND lab_id=?", (d, slot, lab)).fetchone():
        raise ValidationError(f"Resource double-booked: {lab} is already booked on {d} at {slot}")
    for uid in (internal_id, external_id):
        why = examiner_free(db, uid, d, slot)
        if why:
            raise ValidationError(f"Examiner unavailable: {why}")


def create_slot(db, project_id, d, slot, lab, external_id):
    p = db.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
    if p is None:
        raise ValidationError("Project not found")
    check_slot(db, project_id, d, slot, lab, p["guide_id"], external_id)
    try:
        cur = db.execute("INSERT INTO viva_slots(project_id,slot_date,slot,lab_id,internal_id,external_id)"
                         " VALUES(?,?,?,?,?,?)", (project_id, d, slot, lab, p["guide_id"], external_id))
    except sqlite3.IntegrityError:
        raise ValidationError("Resource double-booked: slot already taken")
    db.execute("UPDATE projects SET status='Scheduled' WHERE project_id=?", (project_id,))
    msg = f"Viva for '{p['title']}' scheduled on {d} at {slot} in {lab}. Calendar invite available (.ics)."
    notify(db, team_ids(db, project_id) + [p["guide_id"], external_id], msg)
    return cur.lastrowid


def auto_schedule(db, start, end, slots, labs, skip_weekends=True):
    """Greedy conflict-free allocation. Returns (scheduled_titles, unscheduled_titles)."""
    try:
        start, end = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        raise ValidationError("Invalid date")
    if end < start or (end - start).days > 60:
        raise ValidationError("Date range must be 0-60 days and end after start")
    if not slots or not labs:
        raise ValidationError("Provide at least one time slot and one lab room ID")
    if any(not SLOT_RE.match(s) for s in slots):
        raise ValidationError("Invalid time slot format (use HH:MM-HH:MM)")
    externals = [r["user_id"] for r in db.execute("SELECT user_id FROM users WHERE role='external' AND active=1 ORDER BY user_id")]
    if not externals:
        raise ValidationError("Examiner unavailable: no external examiners configured")
    ok, failed = [], []
    projects = db.execute("SELECT * FROM projects WHERE status='Accepted' ORDER BY project_id").fetchall()
    for p in projects:
        placed, d = False, start
        while d <= end and not placed:
            if not (skip_weekends and d.weekday() >= 5):
                for slot in slots:
                    if examiner_free(db, p["guide_id"], d.isoformat(), slot):
                        continue
                    cands = [e for e in externals if not examiner_free(db, e, d.isoformat(), slot)]
                    cands.sort(key=lambda e: db.execute("SELECT COUNT(*) FROM viva_slots WHERE external_id=?", (e,)).fetchone()[0])
                    labs_free = [l for l in labs if not db.execute(
                        "SELECT 1 FROM viva_slots WHERE slot_date=? AND slot=? AND lab_id=?", (d.isoformat(), slot, l)).fetchone()]
                    if cands and labs_free:
                        create_slot(db, p["project_id"], d.isoformat(), slot, labs_free[0], cands[0])
                        placed = True
                        break
            d += timedelta(days=1)
        (ok if placed else failed).append(p["title"])
    return ok, failed


def clear_schedule(db):
    """Remove viva slots of projects that have not been evaluated yet."""
    rows = db.execute("SELECT v.project_id FROM viva_slots v JOIN projects p USING(project_id) WHERE p.status='Scheduled'"
                      " AND NOT EXISTS (SELECT 1 FROM evaluations e WHERE e.project_id=v.project_id)").fetchall()
    for r in rows:
        db.execute("DELETE FROM viva_slots WHERE project_id=?", (r["project_id"],))
        db.execute("UPDATE projects SET status='Accepted' WHERE project_id=?", (r["project_id"],))
    return len(rows)


def add_availability(db, user_id, d, slots):
    try:
        date.fromisoformat(d)
    except (TypeError, ValueError):
        raise ValidationError("Invalid date")
    if not slots:
        raise ValidationError("Select at least one time slot")
    for s in slots:
        db.execute("INSERT OR IGNORE INTO availability(user_id,slot_date,slot) VALUES(?,?,?)", (user_id, d, s))


def ics_for_slots(db, slot_rows):
    def esc(s):
        return str(s).replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//PVMS//Viva Schedule//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for s in slot_rows:
        p = db.execute("SELECT title FROM projects WHERE project_id=?", (s["project_id"],)).fetchone()
        t0, t1 = s["slot"].split("-")
        day = s["slot_date"].replace("-", "")
        people = [_lookup(db, s["internal_id"])["name"], _lookup(db, s["external_id"])["name"]]
        lines += ["BEGIN:VEVENT", f"UID:pvms-slot-{s['slot_id']}@pvms.local",
                  f"DTSTAMP:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
                  f"DTSTART:{day}T{t0.replace(':', '')}00", f"DTEND:{day}T{t1.replace(':', '')}00",
                  f"SUMMARY:{esc('Project Viva: ' + p['title'])}", f"LOCATION:{esc(s['lab_id'])}",
                  f"DESCRIPTION:{esc('Examiners: ' + ', '.join(people))}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


# ------------------------------------------------------------ FR6 grading entry
def grade_for(score):
    return next(g for lim, g in GRADE_BANDS if score >= lim)


def submit_evaluation(db, project_id, evaluator_id, scores, comments=""):
    slot = db.execute("SELECT * FROM viva_slots WHERE project_id=?", (project_id,)).fetchone()
    if not slot or evaluator_id not in (slot["internal_id"], slot["external_id"]):
        raise ValidationError("Unauthorized evaluator")
    if db.execute("SELECT 1 FROM evaluations WHERE project_id=? AND evaluator_id=?", (project_id, evaluator_id)).fetchone():
        raise ValidationError("Evaluation already submitted and permanently locked")
    rubric = db.execute("SELECT * FROM rubric ORDER BY rubric_id").fetchall()
    if not rubric:
        raise ValidationError("No rubric configured by the administrator")
    parsed, total = [], 0.0
    if any(str(scores.get(str(r["rubric_id"]), "")).strip() == "" for r in rubric):
        raise ValidationError("Incomplete rubric fields")
    for r in rubric:
        try:
            v = float(scores[str(r["rubric_id"])])
        except (TypeError, ValueError):
            raise ValidationError(f"Invalid score for {r['criterion']}")
        if not 0 <= v <= r["max_marks"]:
            raise ValidationError(f"Score for {r['criterion']} must be between 0 and {r['max_marks']:g}")
        parsed.append({"criterion": r["criterion"], "score": v, "max": r["max_marks"]})
        total += v
    etype = "internal" if evaluator_id == slot["internal_id"] else "external"
    db.execute("INSERT INTO evaluations(project_id,evaluator_id,evaluator_type,scores_json,comments,total,max_total,submitted_at)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (project_id, evaluator_id, etype, json.dumps(parsed), (comments or "").strip(), total,
                sum(r["max_marks"] for r in rubric), now_iso()))
    _aggregate(db, project_id)


def _aggregate(db, project_id):
    ev = {r["evaluator_type"]: r for r in db.execute("SELECT * FROM evaluations WHERE project_id=?", (project_id,))}
    if "internal" not in ev or "external" not in ev:
        return
    ip = ev["internal"]["total"] / ev["internal"]["max_total"] * 100
    ep = ev["external"]["total"] / ev["external"]["max_total"] * 100
    w = float(get_setting(db, "internal_weight", 50)) / 100
    final = round(w * ip + (1 - w) * ep, 2)
    db.execute("INSERT INTO results(project_id,internal_pct,external_pct,final_score,grade,locked_at) VALUES(?,?,?,?,?,?)",
               (project_id, round(ip, 2), round(ep, 2), final, grade_for(final), now_iso()))
    db.execute("UPDATE projects SET status='Evaluated' WHERE project_id=?", (project_id,))
    p = db.execute("SELECT title FROM projects WHERE project_id=?", (project_id,)).fetchone()
    notify(db, team_ids(db, project_id), f"Final grade published for '{p['title']}': {final} ({grade_for(final)})")


# ------------------------------------------------------- FR7 report generation
def report_rows(db, batch_year, department):
    try:
        batch_year = int(batch_year)
    except (TypeError, ValueError):
        raise ValidationError("Select a valid batch year")
    projects = db.execute("SELECT * FROM projects WHERE batch_year=? AND department=? AND status!='Rejected' ORDER BY project_id",
                          (batch_year, department)).fetchall()
    if not projects:
        raise ValidationError("No projects found for the selected batch and department")
    pending = [p for p in projects if p["status"] != "Evaluated"]
    if pending:
        raise ValidationError(f"Cannot generate: Pending project evaluations. ({len(pending)} project(s) not yet evaluated)")
    rows = []
    for p in projects:
        r = db.execute("SELECT * FROM results WHERE project_id=?", (p["project_id"],)).fetchone()
        team = db.execute("SELECT u.user_id,u.name FROM team_roster t JOIN users u ON u.user_id=t.student_id "
                          "WHERE t.project_id=? ORDER BY u.user_id", (p["project_id"],)).fetchall()
        guide = _lookup(db, p["guide_id"])["name"]
        rows.append([p["project_id"], p["title"], "; ".join(f"{t['user_id']} {t['name']}" for t in team), guide,
                     r["internal_pct"], r["external_pct"], r["final_score"], r["grade"]])
    return rows


REPORT_HEAD = ["Project ID", "Title", "Team", "Internal Guide", "Internal %", "External %", "Final Score", "Grade"]


def build_xlsx(rows, batch_year, department):
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment
    wb = Workbook()
    ws = wb.active
    ws.title = "Grade Sheet"
    ws.append([f"Final Viva Grade Sheet - {department} - Batch {batch_year}"])
    ws["A1"].font = Font(bold=True, size=13, name="Arial")
    ws.append(REPORT_HEAD)
    for c in ws[2]:
        c.font = Font(bold=True, name="Arial")
    for r in rows:
        ws.append(r)
    for col, w in zip("ABCDEFGH", (11, 32, 46, 20, 11, 11, 12, 8)):
        ws.column_dimensions[col].width = w
    for row in ws.iter_rows(min_row=3):
        row[2].alignment = Alignment(wrap_text=True, vertical="top")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_pdf(rows, batch_year, department):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer
    st = getSampleStyleSheet()
    cell = st["BodyText"]
    cell.fontSize = 8
    cell.leading = 10
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=30, bottomMargin=30)
    data = [REPORT_HEAD] + [[Paragraph(str(c), cell) if i in (1, 2) else c for i, c in enumerate(r)] for r in rows]
    t = Table(data, repeatRows=1, colWidths=[50, 170, 220, 90, 55, 55, 55, 40])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f3a5f")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                           ("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    doc.build([Paragraph(f"Final Viva Grade Sheet &ndash; {department} &ndash; Batch {batch_year}", st["Title"]),
               Paragraph(f"Generated on {datetime.now():%d %b %Y %H:%M}", st["Normal"]), Spacer(1, 10), t])
    return buf.getvalue()


# ----------------------------------------------------------------- admin config
def add_user(db, user_id, name, role, password, department, batch_year):
    from werkzeug.security import generate_password_hash
    user_id, name = (user_id or "").strip(), (name or "").strip()
    if not (user_id and name and password):
        raise ValidationError("User ID, name and password are required")
    if role not in ("admin", "faculty", "student", "external"):
        raise ValidationError("Invalid role")
    if len(password) < 6:
        raise ValidationError("Password must be at least 6 characters")
    if db.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone():
        raise ValidationError("User ID already exists")
    by = int(batch_year) if str(batch_year or "").isdigit() else None
    db.execute("INSERT INTO users(user_id,name,role,email,pw_hash,department,batch_year) VALUES(?,?,?,?,?,?,?)",
               (user_id, name, role, f"{user_id.lower()}@example.edu", generate_password_hash(password),
                (department or "").strip() or None, by))


def save_rubric(db, names, maxes):
    items = []
    for n, m in zip(names, maxes):
        n = (n or "").strip()
        if not n:
            continue
        try:
            m = float(m)
        except ValueError:
            raise ValidationError(f"Invalid maximum marks for {n}")
        if m <= 0:
            raise ValidationError("Maximum marks must be positive")
        items.append((n, m))
    if not items:
        raise ValidationError("At least one rubric criterion is required")
    if db.execute("SELECT 1 FROM evaluations").fetchone():
        raise ValidationError("Rubric cannot be changed after evaluations have been submitted")
    db.execute("DELETE FROM rubric")
    db.executemany("INSERT INTO rubric(criterion,max_marks) VALUES(?,?)", items)
