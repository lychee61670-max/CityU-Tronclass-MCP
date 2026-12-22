# Contributing to CityU-Tronclass-MCP

Thank you for helping improve `CityU-Tronclass-MCP` for City University of Macau students!

## Development Setup

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e ".[dev]"
pytest -q
ruff check .
```

## Privacy & Security Checklist (Mandatory Before Submitting PRs or Issues)

1. **Never commit personal data**: Do not include real student IDs (`F...`), student names, session cookies, `.ics` exports, or unsanitized HTML dumps in tests, docs, or issues.
2. **Use sanitized probe reports**: When sharing endpoint structures in an issue, run `cityu-tronclass-mcp probe --out probe-report-sanitized.json` and inspect the JSON first to ensure no personal data appears.
3. **Keep credentials out of MCP**: Never add password, cookie, or token parameters to MCP tools or client configs.
4. **Preserve host allowlists**: TronClass/URP session cookies may only be sent to `tronclass.cityu.edu.mo`, `tcidentity.cityu.edu.mo`, and `urp.cityu.edu.mo`; library-account cookies captured by `login-library` may only be sent to `cityumo.primo.exlibrisgroup.com` (exact-host cookies from `login.cityu.edu.mo` are used only for the login flow). Signed file downloads (`tcmedia.cityu.edu.mo`) must remain cookieless.
5. **No prohibited automation**: PRs implementing automatic attendance rollcall or PIN guessing will not be accepted.

## Test Naming

- Files named `tests/test_issue<N>_regressions.py`, `tests/test_issue<N>_<topic>.py`, or legacy `tests/test_v09x_*` suites correspond to the relevant GitHub issue or release audit and must keep user-visible regression coverage.
- Individual items from the legacy GitHub Issue #1 review use `test_issue1_item<N>_*` (or `test_issue1_items...`) names inside `tests/test_issue1_regressions.py`.
