"""Regression tests for Issue #13 P1-01 library book authors being redacted."""

from __future__ import annotations

from cityu_tronclass_mcp import privacy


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
