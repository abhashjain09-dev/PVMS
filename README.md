# Project Viva Management System (PVMS)

Web application that manages the complete mini-project viva cycle: team and project registration,
proposal assessment, document submission, viva scheduling, rubric-based grading and final grade-sheet generation.

**Stack:** Python 3 + Flask (back-end logic), SQLite (database), Jinja2 + HTML/CSS (front-end),
ReportLab and OpenPyXL (PDF / Excel grade sheets), pytest (automated tests).

## Run it
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py                    # open http://127.0.0.1:5000
```
The database (`instance/pvms.db`) is created and filled with demo data on first start. Delete `instance/` to reset.

## Demo accounts
| Role | User ID | Password |
|---|---|---|
| Admin | `admin` | `admin123` |
| Faculty / Internal guide | `F001`, `F002`, `F003` | `pass123` |
| External examiner | `X001`, `X002` | `pass123` |
| Student | `S2601` ... `S2608` (batch 2026), `S2501`, `S2502` (batch 2025) | `pass123` |

Pick the matching role on the login screen.

## Suggested demo flow (about 5 minutes)
1. **S2607** registers a team (member `S2608`, guide F001) - FR2. Try a duplicate title to see the error.
2. **F001** accepts (or rejects without feedback to see the error) the pending proposal - FR3.
3. **S2603** (project already accepted) uploads a PDF - FR4. Admin can change deadlines / size limit under *Configuration*.
4. **Admin -> Scheduling**: generate the timetable for the next two weeks - FR5; download the `.ics` invite.
5. The assigned guide and external examiner (e.g. **F002** and the external shown in the timetable) open *Grading*, enter rubric marks - FR6. After both submit, the grade is aggregated and locked.
6. **Admin -> Reports**: batch `2025`, dept `CSE` downloads a grade sheet (PDF / Excel); batch `2026` shows the *Pending project evaluations* error - FR7.

## Functional requirement coverage
| FR | Module | Where |
|---|---|---|
| 1 User authentication | login / role dashboards | `services.authenticate`, `/login` |
| 2 Team & project registration | student project page | `services.register_project` |
| 3 Proposal assessment | faculty dashboard | `services.assess_proposal` |
| 4 Document submission | student documents, faculty feedback | `services.save_document` |
| 5 Viva scheduling | admin scheduling, availability, `.ics` | `services.auto_schedule`, `create_slot` |
| 6 Grading entry | grading sheet, DB-level lock | `services.submit_evaluation` |
| 7 Report generation | admin reports | `services.report_rows`, `build_pdf`, `build_xlsx` |
| Derived (see SRS) | user mgmt, configuration, notifications | `/admin/users`, `/admin/config`, `/notifications` |

## Tests
```bash
python -m pytest -v
```
57 automated tests; each name carries its Test-Plan ID (`TC_FR5_02` ...).

## Notes
- Set `SECRET_KEY` in the environment for any non-demo deployment.
- Calendar invites are delivered as in-app notifications plus a downloadable `.ics` file (no e-mail server is required).
- Final score = weighted mean of internal and external percentages (default 50:50, configurable). Grade bands: O >= 90, E >= 80, A >= 70, B >= 60, C >= 50, D >= 40, else F.
