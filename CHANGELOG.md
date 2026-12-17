# Changelog

All notable changes to `CityU-Tronclass-MCP` are documented in this file.

## [0.4.0] - 2026-12-17

### Added
- **Public Campus Data Sources (+7 MCP Tools)**:
  - **CityU Library (`library_public.py`)**: `search_library_catalog` (Primo VE `853CUM_INST:cityu` search across books, journals, multimedia, and articles with holdings & call numbers), `get_library_hours`, `list_library_announcements`, and `read_library_announcement`.
  - **CityU Registry (`registry_public.py`)**: `list_registry_notices`, `get_registry_notice_detail`, and `list_registry_forms` (official application form PDFs/DOCX links on `registry.cityu.edu.mo`).
- **Additional Verified TronClass Tools (+5 MCP Tools -> 38 Total)**:
  - `get_course_detail`, `list_course_instructors` (with `mobile_phone` redacted), `list_course_discussions`, `list_course_classrooms`, and `list_active_rollcalls`.
- **Distribution & Release Engineering**:
  - Added reproducible `uv.lock`, `Dockerfile`, `.dockerignore`, `docker-compose.yml`, and `scripts/build_release.py` (sdist/wheel build, `SHA256SUMS.txt` verification, and clean-venv install test).
  - Expanded GitHub Actions CI matrix to include `macos-latest` and isolated wheel build verification, plus `.github/workflows/release.yml` for tagged GitHub Releases (and optional Trusted Publisher PyPI release).
  - Added `cityu-tronclass-mcp doctor` and `cityu-tronclass-mcp check-update` diagnostics commands (`diagnostics.py`).

### Fixed & Hardened
- **Vault Concurrency**: Added per-path `RLock`, unique `tempfile.mkstemp` writes, and locked cookie merging in `vault.py` / `http_client.py` to prevent concurrent Streamable HTTP write races.
- **Cross-Platform Support**: Added macOS `.app` bundle & `~/Applications` resolution + POSIX `SIGKILL` escalation in `browser_login.py`, `XDG_CONFIG_HOME` / `XDG_DOWNLOAD_DIR` support on Linux, OpenSSL fallback in `config.py` if `truststore` fails in stripped containers, and direct `needs_browser_sso` detection in `urp_base.py`.
- **Comprehensive Tests**: Added 6 test suites covering Library/Registry/TronClass parsers, multi-threaded vault writes, Streamable HTTP ASGI protocol auth, cross-platform paths, and URP edge cases.

## [0.3.0] - 2026-12-17

### Security & Hardening
- **Safe `.ics` Export Sandbox**: Restricted MCP `output_path` to CWD, `~/Downloads`, or `CITYU_TRONCLASS_MCP_EXPORT_DIR`; enforced `.ics` suffix, symlink/traversal rejection, explicit `overwrite=true` guard, atomic temp-file replacement, and `destructiveHint=True`.
- **Authenticated Streamable HTTP**: `serve --transport streamable-http` now blocks non-loopback bindings unless `--allow-remote` and `CITYU_TRONCLASS_MCP_HTTP_TOKEN` (>= 16 chars) are provided, enforcing Bearer token auth via `secrets.compare_digest`.
- **Streaming Redirect & Size Verification**: `calendar_public` and `materials` now stream downloads hop-by-hop with allowlist verification on every redirect and immediate abort on byte limit overflow, plus 7-day cache TTL and `refresh=true`.
- **Vault Key Pinning & Complete Logout**: Pinned key backend in `vault.meta.json`, tightened Windows `icacls` ACLs, and updated `clear()`/`logout` to wipe `session.enc`, `.vault.key`, `vault.meta.json`, and the OS keyring entry.
- **Browser Cleanup**: Terminates full Edge/Chrome process tree (`taskkill /F /T` / `os.killpg`) and retries/verifies temp profile directory removal; validates `/json/version` and auth tab origins.
- **Setup Web Hardening**: Added `Host`/`Origin` validation, `secrets.compare_digest` CSRF comparison, safe `Content-Length` parsing, and fallback `500` JSON handler.

### Fixed & Improved
- **MCP `isError=True`**: Tool failures now return `CallToolResult(..., is_error=True)` with preserved `structured_content` and unexpected exception logging.
- **Codex TOML & `--apply`**: Fixed Windows path escaping in generated TOML (`json.dumps`), added `codex --apply` (`~/.codex/config.toml`) with `tomllib` validation, and removed unimplemented `uvx` references while not on PyPI.
- **Bare Command Default**: Running `cityu-tronclass-mcp` with no subcommand now defaults to `serve --transport stdio`.
- **Unified URP Base & TronClass Scrubbing**: Consolidated URP session/redirect handling into `urp_base.py`, persisted refreshed cookies back to the vault, filtered expired cookies, moved `RateLimiter` sleep outside the lock, added schema checks + sensitive key scrubbing in `tronclass.py`, and reported `skipped_invalid_time_count` in `build_sessions_ics`.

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
