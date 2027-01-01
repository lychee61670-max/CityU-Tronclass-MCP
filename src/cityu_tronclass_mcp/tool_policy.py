"""Names reserved by the release, excluded from MCP and all indirect readers."""

from __future__ import annotations

WITHHELD_TOOLS = frozenset(
    {
        "get_discussion_topic",
        "get_graduation_document_download_link",
        "book_seminar_room",
        "get_teaching_evaluations",
        "search_thesis_base",
    }
)
