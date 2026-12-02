"""Automated test suite. Test names embed the Test-Plan ID (TC_<AREA>_<NN>)."""
import io
import sqlite3
from datetime import date, timedelta

import pytest
from openpyxl import load_workbook

from tests.conftest import pdf, window

# ============================================================ FR1 authentication
def test_TC_FR1_01_valid_login_redirects_by_role(client):
    for uid, marker in [("admin", "Admin Dashboard"), ("F001", "Proposal assessment"),
                        ("X001", "Assigned vivas"), ("S2601", "Student Dashboard")]:
        assert marker in client.text(client.login(uid))
        client.post("/logout")


def test_TC_FR1_02_wrong_password(client):
    assert "Invalid credentials" in client.text(client.login("S2601", "nope"))


def test_TC_FR1_03_wrong_role_selected(client):
    assert "Invalid credentials" in client.text(client.login("S2601", role="faculty"))


def test_TC_FR1_04_disabled_account(client, run_sql):
    run_sql("UPDATE users SET active=0 WHERE user_id='S2601'")
    assert "Account disabled" in client.text(client.login("S2601"))


def test_TC_FR1_05_unauthenticated_redirected(client):
    r = client.get("/admin", follow=False)
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_TC_FR1_06_role_isolation(client):
    client.login("S2601")
    assert client.get("/admin").status_code == 403
    assert client.get("/faculty").status_code == 403


def test_TC_FR1_07_csrf_required(app):
    c = app.test_client()
    assert c.post("/login", data={"user_id": "admin", "password": "admin123", "role": "admin"}).status_code == 400


# ================================================ FR2 team & project registration
def reg(client, **kw):
    d = dict(title="Smart Parking", tech_stack="Python", abstract="Finds parking.", members="S2608", guide_id="F001")
    d.update(kw)
    return client.text(client.post("/student/register", **d))


def test_TC_FR2_01_register_success(client, q):
    client.login("S2607")
    assert "Project registered" in reg(client)
    p = q("SELECT * FROM projects WHERE title='Smart Parking'")[0]
    assert p["status"] == "Pending" and p["guide_id"] == "F001" and p["batch_year"] == 2026
    assert {r[0] for r in q("SELECT student_id FROM team_roster WHERE project_id=?", p["project_id"])} == {"S2607", "S2608"}
    assert q("SELECT 1 FROM notifications WHERE user_id='F001' AND message LIKE '%Smart Parking%'")


def test_TC_FR2_02_duplicate_title(client):
    client.login("S2607")
    assert "Duplicate project title" in reg(client, title="  campus   EVENT portal ")


def test_TC_FR2_03_max_team_size(client, run_sql):
    run_sql("UPDATE settings SET value='1' WHERE key='max_team_size'")
    client.login("S2607")
    assert "Maximum team size exceeded" in reg(client)


def test_TC_FR2_04_member_already_in_team(client):
    client.login("S2607")
    assert "already part of a team" in reg(client, members="S2601")


def test_TC_FR2_05_unknown_member(client):
    client.login("S2607")
    assert "Unknown or inactive student ID: S9999" in reg(client, members="S9999")


def test_TC_FR2_06_missing_fields(client):
    client.login("S2607")
    assert "required" in reg(client, abstract="  ")


# ======================================================== FR3 proposal assessment
def test_TC_FR3_01_accept_notifies_team(client, q):
    client.login("F001")
    client.post("/faculty/assess/1", decision="Accept", feedback="")
    assert q("SELECT status FROM projects WHERE project_id=1")[0][0] == "Accepted"
    assert len(q("SELECT 1 FROM notifications WHERE message LIKE '%Smart Attendance Tracker%Accepted%'")) == 2


def test_TC_FR3_02_reject_requires_feedback(client, q):
    client.login("F001")
    assert "Feedback required for rejected proposals." in client.text(client.post("/faculty/assess/1", decision="Reject", feedback=" "))
    assert q("SELECT status FROM projects WHERE project_id=1")[0][0] == "Pending"


def test_TC_FR3_03_reject_with_feedback(client, q):
    client.login("F001")
    client.post("/faculty/assess/1", decision="Reject", feedback="Out of scope")
    row = q("SELECT status,feedback FROM projects WHERE project_id=1")[0]
    assert (row[0], row[1]) == ("Rejected", "Out of scope")


def test_TC_FR3_04_revise_and_resubmit(client, q):
    client.login("F001")
    client.post("/faculty/assess/1", decision="Revise", feedback="Narrow the scope")
    client.post("/logout")
    client.login("S2601")
    assert "Revise" in client.text(client.get("/student"))
    client.post("/student/register", title="Smart Attendance Tracker v2", tech_stack="Python", abstract="Narrower.")
    assert q("SELECT status,title FROM projects WHERE project_id=1")[0][:] == ("Pending", "Smart Attendance Tracker v2")


def test_TC_FR3_05_only_own_guide_may_assess(client, q):
    client.login("F002")
    assert "not the internal guide" in client.text(client.post("/faculty/assess/1", decision="Accept", feedback=""))
    assert q("SELECT status FROM projects WHERE project_id=1")[0][0] == "Pending"


# ======================================================== FR4 document submission
def upload(client, phase="Synopsis", f=None):
    return client.text(client.post("/student/documents", phase=phase, files={"file": f or pdf()}))


def test_TC_FR4_01_upload_recorded_with_timestamp(client, q, app):
    client.login("S2603")
    assert "Document uploaded" in upload(client)
    d = q("SELECT * FROM documents")[0]
    assert d["project_id"] == 2 and d["phase"] == "Synopsis" and d["uploaded_at"]
    import os
    assert os.path.exists(os.path.join(app.config["UPLOAD_DIR"], d["stored_name"]))


def test_TC_FR4_02_file_size_limit(client, run_sql):
    run_sql("UPDATE settings SET value='1' WHERE key='max_file_mb'")
    client.login("S2603")
    assert "File size limit exceeded" in upload(client, f=pdf(2 * 1024 * 1024))


def test_TC_FR4_03_deadline_passed(client, run_sql):
    run_sql("UPDATE phases SET deadline=? WHERE phase='Synopsis'", (date.today() - timedelta(days=1)).isoformat() + "T23:59")
    client.login("S2603")
    assert "Submission deadline passed" in upload(client)


def test_TC_FR4_04_invalid_file_type(client):
    client.login("S2603")
    assert "Only PDF or ZIP" in upload(client, f=(io.BytesIO(b"MZ"), "virus.exe"))


def test_TC_FR4_05_needs_accepted_proposal(client):
    client.login("S2601")                          # project 1 is still Pending
    assert "Documents can be submitted once" in client.text(client.get("/student/documents"))
    assert "only after the proposal is accepted" in upload(client)


def test_TC_FR4_06_guide_views_and_gives_feedback(client, q):
    client.login("S2603")
    upload(client)
    client.post("/logout")
    client.login("F002")
    assert "report.pdf" in client.text(client.get("/faculty/documents"))
    client.post("/faculty/documents/1/feedback", feedback="Add references")
    assert q("SELECT feedback FROM documents")[0][0] == "Add references"


def test_TC_FR4_07_download_access_control(client):
    client.login("S2603")
    upload(client)
    assert client.get("/files/1").status_code == 200
    client.post("/logout")
    client.login("S2605")                           # student of another team
    assert client.get("/files/1").status_code == 403


# =========================================================== FR5 viva scheduling
def auto(client, **kw):
    s, e = window()
    d = dict(action="auto", start=s, end=e, slots="10:00-10:30,10:30-11:00", labs="LAB-1,LAB-2", skip_weekends="on")
    d.update(kw)
    return client.text(client.post("/admin/schedule", **d))


def test_TC_FR5_01_auto_schedule_conflict_free(client, q):
    client.login("admin")
    assert "2 viva(s) scheduled" in auto(client)
    rows = q("SELECT * FROM viva_slots WHERE project_id IN (2,3)")
    assert len(rows) == 2
    for r in rows:                                            # examiner availability honoured
        for uid in (r["internal_id"], r["external_id"]):
            assert q("SELECT 1 FROM availability WHERE user_id=? AND slot_date=? AND slot=?", uid, r["slot_date"], r["slot"])
    keys = [(r["slot_date"], r["slot"], r["lab_id"]) for r in rows]
    assert len(set(keys)) == 2
    people = [(r["slot_date"], r["slot"], u) for r in rows for u in (r["internal_id"], r["external_id"])]
    assert len(set(people)) == len(people)
    assert {r[0] for r in q("SELECT status FROM projects WHERE project_id IN (2,3)")} == {"Scheduled"}


def test_TC_FR5_02_lab_double_booked(client):
    client.login("admin")
    s, _ = window()
    d = dict(action="manual", date=s, slot="10:00-10:30", lab="LAB-1", external_id="X001")
    client.post("/admin/schedule", project_id="2", **d)
    out = client.text(client.post("/admin/schedule", project_id="3", **{**d, "external_id": "X002"}))
    assert "Resource double-booked" in out


def test_TC_FR5_03_examiner_not_available(client):
    client.login("admin")
    far = (date.today() + timedelta(days=200)).isoformat()
    out = client.text(client.post("/admin/schedule", action="manual", project_id="2", date=far, slot="10:00-10:30",
                                  lab="LAB-1", external_id="X001"))
    assert "Examiner unavailable" in out


def test_TC_FR5_04_examiner_already_in_another_viva(client):
    client.login("admin")
    s, _ = window()
    d = dict(action="manual", date=s, slot="10:00-10:30", external_id="X001")
    client.post("/admin/schedule", project_id="2", lab="LAB-1", **d)
    out = client.text(client.post("/admin/schedule", project_id="3", lab="LAB-2", **d))
    assert "Examiner unavailable" in out and "already has a viva" in out


def test_TC_FR5_05_calendar_invite_ics(client):
    client.login("admin")
    auto(client)
    client.post("/logout")
    client.login("S2603")
    r = client.get("/schedule.ics")
    body = client.text(r)
    assert r.mimetype == "text/calendar" and "BEGIN:VEVENT" in body and "Campus Event Portal" in body and "LOCATION:LAB-" in body
    assert "Library Chatbot" not in body                 # students only receive their own invite


def test_TC_FR5_06_invalid_slot_format(client):
    client.login("admin")
    assert "Invalid time slot format" in auto(client, slots="ten am")


def test_TC_FR5_07_notifications_sent_on_scheduling(client, q):
    client.login("admin")
    auto(client)
    assert q("SELECT 1 FROM notifications WHERE user_id='S2603' AND message LIKE '%scheduled%'")
    assert q("SELECT 1 FROM notifications WHERE user_id='F002' AND message LIKE '%scheduled%'")


def test_TC_FR5_08_examiner_records_availability(client, q):
    client.login("F001")
    d = (date.today() + timedelta(days=90)).isoformat()
    client.post("/availability", date=d, slots=["10:00-10:30", "10:30-11:00"])
    assert len(q("SELECT 1 FROM availability WHERE user_id='F001' AND slot_date=?", d)) == 2


def test_TC_FR5_09_clear_schedule_resets_status(client, q):
    client.login("admin")
    auto(client)
    client.post("/admin/schedule", action="clear")
    assert q("SELECT COUNT(*) FROM viva_slots WHERE project_id IN (2,3)")[0][0] == 0
    assert q("SELECT status FROM projects WHERE project_id=2")[0][0] == "Accepted"


# =========================================================== FR6 grading entry
def schedule_and_grade_setup(client):
    client.login("admin")
    auto(client)
    client.post("/logout")


def scores(vals):
    return {f"r_{i}": v for i, v in enumerate(vals, 1)}


def test_TC_FR6_01_incomplete_rubric(client, q):
    schedule_and_grade_setup(client)
    client.login("F002")
    out = client.text(client.post("/grading/2", comments="x", **scores([5, 5, "", 5, 5])))
    assert "Incomplete rubric fields" in out
    assert q("SELECT COUNT(*) FROM evaluations WHERE project_id=2")[0][0] == 0


def test_TC_FR6_02_unauthorized_evaluator(client):
    schedule_and_grade_setup(client)
    client.login("F003")                            # guide of an unrelated project
    out = client.text(client.post("/grading/2", **scores([5] * 5)))
    assert "Unauthorized evaluator" in out


def test_TC_FR6_03_aggregate_and_lock(client, q):
    schedule_and_grade_setup(client)
    ext = q("SELECT external_id FROM viva_slots WHERE project_id=2")[0][0]
    client.login("F002")
    client.post("/grading/2", comments="Good", **scores([8, 8, 8, 8, 8]))      # 80 %
    assert q("SELECT COUNT(*) FROM results WHERE project_id=2")[0][0] == 0      # waits for the external examiner
    client.post("/logout")
    client.login(ext)
    client.post("/grading/2", comments="Nice", **scores([9, 9, 9, 9, 9]))      # 90 %
    r = q("SELECT * FROM results WHERE project_id=2")[0]
    assert (r["internal_pct"], r["external_pct"], r["final_score"], r["grade"]) == (80.0, 90.0, 85.0, "E")
    assert q("SELECT status FROM projects WHERE project_id=2")[0][0] == "Evaluated"


def test_TC_FR6_04_resubmission_blocked(client):
    schedule_and_grade_setup(client)
    client.login("F002")
    client.post("/grading/2", **scores([7] * 5))
    assert "already submitted" in client.text(client.post("/grading/2", **scores([9] * 5)))


def test_TC_FR6_05_score_out_of_range(client):
    schedule_and_grade_setup(client)
    client.login("F002")
    assert "must be between 0 and 10" in client.text(client.post("/grading/2", **scores([11, 5, 5, 5, 5])))


def test_TC_FR6_06_database_enforces_lock(app):
    import database
    with app.app_context():
        db = database.get_db()
        with pytest.raises(sqlite3.DatabaseError, match="permanently locked"):
            db.execute("UPDATE results SET final_score=100")
        with pytest.raises(sqlite3.DatabaseError, match="permanently locked"):
            db.execute("DELETE FROM evaluations")


def test_TC_FR6_07_student_sees_final_result(client):
    schedule_and_grade_setup(client)
    client.login("F002")
    client.post("/grading/2", comments="Well done", **scores([8] * 5))
    client.post("/logout")
    import database
    with client.app.app_context():
        ext = database.get_db().execute("SELECT external_id FROM viva_slots WHERE project_id=2").fetchone()[0]
    client.login(ext)
    client.post("/grading/2", comments="Clear answers", **scores([8] * 5))
    client.post("/logout")
    client.login("S2603")
    page = client.text(client.get("/student"))
    assert "Final score" in page and "80.0" in page and "Clear answers" in page


# ====================================================== FR7 report generation
def report(client, **kw):
    d = dict(batch_year="2025", department="CSE", format="pdf")
    d.update(kw)
    return client.post("/admin/reports", **d)


def test_TC_FR7_01_pending_evaluations_block_report(client):
    client.login("admin")
    assert "Cannot generate: Pending project evaluations." in client.text(report(client, batch_year="2026"))


def test_TC_FR7_02_pdf_grade_sheet(client):
    client.login("admin")
    r = report(client)
    assert r.mimetype == "application/pdf" and r.data.startswith(b"%PDF")


def test_TC_FR7_03_excel_grade_sheet(client):
    client.login("admin")
    r = report(client, format="xlsx")
    ws = load_workbook(io.BytesIO(r.data)).active
    vals = [c.value for row in ws.iter_rows() for c in row]
    assert "Hostel Allocation System" in vals and 82.0 in vals


def test_TC_FR7_04_no_projects_for_selection(client):
    client.login("admin")
    assert "No projects found" in client.text(report(client, batch_year="1999"))


def test_TC_FR7_05_report_admin_only(client):
    client.login("F001")
    assert client.get("/admin/reports").status_code == 403


# ====================================== Admin configuration & user management
def test_TC_ADM_01_add_user_and_duplicate(client):
    client.login("admin")
    kw = dict(action="add", user_id="S9001", name="New Student", role="student", password="secret1", department="CSE", batch_year="2026")
    assert "User created" in client.text(client.post("/admin/users", **kw))
    assert "User ID already exists" in client.text(client.post("/admin/users", **kw))


def test_TC_ADM_02_disable_user_blocks_login(client):
    client.login("admin")
    client.post("/admin/users", action="toggle", user_id="S2601")
    client.post("/logout")
    assert "Account disabled" in client.text(client.login("S2601"))


def test_TC_ADM_03_rubric_locked_after_evaluation(client):
    client.login("admin")
    page = client.text(client.post("/admin/config", kind="rubric", crit=["Only"], max=["10"]))
    assert "Rubric cannot be changed" in page            # seed data already contains evaluations


def test_TC_ADM_04_settings_validation(client):
    client.login("admin")
    assert "must be a whole number" in client.text(client.post("/admin/config", kind="settings", max_team_size="x", max_file_mb="5", internal_weight="50"))
    assert "between 0 and 100" in client.text(client.post("/admin/config", kind="settings", max_team_size="4", max_file_mb="5", internal_weight="150"))


def test_TC_ADM_05_cannot_disable_self(client):
    client.login("admin")
    assert "cannot disable your own account" in client.text(client.post("/admin/users", action="toggle", user_id="admin"))


def test_TC_NTF_01_notifications_marked_read(client, q):
    client.login("F001")                                   # seeded projects do not notify; create one
    client.post("/logout")
    client.login("S2607")
    reg(client)
    client.post("/logout")
    client.login("F001")
    assert "Notifications <span" in client.text(client.get("/faculty"))
    client.get("/notifications")
    assert "Notifications <span" not in client.text(client.get("/faculty"))


# ================================================================ UI smoke test
PAGES = {"admin": ["/admin", "/admin/users", "/admin/config", "/admin/schedule", "/admin/reports", "/notifications", "/schedule.ics"],
         "F001": ["/faculty", "/faculty/documents", "/availability", "/grading", "/notifications"],
         "X001": ["/external", "/availability", "/grading", "/notifications"],
         "S2601": ["/student", "/student/register", "/student/documents", "/notifications"],
         "S2501": ["/student", "/student/register", "/student/documents"]}


@pytest.mark.parametrize("uid", list(PAGES))
def test_TC_UI_01_every_page_renders(client, uid):
    client.login(uid)
    for url in PAGES[uid]:
        assert client.get(url).status_code == 200, url
