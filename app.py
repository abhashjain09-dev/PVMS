"""PVMS - Project Viva Management System (Flask application)."""
import os
import secrets
from datetime import datetime
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request,
                   send_from_directory, session, url_for)
from markupsafe import Markup

import database
import services as sv
from services import ValidationError

ROLE_HOME = {"student": "student_dashboard", "faculty": "faculty_dashboard",
             "external": "external_dashboard", "admin": "admin_dashboard"}


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=os.environ.get("SECRET_KEY", "dev-secret-change-me"),
                      DATABASE=os.path.join(app.instance_path, "pvms.db"),
                      UPLOAD_DIR=os.path.join(app.instance_path, "uploads"),
                      MAX_CONTENT_LENGTH=64 * 1024 * 1024, SEED=True)
    if test_config:
        app.config.update(test_config)
    os.makedirs(app.instance_path, exist_ok=True)
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)
    database.init_app(app)
    with app.app_context():
        database.init_db(seed=app.config["SEED"])

    # ------------------------------------------------------------ plumbing
    def db():
        return database.get_db()

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return session["csrf"]

    app.jinja_env.globals["csrf"] = lambda: Markup(f'<input type="hidden" name="csrf_token" value="{csrf_token()}">')

    @app.before_request
    def load_user():
        g.user = None
        if "uid" in session:
            g.user = db().execute("SELECT * FROM users WHERE user_id=? AND active=1", (session["uid"],)).fetchone()
        if request.method == "POST":
            sent, expected = request.form.get("csrf_token", ""), session.get("csrf", "")
            if not expected or not secrets.compare_digest(sent, expected):
                abort(400, "Invalid or missing CSRF token")

    @app.context_processor
    def inject():
        unread = 0
        if g.get("user"):
            unread = db().execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
                                  (g.user["user_id"],)).fetchone()[0]
        return {"user": g.get("user"), "unread": unread}

    def roles(*allowed):
        def deco(fn):
            @wraps(fn)
            def wrapper(*a, **kw):
                if not g.user:
                    return redirect(url_for("login"))
                if g.user["role"] not in allowed:
                    abort(403)
                return fn(*a, **kw)
            return wrapper
        return deco

    def attempt(action, ok_msg=None):
        """Run a service call; commit on success, roll back and flash on ValidationError."""
        try:
            result = action()
            db().commit()
            if ok_msg:
                flash(ok_msg, "ok")
            return result, True
        except ValidationError as e:
            db().rollback()
            flash(str(e), "error")
            return None, False

    # ---------------------------------------------------------------- auth (FR1)
    @app.route("/")
    def index():
        return redirect(url_for(ROLE_HOME[g.user["role"]]) if g.user else url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            u, ok = attempt(lambda: sv.authenticate(db(), request.form.get("user_id"), request.form.get("password"),
                                                    request.form.get("role")))
            if ok:
                session.clear()
                session["uid"] = u["user_id"]
                return redirect(url_for(ROLE_HOME[u["role"]]))
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/notifications")
    @roles("student", "faculty", "external", "admin")
    def notifications():
        rows = db().execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC", (g.user["user_id"],)).fetchall()
        db().execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (g.user["user_id"],))
        db().commit()
        return render_template("notifications.html", rows=rows)

    # --------------------------------------------------------------- student
    @app.route("/student")
    @roles("student")
    def student_dashboard():
        p = sv.get_student_project(db(), g.user["user_id"])
        ctx = {"p": p}
        if p:
            pid = p["project_id"]
            ctx["team"] = db().execute("SELECT u.user_id,u.name FROM team_roster t JOIN users u ON u.user_id=t.student_id "
                                       "WHERE project_id=?", (pid,)).fetchall()
            ctx["guide"] = db().execute("SELECT name FROM users WHERE user_id=?", (p["guide_id"],)).fetchone()["name"]
            ctx["slot"] = db().execute("SELECT * FROM viva_slots WHERE project_id=?", (pid,)).fetchone()
            ctx["result"] = db().execute("SELECT * FROM results WHERE project_id=?", (pid,)).fetchone()
            ctx["comments"] = db().execute("SELECT evaluator_type,comments FROM evaluations WHERE project_id=? "
                                           "AND comments!='' ", (pid,)).fetchall() if ctx["result"] else []
        return render_template("dash_student.html", **ctx)

    @app.route("/student/register", methods=["GET", "POST"])
    @roles("student")
    def register_project():
        p = sv.get_student_project(db(), g.user["user_id"])
        guides = db().execute("SELECT user_id,name FROM users WHERE role='faculty' AND active=1 ORDER BY name").fetchall()
        f = request.form
        if request.method == "POST":
            if p:
                _, ok = attempt(lambda: sv.resubmit_project(db(), g.user["user_id"], f.get("title"), f.get("tech_stack"),
                                                            f.get("abstract")), "Proposal resubmitted for assessment.")
            else:
                members = sv.parse_list(f.get("members"))
                _, ok = attempt(lambda: sv.register_project(db(), g.user["user_id"], f.get("title"), f.get("tech_stack"),
                                                            f.get("abstract"), members, f.get("guide_id")),
                                "Project registered. Proposal sent to your internal guide.")
            if ok:
                return redirect(url_for("student_dashboard"))
        return render_template("register.html", p=p, guides=guides, f=f,
                               max_team=sv.get_setting(db(), "max_team_size", 4))

    @app.route("/student/documents", methods=["GET", "POST"])
    @roles("student")
    def documents():
        p = sv.get_student_project(db(), g.user["user_id"])
        if request.method == "POST":
            _, ok = attempt(lambda: sv.save_document(db(), g.user["user_id"], request.form.get("phase"),
                                                     request.files.get("file"), app.config["UPLOAD_DIR"]),
                            "Document uploaded and recorded.")
            return redirect(url_for("documents"))
        docs = db().execute("SELECT * FROM documents WHERE project_id=? ORDER BY doc_id DESC", (p["project_id"],)).fetchall() if p else []
        return render_template("documents.html", p=p, docs=docs,
                               phases=db().execute("SELECT * FROM phases").fetchall(),
                               max_mb=sv.get_setting(db(), "max_file_mb", 10))

    @app.route("/files/<int:doc_id>")
    @roles("student", "faculty", "external", "admin")
    def download(doc_id):
        d = db().execute("SELECT d.*,p.guide_id FROM documents d JOIN projects p USING(project_id) WHERE doc_id=?", (doc_id,)).fetchone()
        if not d:
            abort(404)
        role, uid = g.user["role"], g.user["user_id"]
        allowed = (role == "admin" or (role == "faculty" and d["guide_id"] == uid)
                   or (role == "student" and uid in sv.team_ids(db(), d["project_id"])))
        if not allowed:
            abort(403)
        return send_from_directory(app.config["UPLOAD_DIR"], d["stored_name"], as_attachment=True, download_name=d["filename"])

    # --------------------------------------------------------------- faculty
    @app.route("/faculty")
    @roles("faculty")
    def faculty_dashboard():
        uid = g.user["user_id"]
        pending = db().execute("SELECT * FROM projects WHERE guide_id=? AND status='Pending' ORDER BY project_id", (uid,)).fetchall()
        mine = db().execute("SELECT p.*, v.slot_date, v.slot, v.lab_id FROM projects p LEFT JOIN viva_slots v USING(project_id) "
                            "WHERE guide_id=? ORDER BY project_id", (uid,)).fetchall()
        return render_template("dash_faculty.html", pending=pending, mine=mine, team_ids=lambda pid: sv.team_ids(db(), pid))

    @app.route("/faculty/assess/<int:pid>", methods=["POST"])
    @roles("faculty")
    def assess(pid):
        attempt(lambda: sv.assess_proposal(db(), g.user["user_id"], pid, request.form.get("decision"),
                                           request.form.get("feedback")), "Assessment saved and team notified.")
        return redirect(url_for("faculty_dashboard"))

    @app.route("/faculty/documents")
    @roles("faculty")
    def faculty_docs():
        docs = db().execute("SELECT d.*,p.title FROM documents d JOIN projects p USING(project_id) WHERE p.guide_id=? "
                            "ORDER BY d.doc_id DESC", (g.user["user_id"],)).fetchall()
        return render_template("faculty_docs.html", docs=docs)

    @app.route("/faculty/documents/<int:doc_id>/feedback", methods=["POST"])
    @roles("faculty")
    def doc_feedback(doc_id):
        d = db().execute("SELECT d.*,p.guide_id,p.title FROM documents d JOIN projects p USING(project_id) WHERE doc_id=?", (doc_id,)).fetchone()
        if not d or d["guide_id"] != g.user["user_id"]:
            abort(403)
        db().execute("UPDATE documents SET feedback=? WHERE doc_id=?", (request.form.get("feedback", "").strip(), doc_id))
        sv.notify(db(), sv.team_ids(db(), d["project_id"]), f"Feedback added on your {d['phase']} document for '{d['title']}'")
        db().commit()
        flash("Feedback saved.", "ok")
        return redirect(url_for("faculty_docs"))

    # -------------------------------------------------------------- external
    @app.route("/external")
    @roles("external")
    def external_dashboard():
        rows = db().execute("SELECT p.*, v.slot_date, v.slot, v.lab_id, v.slot_id FROM viva_slots v JOIN projects p USING(project_id) "
                            "WHERE v.external_id=? ORDER BY v.slot_date, v.slot", (g.user["user_id"],)).fetchall()
        return render_template("dash_external.html", rows=rows, team_ids=lambda pid: sv.team_ids(db(), pid))

    # ----------------------------------------- availability (faculty/external)
    @app.route("/availability", methods=["GET", "POST"])
    @roles("faculty", "external")
    def availability():
        slots = sv.parse_list(sv.get_setting(db(), "viva_slots", ""))
        if request.method == "POST":
            attempt(lambda: sv.add_availability(db(), g.user["user_id"], request.form.get("date"),
                                                request.form.getlist("slots")), "Availability saved.")
            return redirect(url_for("availability"))
        rows = db().execute("SELECT slot_date, GROUP_CONCAT(slot, ', ') s FROM availability WHERE user_id=? AND slot_date>=date('now') "
                            "GROUP BY slot_date ORDER BY slot_date", (g.user["user_id"],)).fetchall()
        return render_template("availability.html", slots=slots, rows=rows)

    # ------------------------------------------------------- grading (FR6)
    @app.route("/grading")
    @roles("faculty", "external")
    def grading_list():
        uid = g.user["user_id"]
        rows = db().execute(
            "SELECT p.*, v.slot_date, v.slot, v.lab_id, (SELECT 1 FROM evaluations e WHERE e.project_id=p.project_id AND e.evaluator_id=?) done "
            "FROM viva_slots v JOIN projects p USING(project_id) WHERE v.internal_id=? OR v.external_id=? "
            "ORDER BY v.slot_date, v.slot", (uid, uid, uid)).fetchall()
        return render_template("grading_list.html", rows=rows)

    @app.route("/grading/<int:pid>", methods=["GET", "POST"])
    @roles("faculty", "external")
    def grading_form(pid):
        uid = g.user["user_id"]
        p = db().execute("SELECT * FROM projects WHERE project_id=?", (pid,)).fetchone()
        slot = db().execute("SELECT * FROM viva_slots WHERE project_id=?", (pid,)).fetchone()
        if not p or not slot or uid not in (slot["internal_id"], slot["external_id"]):
            flash("Unauthorized evaluator", "error")
            return redirect(url_for("grading_list"))
        if request.method == "POST":
            scores = {k[2:]: v for k, v in request.form.items() if k.startswith("r_")}
            _, ok = attempt(lambda: sv.submit_evaluation(db(), pid, uid, scores, request.form.get("comments")),
                            "Evaluation submitted and permanently locked.")
            if ok:
                return redirect(url_for("grading_list"))
        done = db().execute("SELECT * FROM evaluations WHERE project_id=? AND evaluator_id=?", (pid, uid)).fetchone()
        return render_template("grading_form.html", p=p, slot=slot, done=done, f=request.form,
                               rubric=db().execute("SELECT * FROM rubric ORDER BY rubric_id").fetchall())

    # ----------------------------------------------------------------- admin
    @app.route("/admin")
    @roles("admin")
    def admin_dashboard():
        c = lambda q: db().execute(q).fetchone()[0]
        stats = {"Users": c("SELECT COUNT(*) FROM users"), "Projects": c("SELECT COUNT(*) FROM projects"),
                 "Pending proposals": c("SELECT COUNT(*) FROM projects WHERE status='Pending'"),
                 "Awaiting schedule": c("SELECT COUNT(*) FROM projects WHERE status='Accepted'"),
                 "Scheduled vivas": c("SELECT COUNT(*) FROM projects WHERE status='Scheduled'"),
                 "Evaluated": c("SELECT COUNT(*) FROM projects WHERE status='Evaluated'")}
        return render_template("dash_admin.html", stats=stats)

    @app.route("/admin/users", methods=["GET", "POST"])
    @roles("admin")
    def admin_users():
        if request.method == "POST":
            f = request.form
            if f.get("action") == "toggle":
                uid = f.get("user_id")
                if uid == g.user["user_id"]:
                    flash("You cannot disable your own account", "error")
                else:
                    db().execute("UPDATE users SET active=1-active WHERE user_id=?", (uid,))
                    db().commit()
                    flash("Account status updated.", "ok")
            else:
                attempt(lambda: sv.add_user(db(), f.get("user_id"), f.get("name"), f.get("role"), f.get("password"),
                                            f.get("department"), f.get("batch_year")), "User created.")
            return redirect(url_for("admin_users"))
        return render_template("admin_users.html", users=db().execute("SELECT * FROM users ORDER BY role,user_id").fetchall())

    @app.route("/admin/config", methods=["GET", "POST"])
    @roles("admin")
    def admin_config():
        f = request.form
        if request.method == "POST":
            kind = f.get("kind")

            def work():
                if kind == "settings":
                    for key, lo in (("max_team_size", 1), ("max_file_mb", 1)):
                        if not f.get(key, "").isdigit() or int(f[key]) < lo:
                            raise ValidationError(f"{key.replace('_', ' ').title()} must be a whole number >= {lo}")
                        sv.set_setting(db(), key, f[key])
                    if not f.get("internal_weight", "").isdigit() or not 0 <= int(f["internal_weight"]) <= 100:
                        raise ValidationError("Internal weight must be between 0 and 100")
                    sv.set_setting(db(), "internal_weight", f["internal_weight"])
                elif kind == "deadlines":
                    for ph in [r["phase"] for r in db().execute("SELECT phase FROM phases")]:
                        v = f.get("dl_" + ph, "").strip()
                        if v:
                            try:
                                datetime.fromisoformat(v)
                            except ValueError:
                                raise ValidationError(f"Invalid deadline for {ph}")
                        db().execute("UPDATE phases SET deadline=? WHERE phase=?", (v or None, ph))
                elif kind == "rubric":
                    sv.save_rubric(db(), f.getlist("crit"), f.getlist("max"))
            attempt(work, "Configuration saved.")
            return redirect(url_for("admin_config"))
        settings = {r["key"]: r["value"] for r in db().execute("SELECT * FROM settings")}
        return render_template("admin_config.html", s=settings, phases=db().execute("SELECT * FROM phases").fetchall(),
                               rubric=db().execute("SELECT * FROM rubric ORDER BY rubric_id").fetchall())

    @app.route("/admin/schedule", methods=["GET", "POST"])
    @roles("admin")
    def admin_schedule():
        f = request.form
        if request.method == "POST":
            action = f.get("action")
            if action == "auto":
                res, ok = attempt(lambda: sv.auto_schedule(db(), f.get("start"), f.get("end"), sv.parse_list(f.get("slots")),
                                                           sv.parse_list(f.get("labs")), f.get("skip_weekends") == "on"))
                if ok:
                    done, failed = res
                    flash(f"{len(done)} viva(s) scheduled." + (f" Could not place: {', '.join(failed)}." if failed else ""),
                          "error" if failed else "ok")
                    return redirect(url_for("admin_schedule"))
            elif action == "manual":
                _, ok = attempt(lambda: sv.create_slot(db(), int(f.get("project_id") or 0), f.get("date"), f.get("slot"),
                                                       f.get("lab"), f.get("external_id")), "Viva scheduled and invites sent.")
                if ok:
                    return redirect(url_for("admin_schedule"))
            elif action == "clear":
                n, _ = attempt(lambda: sv.clear_schedule(db()))
                flash(f"{n} unevaluated slot(s) cleared.", "ok")
                return redirect(url_for("admin_schedule"))
        timetable = db().execute(
            "SELECT v.*, p.title, i.name iname, e.name ename FROM viva_slots v JOIN projects p USING(project_id) "
            "JOIN users i ON i.user_id=v.internal_id JOIN users e ON e.user_id=v.external_id ORDER BY slot_date, slot, lab_id").fetchall()
        return render_template("admin_schedule.html", timetable=timetable, f=f,
                               unscheduled=db().execute("SELECT project_id,title FROM projects WHERE status='Accepted'").fetchall(),
                               externals=db().execute("SELECT user_id,name FROM users WHERE role='external' AND active=1").fetchall(),
                               slots=sv.get_setting(db(), "viva_slots", ""), labs=sv.get_setting(db(), "labs", ""))

    @app.route("/schedule.ics")
    @roles("admin", "faculty", "external", "student")
    def schedule_ics():
        uid, role = g.user["user_id"], g.user["role"]
        if role == "admin":
            rows = db().execute("SELECT * FROM viva_slots").fetchall()
        elif role == "student":
            rows = db().execute("SELECT v.* FROM viva_slots v JOIN team_roster t USING(project_id) WHERE t.student_id=?", (uid,)).fetchall()
        else:
            rows = db().execute("SELECT * FROM viva_slots WHERE internal_id=? OR external_id=?", (uid, uid)).fetchall()
        return Response(sv.ics_for_slots(db(), rows), mimetype="text/calendar",
                        headers={"Content-Disposition": "attachment; filename=viva_schedule.ics"})

    # ------------------------------------------------------ reports (FR7)
    @app.route("/admin/reports", methods=["GET", "POST"])
    @roles("admin")
    def admin_reports():
        if request.method == "POST":
            f = request.form
            rows, ok = attempt(lambda: sv.report_rows(db(), f.get("batch_year"), f.get("department")))
            if ok:
                fmt = f.get("format", "pdf")
                if fmt == "xlsx":
                    data, mime, ext = sv.build_xlsx(rows, f["batch_year"], f["department"]), \
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
                else:
                    data, mime, ext = sv.build_pdf(rows, f["batch_year"], f["department"]), "application/pdf", "pdf"
                return Response(data, mimetype=mime, headers={
                    "Content-Disposition": f"attachment; filename=grade_sheet_{f['department']}_{f['batch_year']}.{ext}"})
        opts = db().execute("SELECT DISTINCT batch_year,department FROM projects ORDER BY batch_year DESC").fetchall()
        return render_template("admin_reports.html", opts=opts)

    @app.errorhandler(403)
    def forbidden(_e):
        return render_template("error.html", code=403, msg="You do not have access to this page."), 403

    @app.errorhandler(400)
    def bad(_e):
        return render_template("error.html", code=400, msg="Bad request (the form may have expired - reload and retry)."), 400

    return app


if __name__ == "__main__":
    create_app().run(debug=os.environ.get("FLASK_DEBUG") == "1")
