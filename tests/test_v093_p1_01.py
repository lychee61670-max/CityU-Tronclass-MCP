"""Regression tests for Issue #13 P1-01 library book authors being redacted."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from cityu_tronclass_mcp import config, privacy
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _format_fine,
    _format_loan,
    _format_request,
    _sanitize_record,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def test_scrub_sensitive_fields_exempt_keys_preserves_author_without_weakening_privacy() -> None:
    exempt = frozenset({"author"})

    # Default behavior is backward compatible: author remains a personal-owner container.
    assert privacy.scrub_sensitive_fields({"author": "Thomas H. Cormen"}) == {"author": "<redacted>"}

    scrubbed = privacy.scrub_sensitive_fields(
        {
            "author": "Thomas H. Cormen",
            "Author": "Charles E. Leiserson",
            "authors": "Ronald L. Rivest",
            "title": "Introduction to Algorithms",
            "owner": "Private Owner",
            "created_by": "Private Creator",
            "user": {"name": "Private User", "id": 85584},
            "author_id": 123456,
            "email": "private@example.test",
            "patronId": "PRIVATE_PATRON",
            "loan": {"author": "Nested Book Author", "patronId": "NESTED_SECRET"},
        },
        exempt_keys=exempt,
    )
    assert scrubbed["author"] == "Thomas H. Cormen"
    assert scrubbed["Author"] == "Charles E. Leiserson"
    assert scrubbed["title"] == "Introduction to Algorithms"
    assert scrubbed["loan"]["author"] == "Nested Book Author"

    # Exemption is scoped to the named key and never bypasses explicit privacy rules.
    assert scrubbed["authors"] == "<redacted>"
    assert scrubbed["owner"] == "<redacted>"
    assert scrubbed["created_by"] == "<redacted>"
    assert scrubbed["user"]["name"] == "<redacted>"
    assert scrubbed["user"]["id"] == "<redacted>"
    assert scrubbed["author_id"] == "<redacted>"
    assert scrubbed["email"] == "<redacted>"
    assert scrubbed["patronId"] == "<redacted>"
    assert scrubbed["loan"]["patronId"] == "<redacted>"


def test_scrub_sensitive_fields_exempt_author_keeps_lists_but_scrubs_structured_author() -> None:
    exempt = frozenset({"author"})

    listed = privacy.scrub_sensitive_fields(
        {"author": ["Thomas H. Cormen", "Charles E. Leiserson"]},
        exempt_keys=exempt,
    )
    assert listed["author"] == ["Thomas H. Cormen", "Charles E. Leiserson"]

    structured = privacy.scrub_sensitive_fields(
        {
            "author": {
                "name": "Student Alice",
                "code": "B22090001",
                "department": {"name": "Computer Science"},
            }
        },
        exempt_keys=exempt,
    )
    assert structured["author"]["name"] == "<redacted>"
    assert structured["author"]["code"] == "<redacted>"
    assert structured["author"]["department"]["name"] == "Computer Science"


def test_sanitize_record_keeps_book_author_and_drops_private_patron_fields() -> None:
    sanitized = _sanitize_record(
        {
            "loanid": "L1",
            "title": "Introduction to Algorithms",
            "author": "Thomas H. Cormen",
            "patronId": "PRIVATE_PATRON",
            "email": "private@example.test",
            "author_id": "AUTHOR-PRIVATE-ID",
            "user": {"name": "Private User", "id": 85584},
            "loan": {
                "author": "Nested Book Author",
                "title": "Nested Title",
                "patronId": "NESTED_PATRON",
            },
        }
    )
    assert sanitized == {
        "loanid": "L1",
        "title": "Introduction to Algorithms",
        "author": "Thomas H. Cormen",
        "loan": {
            "author": "Nested Book Author",
            "title": "Nested Title",
        },
    }
    dumped = json.dumps(sanitized, ensure_ascii=False)
    for secret in (
        "PRIVATE_PATRON",
        "private@example.test",
        "AUTHOR-PRIVATE-ID",
        "Private User",
        "NESTED_PATRON",
    ):
        assert secret not in dumped


def test_format_loan_request_and_fine_preserve_book_author() -> None:
    loan = _format_loan(
        {
            "loanid": "L1",
            "title": "Introduction to Algorithms",
            "author": "Thomas H. Cormen",
            "dueDate": "2026-12-31",
            "loanDate": "2026-12-01",
            "status": "ACTIVE",
            "location": "Main Library",
            "callNumber": "QA76.6 .C662 2022",
            "canRenew": True,
            "patronId": "PRIVATE_PATRON",
        }
    )
    assert loan["loan_id"] == "L1"
    assert loan["title"] == "Introduction to Algorithms"
    assert loan["author"] == "Thomas H. Cormen"
    assert loan["details"]["author"] == "Thomas H. Cormen"
    assert loan["due_date"] == "2026-12-31"
    assert loan["can_renew"] is True
    assert "PRIVATE_PATRON" not in json.dumps(loan, ensure_ascii=False)

    request = _format_request(
        {
            "requestId": "R1",
            "title": "Operating Systems",
            "author": "Andrew S. Tanenbaum",
            "patronId": "PRIVATE_PATRON",
        }
    )
    assert request["author"] == "Andrew S. Tanenbaum"
    assert request["id"] == "R1"
    assert "PRIVATE_PATRON" not in json.dumps(request, ensure_ascii=False)

    fine = _format_fine(
        {
            "fineId": "F1",
            "fineSum": "12.5",
            "title": "Overdue Book",
            "author": "Andrew S. Tanenbaum",
            "patronId": "PRIVATE_PATRON",
        }
    )
    assert fine["author"] == "Andrew S. Tanenbaum"
    assert fine["amount"] == 12.5
    assert "PRIVATE_PATRON" not in json.dumps(fine, ensure_ascii=False)


def _primo_client() -> LibraryAccountClient:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value="primo-session", domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/myaccount/loans"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "loans": {
                            "loan": [
                                {
                                    "id": "L1",
                                    "title": "Introduction to Algorithms",
                                    "author": "Thomas H. Cormen",
                                    "dueDate": "2026-12-31",
                                    "loanDate": "2026-12-01",
                                    "patronId": "PRIVATE_PATRON",
                                    "patronName": "Private Patron Name",
                                }
                            ]
                        }
                    },
                },
            )
        if path.endswith("/myaccount/requests"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "requests": {
                            "request": [
                                {
                                    "requestId": "R1",
                                    "title": "Operating Systems",
                                    "author": "Andrew S. Tanenbaum",
                                    "patronId": "PRIVATE_PATRON",
                                }
                            ]
                        }
                    },
                },
            )
        if path.endswith("/myaccount/fines"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "fines": {
                            "fine": [
                                {
                                    "fineId": "F1",
                                    "fineSum": "12.5",
                                    "title": "Overdue Book",
                                    "author": "Andrew S. Tanenbaum",
                                    "patronId": "PRIVATE_PATRON",
                                }
                            ]
                        }
                    },
                },
            )
        return httpx.Response(404)

    return LibraryAccountClient(vault, transport=httpx.MockTransport(handler))


def test_library_account_client_preserves_authors_in_loans_requests_and_fines(
    isolated_env: Path,
) -> None:
    client = _primo_client()

    loans = client.get_loans()
    assert loans["loans"][0]["author"] == "Thomas H. Cormen"
    assert loans["loans"][0]["details"]["author"] == "Thomas H. Cormen"

    requests = client.get_requests()
    assert requests["items"][0]["author"] == "Andrew S. Tanenbaum"

    fines = client.get_fines()
    assert fines["items"][0]["author"] == "Andrew S. Tanenbaum"

    dumped = json.dumps({"loans": loans, "requests": requests, "fines": fines}, ensure_ascii=False)
    assert "PRIVATE_PATRON" not in dumped
    assert "Private Patron Name" not in dumped
