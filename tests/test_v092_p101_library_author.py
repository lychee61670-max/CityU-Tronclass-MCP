"""Regression tests for v0.9.2 P1-01: library book authors must not be redacted."""

from __future__ import annotations

import json

from cityu_tronclass_mcp import privacy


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
