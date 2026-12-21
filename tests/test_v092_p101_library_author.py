"""Regression tests for v0.9.2 P1-01: library book authors must not be redacted."""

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


def test_generic_privacy_still_redacts_author_and_personal_names_by_default() -> None:
    payload = {
        "author": "Private Person",
        "user": {"author": "Nested Private Person", "name": "Student Alice", "id": 85584},
        "created_by": "Private Creator",
        "students": ["Student Bob", "B22091234", 85584],
        "email": "private@example.test",
        "author_id": "AUTHOR-PRIVATE-ID",
    }

    scrubbed = privacy.scrub_sensitive_fields(payload)
    assert scrubbed["author"] == "<redacted>"
    assert scrubbed["user"]["author"] == "<redacted>"
    assert scrubbed["user"]["name"] == "<redacted>"
    assert scrubbed["user"]["id"] == "<redacted>"
    assert scrubbed["created_by"] == "<redacted>"
    assert scrubbed["students"] == ["<redacted>", "<redacted>", "<redacted>"]
    assert scrubbed["email"] == "<redacted>"
    assert scrubbed["author_id"] == "<redacted>"
    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in ("Private Person", "Nested Private Person", "Student Alice", "Private Creator"):
        assert secret not in dumped


def test_exempt_keys_preserves_book_author_but_stays_scoped_to_safe_contexts() -> None:
    exempt = {"author"}
    scrubbed = privacy.scrub_sensitive_fields(
        {
            "author": "Thomas H. Cormen",
            "Author": "Charles E. Leiserson",
            "title": "Introduction to Algorithms",
            "loan": {"author": "Nested Book Author", "title": "CLRS"},
            "authors": "Ronald L. Rivest",
            "owner": "Private Owner",
            "created_by": "Private Creator",
            "author_id": "AUTHOR-PRIVATE-ID",
            "email": "private@example.test",
            "user": {
                "name": "Student Alice",
                "id": 85584,
                "author": "Nested Private Person",
                "authors": ["Private List Person"],
            },
            "students": ["Student Bob", "B22091234", 85584],
            "structured_author": {
                "author": {
                    "name": "Structured Private Author",
                    "id": 7,
                    "department": {"name": "Computer Science"},
                }
            },
        },
        exempt_keys=exempt,
    )

    assert scrubbed["author"] == "Thomas H. Cormen"
    assert scrubbed["Author"] == "Charles E. Leiserson"
    assert scrubbed["title"] == "Introduction to Algorithms"
    assert scrubbed["loan"]["author"] == "Nested Book Author"

    # Exemption is a named-key mechanism, not a removal of the generic privacy rule.
    assert scrubbed["authors"] == "<redacted>"
    assert scrubbed["owner"] == "<redacted>"
    assert scrubbed["created_by"] == "<redacted>"
    assert scrubbed["author_id"] == "<redacted>"
    assert scrubbed["email"] == "<redacted>"
    assert scrubbed["user"]["name"] == "<redacted>"
    assert scrubbed["user"]["id"] == "<redacted>"
    assert scrubbed["user"]["author"] == "<redacted>"
    assert scrubbed["user"]["authors"] == ["<redacted>"]
    assert scrubbed["students"] == ["<redacted>", "<redacted>", "<redacted>"]
    assert scrubbed["structured_author"]["author"]["name"] == "<redacted>"
    assert scrubbed["structured_author"]["author"]["id"] == "<redacted>"
    assert scrubbed["structured_author"]["author"]["department"]["name"] == "Computer Science"

    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in (
        "Private Owner",
        "Private Creator",
        "AUTHOR-PRIVATE-ID",
        "private@example.test",
        "Student Alice",
        "Nested Private Person",
        "Student Bob",
        "B22091234",
        "Structured Private Author",
    ):
        assert secret not in dumped


def test_personal_owner_author_lists_remain_redacted_under_exemption() -> None:
    exempt = frozenset({"author"})

    listed = privacy.scrub_sensitive_fields(
        {"author": ["Thomas H. Cormen", "Charles E. Leiserson"]},
        exempt_keys=exempt,
    )
    assert listed["author"] == ["Thomas H. Cormen", "Charles E. Leiserson"]

    nested_personal = privacy.scrub_sensitive_fields(
        {
            "user": {"author": ["Private Person One", "Private Person Two"]},
            "created_by": {"author": ["Private Creator"]},
        },
        exempt_keys=exempt,
    )
    assert nested_personal["user"]["author"] == ["<redacted>", "<redacted>"]
    assert nested_personal["created_by"]["author"] == ["<redacted>"]


def test_exemption_registry_is_extensible_for_other_bibliographic_keys() -> None:
    exempt = frozenset({"author", "submitter"})
    scrubbed = privacy.scrub_sensitive_fields(
        {
            "author": "Book Author",
            "submitter": "Cataloguer Name",
            "user": {"submitter": "Private Submitter"},
        },
        exempt_keys=exempt,
    )
    assert scrubbed["author"] == "Book Author"
    assert scrubbed["submitter"] == "Cataloguer Name"
    assert scrubbed["user"]["submitter"] == "<redacted>"

    default_scrubbed = privacy.scrub_sensitive_fields({"submitter": "Cataloguer Name"})
    assert default_scrubbed["submitter"] == "<redacted>"


def test_sanitize_record_preserves_book_authors_and_drops_private_patron_fields() -> None:
    sanitized = _sanitize_record(
        {
            "loanid": "L1",
            "title": "Introduction to Algorithms",
            "Author": "Thomas H. Cormen",
            "patronId": "PRIVATE_PATRON",
            "patronName": "Private Patron Name",
            "email": "private@example.test",
            "author_id": "AUTHOR-PRIVATE-ID",
            "user": {"name": "Private User", "author": "Nested Private Person", "id": 85584},
            "loan": {
                "author": "Nested Book Author",
                "title": "Nested Title",
                "patronId": "NESTED_PATRON",
            },
            "authorList": ["Unsafe Unlisted Field"],
        }
    )
    assert sanitized == {
        "loanid": "L1",
        "title": "Introduction to Algorithms",
        "Author": "Thomas H. Cormen",
        "loan": {
            "author": "Nested Book Author",
            "title": "Nested Title",
        },
    }
    dumped = json.dumps(sanitized, ensure_ascii=False)
    for secret in (
        "PRIVATE_PATRON",
        "Private Patron Name",
        "private@example.test",
        "AUTHOR-PRIVATE-ID",
        "Private User",
        "Nested Private Person",
        "NESTED_PATRON",
        "Unsafe Unlisted Field",
    ):
        assert secret not in dumped


def test_format_loan_request_and_fine_preserve_book_authors() -> None:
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

    request = _format_request(
        {
            "requestId": "R1",
            "title": "Operating Systems",
            "author": "Andrew S. Tanenbaum",
            "patronId": "PRIVATE_PATRON",
        }
    )
    assert request["id"] == "R1"
    assert request["request_id"] == "R1"
    assert request["author"] == "Andrew S. Tanenbaum"

    fine = _format_fine(
        {
            "fineId": "F1",
            "fineSum": "12.5",
            "title": "Overdue Book",
            "author": "Andrew S. Tanenbaum",
            "patronId": "PRIVATE_PATRON",
        }
    )
    assert fine["fine_id"] == "F1"
    assert fine["author"] == "Andrew S. Tanenbaum"
    assert fine["amount"] == 12.5

    dumped = json.dumps({"loan": loan, "request": request, "fine": fine}, ensure_ascii=False)
    assert "PRIVATE_PATRON" not in dumped


def _build_primo_client() -> LibraryAccountClient:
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
    assert isolated_env.exists()
    client = _build_primo_client()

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
