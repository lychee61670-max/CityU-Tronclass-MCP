# Changelog

All notable changes to `CityU-Tronclass-MCP` are documented in this file.

## [0.2.0] - 2026-12-17

### Added
- **Courseware & Attachment Reader (`materials.py`)**:
  - `list_course_files` and `read_course_file` MCP tools (+ CLI `files`, `read-file`).
  - Safe two-step download supporting cookieless signed media redirects on `tcmedia.cityu.edu.mo`, local caching, and paginated text extraction for **PDF**, **PPTX** (slides + tables + speaker notes), **DOCX**, and plain-text/code files.
- **Full URP Student Portal Parsers (`urp_services.py`)**:
  - `get_academic_records` / `grades`: semester-by-semester grades, credits, official & computed cumulative GPA.
  - `get_course_selection_list` / `course-list`: enrolled courses, credits, hours, instructors, classrooms (student ID & name stripped).
  - `search_teacher_tutoring` / `tutoring`: search course teachers or all university teachers' office hours and departments.
  - `get_study_map` / `study-map`: personal training program / study map status.
  - `get_tuition_bills` / `tuition`: strictly read-only tuition bill & uploaded receipt status query.
- **Open-Source Packaging**:
  - Added GitHub Actions CI matrix (Ubuntu + Windows, Python 3.11–3.14), `install-prompt.txt`, `CHANGELOG.md`, and `CONTRIBUTING.md`.

## [0.1.0] - 2026-12-17

### Added
- Initial release with encrypted local `SessionVault`, one-click local Edge/Chrome Microsoft SSO + Authenticator login (`login-browser`), `127.0.0.1` private setup web UI (`setup`), TronClass core read-only APIs, public CityU Macau academic calendar PDF reader, URP weekly/semester timetable scraper (`OuterStudWeeklySchedule.aspx`), RFC 5545 `.ics` export for timetables and homework deadlines, sanitized API probe, and MCP client config helper.
