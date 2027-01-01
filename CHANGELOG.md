# Changelog

All notable changes to `CityU-Tronclass-MCP` are documented in this file.

> Release-date note: versions 0.1.0 through 0.6.2 were all published on 2026-12-17 during the initial launch; later versions follow the normal release cadence.

## [0.9.9] - 2027-01-02

### Tool availability

- Expose 62 tools in the full profile and 49 in the minimal profile. Five earlier tools remain in the source tree while verification is pending. They are unavailable through the server, including direct calls and dependent workflows. Refresh tool discovery and any exported agent guide after upgrading.
- Keep seminar room availability and previews. A preview checks a room and slot without opening a borrowing application, issuing a submission credential or reserving the room. Neither MCP nor CLI submits applications.
- Keep discussion boards and topic lists, thesis categories and individual records with known IDs, and graduation eligibility and document types.
- Compare nine opt-in sources. A change in effective permissions can start a fresh comparison baseline after upgrading. Keep existing local records.
- Check both activity type fields before exposing survey items or their file references. Incomplete task observations leave the previous comparison baseline intact.
- Validate calendar date filters and event types before retrieving the index or PDF. Report out-of-range timetable expansion as an invalid date and skip unrepresentable source events without losing valid neighbors.
- Validate task calendar output paths before refreshing tasks and check the destination again before writing. Preview-only calls continue to ignore the path.
- Check installed discovery text and the exported Skill for withdrawn instructions as part of package verification.

### Test data and release checks

- Use deterministic example identities, non-deliverable test mailboxes and generated room occupancy identifiers. Keep matching, masking and redaction tests consistent.
- Isolate application data and disable the keyring in CI. Restrict Python test and installed CLI network operations to local sockets.
- Verify distribution checksums and create the GitHub Release only for an existing tag. Do not replace published assets.

### Planning and evidence

- Add ten MCP tools for task queries, course matching, opt-in changes, course content search, study windows, public offerings and conflicts, registry guides, library resources and campus notices.
- Share deadline selection between the task list and calendar exports. Reuse an exact five-minute preview, report differences on refresh and support additional alarms.
- Compare course codes within the indicated term. Keep timetable candidates, group homework, incomplete pagination and unknown exam coverage explicit.
- Add source-linked calendar events and date filtering, local GPA scenarios, separate credit categories, activity evidence and citations for individual thesis records.
- Recognize the URP selection header and multi-cell cumulative GPA. Redact reference answers, survey URLs and assigned student IDs.
- Encrypt opt-in local history by account. Users can clear the saved comparison scopes for a selected source.

### Follow-up fixes

- Reject partial JSON responses and explicit upstream errors in course data. Check supplied course identifiers before using a result.
- Validate discussion identifiers, topic list coverage and deletion flags. Keep unverified access and missing rows visible.
- Check graduation eligibility for conflicting status fields and reject results that span account changes.
- Reject room previews that conflict with the requested room or time. A completed application workflow can still lack an approval decision.
- Reject unexpected preview parameters before looking up a room. Keep timetable queries on the expected form and stop on unrelated redirects.
- Mark filtered activity lists as incomplete. Keep retired operations in isolated source tests and out of installed clients.
- Verify the installed tool list against the documented names. Include the files needed to run tests from an unpacked source archive.
- Check course pagination, the selected timetable week, selection counts and attendance pagination before inferring missing links. Include per-source timings and a bounded GET retry window in course comparisons.
- Describe authentication and query POSTs, as well as possible access and session effects, in the tool documentation.

## [0.9.8] - 2026-12-30

### Campus services
- Redact personal details in URP forms with an empty first value and in tables with grouped headers, merged cells, blank rows or multiple row groups.
- Check URP application history after a seminar room submission returns HTTP 5xx. If a new application cannot be confirmed, the tool returns `booking_result_unknown` even when the list is unchanged. Check your applications before trying again. The tool never repeats the submission automatically.
- Keep inconclusive URP responses from verifying a session. Recognize logout redirects and invalidate TronClass caches when usable cookies change or the server returns a login page.
- When browser warmup times out without reaching URP or receiving any new URP cookies, keep the TronClass login and omit the unchanged URP cookies from the persistent profile.
- Ignore commented-out registration and booking settings, including comments after JavaScript regular expressions containing quotes.

### Downloads and deployment
- Skip busy uploads during background cleanup, recover stale partial downloads, honor custom vault cache directories and avoid counting files behind directory symlinks as deleted.
- Keep local HTTP available in Compose while requiring HTTPS for remote origins and download URLs. Deploy a trusted HTTPS reverse proxy before enabling remote access.
- Filter malformed library and registry links, preserve wrapped library branch names in opening hours and correct outdated descriptions of library sessions and write access.

## [0.9.7] - 2026-12-29

### Upgrade notes
- The full profile now exposes 57 MCP tools. Library catalog search, opening hours and announcement listing and reading remain available without login.
- Personal library services move back to the library website. This removes `login-library`, the setup login option, `auth.library_session`, `get_library_account`, `preview_library_renewal` and `renew_library_loans`. Use the website for loans, renewals, holds, account notices and fines.
- Restart MCP clients, refresh tool lists and update exported skills. Existing campus sessions remain usable. Old disable lists can still contain the retired names.

### Fixes
- Recognize four-term calendars without misclassifying years ending in 4 (#27).
- Stop discussion pagination at the last available reply and refresh course data when login status changes.
- Improve URP session reporting, academic table and script parsing, and confirmation of seminar room submissions. Check the application list before retrying an uncertain submission.
- Improve concurrent downloads, custom cache directories and browser startup. Correct download argument order and reverse proxy guidance.

## [0.9.6] - 2026-12-28

### URP and TronClass
- **Course selection (#20)**. Respect cell and label boundaries so names and student IDs do not leak into program or print-date fields. Omit ambiguous values.
- **Grades (#22)**. Exclude pending grades in both simplified and traditional Chinese from GPA calculations while retaining genuine zero grades and total credits.
- **Session status (#23)**. Report separate TronClass and URP states in the CLI, setup page and MCP. Offline checks distinguish stored sessions from online verification. A rejected session no longer appears logged in. Verification results are local to the running process, and legacy session flags can still be true for `unverified` sessions.
- **TronClass results (#24)**. Handle inconsistent attendance totals and announcement page sizes. Reject conflicting course IDs on assignment and discussion responses and return a null course ID when unconfirmed. Calendar export falls back to `due_date` when `end_time` cannot be parsed.
- **Teaching weeks (#25)**. Return the requested tutoring week and validate week start dates before filtering timetable results.

### Library
- **Renewals (#21)**. Bind confirmations to the library session and check each batch receipt against the confirmed loans. Ambiguous results return `library_renew_result_unknown` and require checking the loan list before retrying. Direct Python callers submitting a batch must pass `expected_loan_ids` from the preview. MCP tool arguments are unchanged.
- **Fines and blocks (#26)**. Preserve summary balances and currency without counting details twice. An unknown balance is now null. Keep single block messages and ignore empty containers.
- **Browser login**. Support Primo sessions that require authorization beyond cookies. Verify access against the private account API before saving the credentials in the encrypted vault.

## [0.9.5] - 2026-12-23

### Issue #18 fixes (RC-1 & RC-2)
- **Setup web library login**: Removed the stale `_StagedLibraryVault` proxy that rejected the `expected_logout_epoch` keyword and made `POST /api/login-library` fail with HTTP 500 after browser verification. `login_library_via_browser` now accepts a single optional commit callback, releases `.browser-profile.lock` before committing, and the setup page routes the final atomic merge through `_commit_login` with logout-epoch protection preserved. Added cross-layer regressions for successful login, concurrent logout (`login_superseded`), and corrupted-vault safety.
- **Library renewal POST tri-state**: When a non-idempotent renewal `POST` receives gateway 502/504 or an unconfirmable 2xx response (non-JSON, non-object, or missing/invalid `data` after existing Primo error classification), it now returns `library_renew_result_unknown` with an explicit anti-retry hint instead of an ordinary read error. GET responses, 503/4xx/3xx/401/403 handling, and Primo parsers are unchanged. Added regression tests for `renew_loans` and `renew_all_loans`.

## [0.9.4.5] - 2026-12-22

### Full audit hardening (Issue #16 + Issue #12 residuals)
- **Room booking**: Normalized booking response keys and error aliases (`ok`/`success`/`isSuccess`/`status`/`result`, `ErrMsg`/`err_msg`/`ErrorMsg`/`is_success`, etc.) so unknown or contradictory values force `/workflow/my` verification and rejected responses can no longer return `submitted: true`; fixed 3xx/list drift handling, error-message selection, nested workflow-table parsing, hidden/simplified template parsing, and 10-minute availability grid alignment with second-level past-time checks.
- **TronClass & courseware**: Fixed echoed over-sized page sizes silently truncating courses, attendance, and announcements; added attendance pagination circuit breakers; hardened JS ASI and app URL parsing; restored text extraction for `.text`/`.mdown`/`.mkd`/`.markdown`; treated integer `allow_download: 0` as disabled; corrected CLI document-parser install hints.
- **URP academic & Edurp**: Fixed thesis-plan placeholders and Chinese/English variants, vertical tables with `colspan` rows, study-map unpublished filtering, graduation-status error responses, survey error envelopes, case-insensitive login redirects, evaluation pending-ID handling, non-ASCII access tokens, graduation link host checks, JS comment/null handling, and probe dict-key redaction.
- **URP service applications & room booking**: Added a one-time, strictly validated URP ICAN/NINJA portal session bootstrap via the TronClass「服務申請」application entry when `/urp/ican/...` redirects to `/urp/login`, persisting `NINJA_SESSION`/`NINJA_LANG` cookies so service-application and seminar-room workflows work after `login-browser` without silent empty results; rejects logout (including percent-encoded variants), external or interactive-SSO redirects, and keeps ICAN retries on URP/Identity hosts.
- **Library & public sources**: Fixed Primo error-message priority and list metadata fallback; sanitized and bounded Primo error text; fixed opening-hours colon parsing, calendar title precedence, malformed-link/redirect handling, registry link validation, calendar cache locking, and empty redirect `Location` errors.
- **Network, privacy, runtime & protocol**: Hardened URL validation (whitespace/control characters, signed status codes, `200 OK`, negated error phrases, logout URL detection, CDP deadlines and malformed JSON), removed bare `extension` over-redaction, fixed HTML doctype/XML/unquoted attributes, rejected NUL and malformed IPv6 scope inputs, hardened debug scrubbing and confirmation fingerprints, protected corrupted vaults from overwrite, synchronized browser-profile logout locking, hardened Windows cache permissions, and stopped duplicating `structuredContent` for tools without an output schema.
- **Docs & release**: Corrected README/SECURITY/CONTRIBUTING/SKILL wording, removed nonexistent `disconnect` mention, added cross-platform release test gates, and synchronized the package, Docker, lockfile, and changelog to `0.9.4.5`.

## [0.9.4.4] - 2026-12-21

### CI compatibility fix
- Fixed `is_loopback_host()` to recognize IPv4-mapped IPv6 loopback addresses (such as `::ffff:127.0.0.1`) consistently on older Python patch releases used by the Windows 3.11 CI runner, while continuing to reject non-loopback mapped addresses. Added regression tests for mapped and regular loopback/non-loopback literals.

## [0.9.4.3] - 2026-12-21

### CI & dependency maintenance
- Upgraded locked `starlette` from `0.52.1` to `1.11.2` to resolve the `pip-audit` findings that failed the lockfile/security job.
- Fixed Windows CI compatibility without weakening existing checks: guarded `os.fchmod` in the CLI atomic private-file writer and adjusted the POSIX-only permission-bit assertion while keeping export content verification; made the CDP login fake process support context-manager and `subprocess.run` calls; closed temp-file handles around directory rename swaps in ICS symlink/TOCTOU tests; normalized IPv4-mapped IPv6 literals consistently across Python versions for Host/Origin validation; and kept fail-closed path rejection assertions aligned with Windows lexical path normalization.

## [0.9.4.2] - 2026-12-21

### Issue #15 audit hardening (21 fixes: 11 P1, 10 P2)
- **Room booking**: Neutral success wording in `errmsg`/`errMsg`/`error_message` (`ok`, `success`, `no error`, etc.) no longer causes a false `urp_booking_failed` or skips `/workflow/my` confirmation; real error messages and failure codes still fail immediately with redaction preserved.
- **URP academic & timetable**: Corrected mixed-tag vertical table orientation so name/email columns remain redacted, restored `userid`-after-student-ID identity priority for Primo, detected header-only thesis-plan placeholders, relaxed over-broad graduation-status ProblemDetails checks, handled empty/negated Primo status tokens and `2xx` reason phrases, stripped dates from weekday holiday notes, and parsed `renewStatus` values such as `RENEWED`/`SUCCESS` with a renewal-specific check.
- **Library Primo & public hours**: Recognized HTTP-200 errors nested in `data` without scanning normal loan records, restored detail fields when extracting single-object loans/fines, kept domain-scoped cookies (`Domain=...`) across vault status, merge, save, export/import and CLI `import-session`, and fixed nested-list or parenthesized library branch headings.
- **Version, diagnostics & privacy**: Supported 3+ numeric release segments so `0.9.4.1` compares and updates correctly; hardened HTML tag matching for multi-letter tags while preserving `data-*`/`aria-*` attributes and C++ template text; guarded malformed IPv6 URLs in login/CDP predicates.
- **TronClass, materials, attendance & ICS**: Fixed school-wide announcement short-page and multi-page `has_more` handling, added missing known file extensions, derived the leave-as-absence rule from the actual threshold settings, and accepted lowercase RFC 3339 `z` deadlines in ICS exports.

## [0.9.4.1] - 2026-12-21

### Issue #14 audit hardening (43 fixes: 3 P0, 22 P1, 18 P2)
- **Room booking**: Prevented false `submitted`/`urp_booking_failed` results on HTTP 200 JSON responses by treating unknown `status`/`result` values, bare numeric scalars, and extra error-code/message aliases conservatively, verifying against `/workflow/my` before reporting failure, and ignoring dormant `alert()`/policy banners once a new application is confirmed.
- **Identity, cookies, privacy & setup**: Rejected non-ASCII cookie values at import, CDP capture, cookie-jar construction and persistence; kept mathematical inequalities intact when stripping HTML; made `userid` fall back after explicit student/login identifiers; compared setup tokens as UTF-8 bytes; preserved concurrent same-lineage cookie rotations and stopped treating Microsoft `live.com`/`msftauth.net` SSO redirects as disallowed hosts.
- **TronClass, materials & downloads**: Fixed dotted filenames like `1. Syllabus.pdf` losing PDF validation, paginated `/api/my-courses`, repaired discussion reply slicing and `has_more`, hardened announcement/attendance paging and `globalData` user parsing, preserved extensions for Chinese-only download filenames, and completed the known file-extension whitelist.
- **URP academic, Edurp, records & timetable**: Fixed workflow template descriptions and maintenance-page validation, rejected HTTP 200 error envelopes for graduation/Edurp data, skipped external Application Center tiles safely, improved vertical/banner table redaction, stripped hidden DOM and handled nested tables in thesis plans, added simplified-Chinese/English thesis detail labels, rejected unknown survey error dicts, skipped course-selection header/total rows, fixed English holiday labels, disabled option handling, overlapping-session merging and GPA/tuition table edge cases, hardened short-page redirect guards, and fixed thesis-search row headers and non-person `Name:` labels.
- **Library Primo & calendar**: Classified singular Primo HTTP 200 error envelopes, zero-padded success codes and boolean/integer `status` values consistently, fixed loan ID priority/trimming, `renewStatus` and renewal-capability precedence, preserved single-object loan records while excluding summary-only ghost records, handled colonless/nested library-hours headings, and let richer calendar link titles override generic PDF labels.
- **ICS, browser verification & probe**: Treated `.ics` directories as invalid output paths, wrapped browser verification network errors, parsed bracketed placeholder URLs safely without losing valid JSON payloads, and stopped probe error envelopes from confirming an invalid session.

## [0.9.4] - 2026-12-21

### Issue #13 post-release audit hardening
- **Identity & error envelopes**: Restored fail-closed handling for non-2xx numeric/string `code` values (including `600`, `1001`, `10001`) and unknown `statusCode` labels such as `"maintenance"` while still allowing identity codes inside user/profile containers (`P0-01`); added `"undefined"` to placeholder identifiers, scoped Primo identity selection by key priority, and rejected nested Primo/auth/browser error payloads before extracting account IDs; verified browser semester payloads reject error envelopes and HTML login pages.
- **Cookies & privacy**: Prevented `import_cookie_header` from reviving old cookies when the verification response deletes or expires every cookie (`P1-05`); kept library `author` exemptions scoped outside personal contexts (`P1-01`, `P1-03`); required single-object Primo records to contain a real business field so empty metadata objects no longer produce blank loans (`P2-26`).
- **URP & booking reliability**: Hardened single-row horizontal/vertical table classification, stripped hidden/script nodes from workflow, tuition and study-map HTML, handled disabled tuition options and dynamic query buttons, tolerated hidden/empty validation nodes in booking responses, and ignored zero-valued success codes in survey error envelopes (`P1-02`, `P1-15`, `P1-16`, `P2-22`, `P2-28`).
- **Downloads, ICS & transport**: Allowed trusted root/ancestor symlinks on macOS while still rejecting root-internal symlink targets and TOCTOU races (`P1-09`); tightened login-page text matching with word boundaries (`P1-12`); rejected blank `Location` headers and AJAX 401/403 redirects as login-page evidence (`P2-08`, `P2-25`); kept newest download tickets when expiry timestamps tie (`P2-17`).
- **CLI, browser & parsers**: Required an explicitly declared `on_before_submit` hook before deferring confirmation-token consumption (`P2-01`); normalized bracketed/whitespace loopback hosts (`P2-03`, `P2-04`); scrubbed escaped-JSON debug secrets and wrapped client config encoding errors (`P2-06`); hardened TronClass `globalData` parsing against regex literals, case-normalized attendance status grouping, and fixed SemVer prerelease ordering (`P2-14`, `P2-16`, `P2-18`).

## [0.9.3] - 2026-12-21

### Security, Reliability & Correctness (Issue #13 audit, 51 findings)
- **Identity, cookies & browser login**: Hardened TronClass identity extraction and session validation against malformed/null JSON and empty responses (`P0-01`); reconciled host-only and domain cookies deterministically across HTTP and CDP capture, including cookie deletions/rotation and expired-cookie filtering (`P1-05`); allowed trailing newlines in pasted/stdin cookie headers (`P1-06`); fixed browser login early exits on login/logout pages and made semester verification reject HTML login pages and empty payloads (`P1-07`); made optional URP SSO warm-up failures non-fatal while preserving verified TronClass sessions, respecting browser exit and reading cookies from the browser-level CDP target (`P1-08`).
- **Privacy & library account isolation**: Preserved library `author` metadata while still scrubbing personal containers, scalar/list PII and underscore-adjacent student IDs (`P1-01`, `P1-03`); stripped conflicting Primo cookies when merging into an empty/missing vault (`P1-04`); fixed Primo `errors: false/0` parsing and narrowed authentication-error phrases without misclassifying ordinary renewal limits (`P1-20`); fixed single-object Primo lists, unknown `renew_all` responses, single-loan preview pagination and account pagination exposure (`P2-26`).
- **Downloads, materials & ICS**: Allowed trusted system roots while still rejecting symlinks below them (`P1-09`); inferred missing PDF suffixes from headers/URL/content or magic bytes and enforced `%PDF-` validation (`P1-10`); implemented RFC 6266/5987 `Content-Disposition` parsing with `filename*` priority, language stripping and quoted semicolons (`P1-11`); stopped treating legitimate HTML/Markdown/code courseware as login pages while still blocking real login interstitials (`P1-12`); handled corrupt Office archives, nested PPTX groups, UTF-16/32 BOM text, broken cache metadata and zero TTL (`P2-15`); evicted the oldest duplicate download ticket (`P2-17`); made todo alarms relative to `DTEND` and added safe exclusive-create fallback when hard links are unsupported (`P2-11`, `P2-12`).
- **URP, room booking, timetable & thesis**: Fixed booking HTTP-200/HTML/JSON outcome checks, snapshot-failure ambiguity, case-insensitive workflow redirects, confirmation snapshot verification, error extraction and past-slot filtering (`P1-13`, `P1-14`, `P2-19`, `P2-20`); rejected maintenance/error pages instead of returning empty service or tuition lists (`P1-15`, `P1-16`); hardened URP 3xx/401/403/JS-redirect handling and Edurp bootstrap deduplication (`P1-17`); handled null/malformed Edurp application groups (`P1-18`); fixed thesis category matching, mutually exclusive filters and simplified/English thesis headers/survey error envelopes (`P1-19`, `P2-22`); downgraded optional teaching-evaluation metadata 403s cleanly, preferred redirect URLs, prioritized exact Edurp app paths and locked broker cleanup (`P2-23`); supported summer/third semesters, dynamic timetable postbacks, English week labels and explicit empty-page errors (`P2-24`); improved study-map, tutoring, course-selection and login/logout HTML handling (`P2-21`, `P2-25`); fixed nested workflow table de-duplication and public library/registry parsing and out-of-range pagination (`P2-28`, `P2-29`).
- **Calendar, MCP/HTTP/CLI, vault & diagnostics**: Decoded and classified Chinese/English/evening/year-only calendars with strict academic-year extraction (`P1-21`, `P2-27`); prevalidated room-booking confirmation tokens before any URP request and consumed fallback tokens before submission (`P2-01`); aligned MCP schema limits with backend caps and exposed effective library limits, discussion `offset` and account `bulk`/`offset` (`P2-02`, `P2-13`); added paginated attendance fetching, per-record mixed attendance grouping and robust TronClass `globalData` parsing (`P2-13`, `P2-14`, `P2-16`); fixed loopback Host allowlists, IPv6 host normalization, shared public-URL validation, CLI file-I/O error wrapping, non-BMP TOML paths/`cityu-mcp` alias, and debug secret scrubbing (`P2-03`–`P2-06`); tied vault key cache to live keyring state and invalidated logout CSRF tokens with actionable re-auth messaging (`P2-07`, `P2-09`); corrected probe SSO/error classification, redirect/401 handling and download-auth mapping (`P2-08`, `P2-10`); made SemVer prerelease ordering and short HTML truncation safe (`P2-18`).

## [0.9.2] - 2026-12-19

### Security, Reliability & Packaging (v0.9.1 full audit)
- **Library identity & renewal**: Isolated Primo reader identity in `library_account_key` / `library_lineage_id` so a different student's library login cannot contaminate an existing TronClass session; supported both login orders and `/api/user` fallback, while identity-less/conflicting legacy sessions fail closed. Single-item renewal now counts only the requested `loan_id`, handles case variants and `Renewed`/`Loans`/`Data`, and reports missing target rows as unknown. Primo verification and account requests no longer record expected 403s against the shared circuit breaker; HTTP 200 error envelopes and empty/currency-prefixed fine amounts are handled explicitly.
- **Vault, setup & browser login**: `vault.meta.json` is validated as a regular file and corrupt metadata fails closed instead of downgrading to plaintext; keyring resolution traverses every allowlisted native Chainer backend and preserves the key that decrypts the current session; Fernet/validation errors no longer leak decrypted cookies; key cache invalidation follows key-file changes and portable imports rotate subsystem lineages. Setup capability tokens move out of port-wide cookies into the `X-Setup-Token` header with persistent cross-process logout epoch/locking, CSRF tokens are not exhausted anonymously, loopback custom paths are respected, and browser cleanup/validation covers all tabs and process-group children.
- **Downloads, HTTP & confirmations**: Download tickets bind to subsystem session lineage, fail closed without the matching session, deduplicate courseware and logical external resources, reject login-page/non-PDF HTML responses (including direct courseware downloads), use custom vault cache paths, and clean interrupted `.part` files even after slow background completion; failure limits aggregate IPv6 `/64` prefixes and close leftover temp files. Streamable HTTP Host/Origin parsing is authority-strict (case, explicit ports, scheme, loopback/proxy allowlists). Confirmation tokens are per-action, deduplicate identical previews, and only consume after fingerprint validation; `book_seminar_room` consumes immediately before the write POST after read-only checks.
- **URP & room booking**: Serialized seminar-room submissions and matched only new target-campus discussion-room applications using stable row keys and monotonic numeric numbers, removing both false-positive submissions and false-negative `booking_result_unknown`. Availability validates 10-minute steps and past dates in Macau time. URP bootstrap, form state, grade/attendance/timetable parsing, survey errors, thesis categories/JSON decoding, calendar selection/cache, PII redaction, thesis/study-map/workflow output and login-redirect handling were hardened across the URP clients.
- **Privacy, TronClass, materials & ICS**: Hardened path/PII/HTML scrubbers and probe redaction without over-redacting course/department/instructor names; fixed TronClass cache isolation, internal user ID extraction, null lists and announcement pagination. Materials now extract before atomic cache replacement, purge orphan files, wrap parser errors and honor UTF-8 BOM. ICS export fixes UID collisions, empty calendars, control characters, date-only deadlines and symlink/TOCTOU path checks; release scripts enforce non-empty exact checksums, timeout JSON-RPC reads and verify sdist handshakes.
- **Release & documentation**: Fixed PyPI publishing to upload only wheel/sdist artifacts after checksum verification, switched build jobs and Docker image builds to locked `uv` environments, expanded sdist contents and PyPI-safe README links, aligned `SECURITY.md`/`CHANGELOG.md`/CLI documentation, and added dependency audit checks to CI.

## [0.9.1] - 2026-12-19

### Security & Correctness (Issue #12 P0)
- **Docker & download entry**: `docker-compose.yml` now provides `CITYU_TRONCLASS_MCP_PUBLIC_URL` (default `http://127.0.0.1:8765`) and optional `CITYU_TRONCLASS_MCP_VAULT_KEY` passthrough so container courseware/graduation downloads work; explicit `--insecure-http` now propagates to the download broker with a clear warning instead of crashing startup on a non-loopback HTTP `--public-url`.
- **Confirmation safety**: Added an immutable `login_lineage_id` to session records (created on login/import/library login), and confirmation fingerprints now bind to this stable lineage instead of rolling raw cookie values. `renew_library_loans` validates token existence, action, static parameters and lineage before issuing any network preview request, serializes concurrent renewal attempts, and cookie persistence no longer rolls back newer rotations or crosses login lineages.
- **Primo VE account parsing**: Added strict `_primo_truthy()` parsing so `"N"`/`"false"`/`"0"` are never truthy; loan/request/fine/block lookups are now case- and underscore-insensitive, and missing `historicLoans` defaults to `False`.
- **Room booking positive confirmation**: `book_seminar_room` now returns `submitted` only for explicit JSON success, a redirect to the workflow list, or a newly appeared application number on a validated workflow-list page. Unknown/empty HTTP 200 bodies, historical same-room entries, relabeled same-number rows, and gateway timeouts (502/504) return `booking_result_unknown`; hidden/script-only HTML is ignored for both rejection and login-page detection.
- **Keyring isolation**: `ChainerBackend` is unwrapped to a single allowlisted native backend instance, and all keyring reads/writes/deletes (including `logout`) call that instance directly so no operation can fall through to `PlaintextKeyring` or another unsafe sub-backend.
- **Library session merge**: `save_preserving_library` now prefers newly imported/logged-in Primo cookies, strips disallowed/expired cookies, removes stale Primo/CAS entries, rejects all-expired portable bundles, and only inherits a previous library session when both records carry the same immutable `account_key` (masked-hint-only, colliding, and identity-less records fail closed).
- **Browser login reliability**: Unified the CDP tab allowlist across `login-browser` and `login-library` (including Primo, CAS, Brave, extension and Microsoft auth pages), disabled browser session restore, discarded `expires<=0` cookie tombstones (whether or not `session` is present) without hiding later valid cookies, added Windows Brave discovery, and changed failed Primo verification to retry after a 5s cooldown instead of locking a fingerprint for the whole timeout.
- **PII and HTML text**: Masked student IDs in application-center paths (including URL-encoded/double-encoded slashes), expanded sensitive-key rules (`login_name`, `chinese_name`, `first_name`, `last_name`, `avatar_big_url`, `phone_no`, `tel`, `email1`/`email_1`) with nested personal-context propagation, switched video-visit output to a strict field whitelist, and limited HTML stripping to real HTML tags so C++ templates and comparison text survive both plain and mixed HTML.

## [0.9.0] - 2026-12-19

### Changed (Packaging)
- **Optional CLI document parsers (`[cli-docs]`)**: Moved CLI-only `python-docx` and `python-pptx` out of core dependencies into `cityu-tronclass-mcp[cli-docs]` with lazy loading in `materials.py` and an actionable `missing_optional_dependency` hint, keeping standard MCP server installs lean. Explicitly declared direct runtime dependencies `anyio` and `starlette`.
- **Bundled agent skill & Claude Code installer**: Packaged `skills/cityu-tronclass/SKILL.md` inside wheel distributions (`cityu-tronclass-mcp skill export [--out ...]`) and added `--client claude-code` (`~/.claude.json`) to `connect`.

### Security & Correctness (Issue #11 audit)
- **Primo VE library account & login**: Normalized `PRIMO_SAFE_KEYS` to match `normalize_key_name()` so whitelisted loan/request/fine fields and `fineSum` are preserved while sensitive fields remain blocked. Enforced cookie expiry and Primo-only host isolation in `LibraryAccountClient`, excluded `login.cityu.edu.mo` CAS cookies from `session.enc` persistence, refactored `login-library` into a single browser-level CDP polling loop with target refresh and rate-limited private-API verification on Primo cookie changes, and aligned `vault.status()` (`logged_in` / `tronclass_session`) with TronClass readiness.
- **Streamable HTTP & download capability hardening**: Rejected wildcard `*` in `--allowed-hosts`, failed closed (`allowed_hosts_required`) on `0.0.0.0`/`::` or `--trust-proxy` without explicit `--public-url` or `--allowed-hosts`, preserved IPv6 brackets in `Host`/`Origin` checks, allowed `http://` `Origin` when `--insecure-http` is explicitly enabled, and stopped synthesizing `http://127.0.0.1` download links on remote binds without an HTTPS `--public-url`. Prioritized constant-time ticket verification before per-IP failed-probe rate limiting on `/downloads/{token}`, wired `DownloadLinkBroker.close()` into `MCPServer` lifespan, and routed `get_graduation_document_download_link` through one-time brokered download tickets so upstream URP URLs stay out of model context.
- **Schedule export, confirmation tokens & vault isolation**: Fixed mid-week semester starts in `build_timetable_ics` so Monday–Saturday anchors do not shift `+7` days. Stored SHA-256 token digests in `ConfirmationStore` without evicting unexpired tokens (`confirmation_limit_exceeded`), canonicalized room-booking fingerprints, and bound confirmations to subsystem session identity and `renew_all` target `loan_id` sets. Switched keyring safety checks to a native OS backend allowlist (unwrapping `ChainerBackend`) and isolated legacy keyring lookups when `CITYU_TRONCLASS_MCP_HOME` or custom paths are active. Bootstrapped `setup` via `#token=` URL fragment + `HttpOnly; SameSite=Strict` session cookie (rejecting `?token=` queries) and preserved library cookies atomically in `setup` and `import-session`.
- **URP, privacy, CLI & release engineering**: Trimmed same-day past room slots in `Asia/Macau` time and required positive confirmation on `book_seminar_room` HTTP 200 responses (`booking_result_unknown` fallback). Scrubbed `get_user_profile()`, expanded personal-owner privacy containers, and sanitized probe script URLs and colon-suffixed table headers. Preserved config symlinks/modes and guarded conflicting entries in `connect`; routed `stdio` startup errors to `stderr`, added interactive confirmation (`--yes`) to `rooms book`, `--overwrite` to CLI `.ics` exports, and exit code `1` to unauthenticated `status --verify`. Fixed cross-day timetable merging, `_postback` login detection, multi-tile `_bootstrap_edurp` fallback, SemVer pre-release ordering and 3xx handling in `check_latest_release`, full `Field`/`Literal` schemas and `idempotentHint=false` annotations across all 60 MCP tools, `urp_services` modularization with `JSONDecoder.raw_decode`, SHA-pinned CI/Release workflows with `pip-audit` and isolated stdio handshake verification, and `15x` faster offline tests.

## [0.8.5] - 2026-12-19

### Security & Correctness (Issue #10 audit)
- **CLI & startup**: Bare `cityu-tronclass-mcp` (no subcommand) no longer crashes on missing `args.profile`; remote IP binds without an HTTPS public URL now disable download links instead of crashing on startup. Added uvicorn concurrency/proxy-header limits.
- **Session vault & cookie safety**: Preserved cookie expiry when building request jars; removed stale fallback writes so an in-flight request cannot resurrect a logged-out session, and stale sessions cannot merge into a new login. Vault caches now fingerprint inode/mtime/size, clear and reload the key once on `InvalidToken` (fixing long-lived server `vault_corrupted` after external logout/relogin), isolate keyring accounts per data directory, reject non-native/plaintext keyring backends, require ≥16-char env passphrases with PBKDF2 derivation (legacy sessions still decrypt), reject symlink/hardlink/owner-mismatched vault files, and use bounded non-blocking cross-process locks with symlink rejection on both POSIX and Windows. `logout` and `cache clear` now also purge `cache/agent_downloads`.
- **Login flows**: `login-library` now verifies the captured Primo cookies against the private account API before accepting login instead of exiting on the initial anonymous page; browser/CDP tab allowlists require HTTPS (no `data:`), timetable URLs are validated, and all login paths preserve existing library cookies safely. Setup web adds a per-launch URL capability token, strict Origin port matching, request timeouts, async-safe UI handling, and a library-login entry; legacy password login is serialized with built-in 5-failure/60-second lockout.
- **Write safety**: Added server-side two-phase confirmation: `preview_library_renewal` and `preview_seminar_room_booking` issue single-use, 5-minute tokens bound to the exact action and parameter fingerprint; `renew_library_loans` and `book_seminar_room` require the token and consume it before any submission (tool count 58 → 60). `book_seminar_room` validates 10-minute steps, checks 2xx response bodies for failure/login payloads rather than assuming success, and remains non-retrying. `renew_library_loans` previews renewable loans, counts only `renewed == "Y"`, and reports partial failures.
- **ICS export**: Sanitized calendar header fields against CR/LF injection, re-checked `.ics` suffix after symlink resolution and rejected symlinks, made `overwrite=false` atomic at write time, fixed Sunday-start semester anchoring, and made cancelled/makeup event UIDs distinct while keeping them stable across location/time edits. `XDG_DOWNLOAD_DIR` is limited to absolute Linux paths and `CITYU_TRONCLASS_MCP_EXPORT_DIR` must be absolute.
- **Codex/JSON config**: Added `tomlkit` for lossless Codex TOML edits that preserve comments, `env`, nested tables, quoted `[mcp_servers."cityu-tronclass"]` headers, and custom `serve` flags on re-apply; supports `CODEX_HOME`; JSON clients also preserve custom serve flags; backups move to an owner-only data directory with `0600` permissions.
- **HTTP/ASGI hardening**: Bearer auth compares raw bytes and rejects non-ASCII or duplicate `Authorization` headers (401), enables Host/Origin transport security in non-loopback modes (driven by bind host, `--allowed-hosts`, `--public-url`), rate-limits `/downloads/{token}` on ASGI too, rejects HEAD before consuming tickets, and streams with guaranteed temp-file cleanup.
- **URP/timetable/privacy/parsing**: Unified internal HTTP clients to `trust_env=False`; enforced HTTPS/host/port/no-userinfo in `ensure_allowed_url`; stopped resource-level 403s from tripping circuit breakers; added URP login-page detection, tuition redirect handling, survey error handling/status classification, date-range auto-scan/single-day filtering and postback validation in timetables; fixed duplicate rate-limit wait; fixed double `source_path` prefixes, Primo cookie persistence, and true field whitelist in library accounts; fixed thesis/calendar empty-page crashes and room identifier/empty-`Used` parsing; fixed camelCase privacy normalization and probe UID/header redaction; Office ZIP validation now counts actual streaming decompressed bytes; caches now invalidate when the session identity changes; `minimal` profile hides all sensitive v0.8.x tools and unknown disabled tool names fail closed.
- **Download ticket timing**: Tickets now store only a SHA-256 digest; verification hashes the provided token once and always performs exactly `max_pending` constant-time comparisons regardless of pending ticket count.

## [0.8.1] - 2026-12-19

### Security & Documentation (Issue #9)
- **Built-in password login throttle**: Moved `LoginAttemptLimiter` into `auth.py` and wired it into `KeycloakCasAuth.login_with_password()` itself, so the legacy 5-consecutive-failure / 60-second lockout protects the setup page `/api/login`, CLI, and any future direct caller. The setup endpoint maps `too_many_attempts` to HTTP 429 with `Retry-After`; a successful login resets the counter. `setup_web` still re-exports the limiter and constants for compatibility.
- **Accurate password wording**: `SECURITY.md` now states that legacy Keycloak CAS passwords are ordinary in-memory Python strings used only for the HTTPS POST, never written to disk or logs, and not actively zeroed in memory.
- **Fallback key warning**: README now highlights that containers without OS Keyring write `.vault.key` in plaintext beside `session.enc` unless `CITYU_TRONCLASS_MCP_VAULT_KEY` is injected (recommended via environment variable or Docker secret).
- **Fixed-count download ticket comparison**: `DownloadLinkBroker.consume()` hashes the provided token and always performs `max_pending` constant-time digest comparisons under lock, so timing does not reveal the pending-ticket count. Added tests for fixed comparison count and for keeping the orphan `.agent_<upload_id>_*.part` naming synchronized with the orphan-cleanup regex.
- Confirmed `book_seminar_room` uses the non-retrying single-submission POST path (`_request_post_once`, `max_retries=0`).

## [0.8.0] - 2026-12-19

### Added
- **TronClass course attendance (`get_course_attendance`, CLI `attendance`)**: Matches the native TronClass CityU calculation verified from the attendance page: only `scored=true` records count; applies `absent_bonus` thresholds (`on_personal_leave_as_absence`, `on_sick_leave_as_absence`, late/early thresholds and `late_combine_early_as_absence`); uses `rollcall-score.rollcall_count` as the denominator when > 0 (falling back to scored group counts otherwise); returns the native attendance percentage, counts, rules, grade-weight percentage, and whitelisted per-session records with `counted`, status labels, and whether each record affects the rate. The numeric internal TronClass user ID is obtained from homepage `globalData`, cached in memory, and never returned.
- **TronClass discussions and learning analytics (`list_discussion_topics`, `get_discussion_topic`, `get_course_learning_analytics`)**: Lists forum/group-discussion categories and paginated topic summaries, reads topic replies and nested comments, and returns course learning analytics (study completeness, class averages, homework/rollcall/attendance metrics, and video visits). HTML is converted to plain text, author identities and sensitive fields are stripped, and internal user IDs are never returned.
- **URP seminar room availability & booking (`get_seminar_room_availability`, `book_seminar_room`, CLI `rooms availability|book`)**: Supports URP `服務申請` room booking for Taipa Library (category `01`, template `4145`) and Golden Dragon Library (category `05`, template `4089`). Availability returns campus open hours, booking window, rooms/capacities, busy and bookable free time slots, and rooms available for an exact requested slot. Booking validates UI-derived rules (30–180 minutes, open hours, booking window), re-checks daily timetable and `GetAvailableRoom`, builds the exact native venue string and workflow form payload, and submits once without automatic retry; submissions still require school approval.
- **URP academic and student services (read-only)**:
  - `get_student_status`: registration history, study/enrollment/academic status, and online transcript availability with pending-survey warning.
  - `get_thesis_plan`, `list_thesis_categories`, `search_thesis_base`, `get_thesis_detail`: thesis plan status and thesis-base browsing by faculty/subject (plus best-effort keyword search and detail metadata/abstracts).
  - `get_graduation_documents`, `get_graduation_document_download_link`: graduation eligibility and document types; short-lived URP download URL only when eligible and explicitly requested.
  - `get_teaching_evaluations`: pending teaching-evaluation questionnaires and semester type (no answers are submitted).
  - `get_course_selection_announcement`: current course-selection phase, schedule, announcements, and target audiences (no course registration).
  - `list_service_application_templates`, `get_service_application_template`, `list_my_service_applications`: URP workflow templates, field definitions, and the user's own applications (applicant name/student number omitted; no forms submitted).
- **CityU Library Primo VE personal account (`get_library_account`, `renew_library_loans`, CLI `login-library`)**: Adds an interactive local-browser login that captures only Primo VE and CityU CAS cookies and merges them into the existing encrypted vault. `get_library_account` supports `summary`/`loans`/`requests`/`fines`/`blocks`/`all` and active or historic loans; `renew_library_loans` renews one loan or all renewable loans with a non-retrying POST (explicit user request only). Patron IDs, emails, phone numbers, and addresses are removed from outputs.
- **CLI additions**: `attendance <course_id>`, `rooms availability|book`, and `login-library`.

### Security & Documentation
- Attendance records use a strict whitelist and never expose the internal numeric user ID or non-whitelisted upstream fields.
- Seminar room booking and library renewal are the only two user-initiated write operations (`destructiveHint=true`); both require explicit user request and neither is automatically retried. Applicant identity and internal form metadata stay between MCP and URP and are never returned in tool output.
- Discussion, learning-analytics, URP academic-service, and library-account responses use whitelists/redaction; HTML from external systems is returned as untrusted plain text. README, SECURITY, and `skills/cityu-tronclass/SKILL.md` document the boundaries, `login-library`, and explicit-request workflows.
- Updated MCP tool count from 38 to 58 (12 system/public/library-account, 22 TronClass, 21 URP, 3 `.ics`) and added offline tests for native attendance formulas, discussions/analytics sanitization, URP academic parsers and mocked services, library account/renewal behavior, room availability parsing, booking payload generation, validation, and non-retrying submissions.

## [0.7.1] - 2026-12-18

### Security, Privacy & Packaging (Issue #8)
- **Tutoring response sanitization**: `search_teacher_tutoring` now runs upstream `Sirs`, `TimePeriods`, bootstrap semester, week days, and departments through the shared response scrubber instead of returning raw URP JSON.
- **Unified redaction policy**: Added `privacy.py` as the single shared sensitive-key source for TronClass responses, URP responses, and schema probe reports. The policy normalizes snake_case/kebab-case/PascalCase/camelCase keys and covers student/staff/teacher IDs, card numbers, passport numbers, phone/extension/fax, email, avatar/photo, address, birthday/DOB, and related fields while preserving course/instructor display names where required and preserving `token_count`. Schema probes keep a stricter substring policy that also redacts names.
- **Safe Docker image defaults**: `Dockerfile` now defaults to loopback-only binding inside the container without `--allow-remote`/`--insecure-http`; `docker-compose.yml` explicitly overrides the command for the loopback host port-mapping deployment model.
- **Test naming cleanup**: Renamed test functions in `tests/test_issue1_regressions.py` to `test_issue1_itemN_*` / `test_issue1_items...` so "issueN" refers only to actual GitHub issue numbers.

## [0.7.0] - 2026-12-18

### Security & Reliability (Issue #6)
- **Setup password endpoint lockout**: The legacy local `/api/login` endpoint now allows 5 consecutive failed attempts, then returns HTTP 429 with `too_many_attempts` and a `Retry-After` header for a 60-second local lockout; a successful login resets the counter.
- **Rotating, expiring CSRF tokens**: Setup pages now issue a fresh CSRF token on every `GET /`; tokens are stored in a bounded pool and expire after 10 minutes instead of reusing one server-lifetime token.
- **Local download helper rate limit**: The stdio loopback download server now enforces a 60-request / 10-second sliding window and closes excess connections instead of returning a body.
- **Cache cleanup locking**: Expired material cache entries and orphan `.download` / `.part` files are purged under per-`upload_id` in-process and cross-process locks, and expiry/age is re-checked after locking to avoid TOCTOU races with active downloads or refreshes.
- **Truly hidden disabled tools**: `get_capabilities` now returns `disabled_tool_count` instead of exposing the names of disabled tools; disabled tools remain absent from `tools/list` and direct calls still return `tool_disabled`.

## [0.6.3] - 2026-12-17

### Security & Docs
- **Persistent browser-profile transparency and controls**: README and SECURITY now state explicitly that the default `browser-profile` contains Microsoft/CityU SSO session data protected only by OS account permissions and browser storage, not by the project's Fernet/Keyring vault, and is weaker than `session.enc`. The first persistent `login-browser` run prints a one-time risk warning to stderr, and `CITYU_TRONCLASS_MCP_EPHEMERAL=1` (or `--ephemeral`) uses a temporary profile deleted after login. `logout` continues to remove the persistent profile.
- **One-time download capability hardening**: Download tokens are compared with `hmac.compare_digest` under lock; invalid, expired, and already-used tokens share the same 404 response. Added tests for the default 120s expiry at 121s, concurrent single-use redemption, and token absence from logs. Uvicorn access logging is disabled by default so `/downloads/<token>` paths are not recorded.
- **Active rollcall whitelist**: `list_active_rollcalls` now returns only safe metadata fields (course, status/active, timing) and drops numeric codes, PINs, QR payloads, location, coordinates, and other unexpected upstream fields.
- **Rate-limit circuit breaker and URP retry**: Added process-wide per-host circuit breakers that open for 60 seconds after 3 consecutive HTTP 429/403 responses and expose `已熔斷` / `正常` state via `status` and `get_capabilities` (`circuit_breakers`). URP GET and POST requests now use the same 429/5xx retry/backoff path as TronClass and public modules.
- **Optional tool disabling**: Added `CITYU_TRONCLASS_MCP_DISABLE_TOOLS` and `serve --profile minimal` to hide high-sensitivity tools (grades, exams, tuition, study map, course selection) from `tools/list`; `get_capabilities` reports `disabled_tools`, and direct calls return `tool_disabled`.
- **Documentation and release hygiene**: Added the unofficial-tool / school IT policy / own-account disclaimer to README, documented `CITYU_TRONCLASS_MCP_EPHEMERAL` and session-passphrase env handling, added a loopback-only warning comment to `docker-compose.yml`, and added `CDP` dynamic-port/timeout-cleanup tests.

## [0.6.2] - 2026-12-17

### Long-Lived Browser SSO
- `login-browser` now keeps a dedicated owner-only browser profile under the local app data `browser-profile` directory so Microsoft/CityU SSO can be reused to refresh expired MCP sessions without repeating the full Authenticator flow each time. Use `login-browser --ephemeral` for a temporary profile that is deleted after login; `logout` removes the persistent profile along with the encrypted session.

## [0.6.1] - 2026-12-17

### Security, Agent Downloads & CI Fixes
- **Setup page CSP fix**: Replaced inline `onclick`/`onsubmit` attributes (blocked by the nonce-only CSP) with nonce-script `addEventListener` bindings and explicit POST form actions; prevents passwords/cookies from falling back to GET URLs and browser history.
- **Agent-controlled courseware downloads**: Replaced MCP `read_course_file` with `list_course_files` location metadata and `get_course_file_download_link`, which enforces `course_id` ownership and `allow_download`, returns a 120-second single-use capability URL, and lets the working Agent download via HTTP for both stdio (loopback helper) and Streamable HTTP (configured public URL).
- **Hardening**: CDP WebSocket now bypasses `HTTP_PROXY` via a pre-connected loopback socket; non-loopback HTTP fails closed without TLS/`--trust-proxy` unless `--insecure-http` is explicit; public placeholder Bearer tokens are rejected; Windows/POSIX vault permission failures now abort instead of being silently cached; CLI Office/PDF parsing gained archive/page/character limits.
- **Latency & URP SSO fix**: URP no longer rejects `tcidentity.cityu.edu.mo` before using the saved CityU CAS cookie, eliminating the false `needs_browser_sso` fallback that made Agent queries take minutes. Default shared limits are raised to 120 RPM for TronClass/URP (override with `CITYU_TRONCLASS_MCP_RPM` / `CITYU_TRONCLASS_MCP_URP_RPM`), course listings/module indexes are cached for 30 seconds/10 minutes, and `get_my_timetable` supports `start_date`/`end_date` so month queries fetch only overlapping weeks. `allow_download` is still freshly checked when the one-time download URL is consumed.
- **CI**: The hosted `macos-verify` job caused 15-minute runner-acquisition cancellations on push. macOS verification is now opt-in via `workflow_dispatch`, while normal CI remains fully blocking on Linux/Windows test and wheel-build jobs.

## [0.6.0] - 2026-12-17

### Fixed, Hardened & Improved (Issue #2 & CI)
- **Material Concurrency & Compliance**: Fixed concurrent download temp-file races with per-`upload_id` locks, unique `mkstemp` `.download` staging, atomic `.meta.json`/`.extracted.txt` replacement, and age-gated (>10 min) orphan purge; added optional `course_id` `allow_download=false` compliance check (`download_not_allowed`).
- **Fast Current-Week Timetable & Pagination**: `get_my_timetable` now defaults to `scope="week"` (auto-detecting the active teaching week in 1 request instead of 15–20 postbacks), while `scope="semester"` supports `sessions_offset` / `sessions_limit` pagination (`export_my_timetable_to_ics` continues full-semester export).
- **Docker / Headless Session Portability & URP Diagnostics**: Added PBKDF2-encrypted `export-session` / `import-session` CLI commands, `CITYU_TRONCLASS_MCP_VAULT_KEY` env key derivation (`env_key`), `urp_session` + `urp_warning` visibility in `status` / `get_capabilities` (no longer swallowing URP warm-up errors silently).
- **Security Headers, HTML Sanitization, Exact PII Redaction & Non-Loopback Warnings**: Added CSP nonce + clickjacking headers (`X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`) to `setup_web.py`; stripped TronClass HTML to plain text + added `"trust": "external"`; replaced substring PII matching with exact/regex keys + student/author name redaction while preserving instructor names and `token_count`; warned on plaintext non-loopback HTTP unless `--trust-proxy` or `--ssl-certfile` is provided; aborted `login-browser` if unexpected external CDP tabs open.
- **Performance, Resiliency & Config Safety**: Cached `build_ssl_context()`, `SessionVault` key & `(mtime_ns, size)` decrypted session, and applied Windows `(OI)(CI)` ACLs once per data dir; added exact URL host/path login redirect detection; added GET retry/backoff on 429/5xx/timeouts + wired `library_public`, `registry_public`, and `calendar_public` through `get_shared_rate_limiter`; handled `24:00` end times, skipped corrupt URP rows gracefully, and bounded `CourseMeeting.weeks` (1..30) and `meetings` (<=100); preserved existing user fields (`env`, etc.) and created timestamped `.bak` backups on `connect --apply`.
- **CI Workflow**: Upgraded GitHub Actions to `checkout@v7`, `setup-python@v7`, `upload-artifact@v7`, `download-artifact@v8`, and consolidated macOS checks into one `macos-verify` job to avoid hosted macOS runner acquisition timeouts.

## [0.5.0] - 2026-12-17

### Security & Reliability Hardening (Issue #1)
- **Tighter MCP `.ics` Export Sandbox**: MCP export tools now exclude untrusted `cwd` and reject filesystem roots (`/`, `C:\`), restricting writes to `~/Downloads` or `CITYU_TRONCLASS_MCP_EXPORT_DIR` while keeping `cwd` relative support for explicit CLI commands (`export-timetable-ics`, `export-todos-ics`).
- **RFC 5545 `VTIMEZONE` & Stable UIDs**: `.ics` generation now emits `VTIMEZONE` (`TZID:Asia/Macau`) via `cal.add_missing_timezones()` (`icalendar>=6.1`), uses stable event UIDs across classroom/deadline updates, includes `LAST-MODIFIED`, and omits bulky `ics_content` from MCP responses when written to `output_path` (override with `include_content=True`).
- **Non-Blocking Async Tools & Shared Host Rate Limiting**: Wrapped all 38 MCP tools as `async` handlers running via `anyio.to_thread.run_sync`, introduced process-wide per-host `RateLimiter` sharing, and injected the shared `TronClassClient` into URP clients.
- **Cross-Process Vault Lock & Normalized Cookie Pruning**: Added re-entrant cross-process file locking (`msvcrt` / `fcntl`), normalized cookie deduplication keys, pruned server-deleted cookies on save, and disclosed `fallback_file` security boundary in `status`.
- **Loopback HTTP Auth & Connection Guards**: Auto-generates an ephemeral Bearer token on loopback Streamable HTTP unless `--no-auth` is passed, rejects `websocket` / non-HTTP scopes (`1008`), enforces loopback DNS rebinding `TransportSecuritySettings`, supports `--ssl-certfile` / `--ssl-keyfile`, and explicitly declares `uvicorn>=0.34` in `pyproject.toml` with lazy CLI import.
- **Cache Hygiene & Setup Origin Check**: `logout` now clears downloaded materials cache by default (`--keep-cache` to preserve), added `cityu-tronclass-mcp cache clear`, auto-purges expired material/calendar caches and orphan `.download` files, and fixed `require_origin_match=True` handling in `setup_web.py`.
- **Materials Streaming, Browser SSO Resilience & PII Scrubbing**: Streamed direct 200 courseware downloads without full memory buffering, disambiguated 403/login redirects, cached extracted upload text (`.extracted.txt`) + Application Center UID/permissions, isolated `.bak` atomic client config backups on `connect --apply`, scrubbed nested payloads > depth 8 (`<truncated>`) plus assignment `meta` and `user_no`, added `CITYU_TRONCLASS_MCP_DEBUG=1` scrubbed tracebacks, and auto-generated `get_capabilities` tool lists from `@tool` registration.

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
