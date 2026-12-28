"""Issue #26 — distinguish aggregate fines and individual block messages."""

import pytest

from cityu_tronclass_mcp.library_account import LibraryAccountClient


def _client(monkeypatch, data):
    client = LibraryAccountClient()
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: ({"data": data}, "/demo"))
    return client


@pytest.mark.parametrize(("amount", "total"), [("50.00", 50), ("0.00", 0), ("N/A", None), (None, None)])
def test_summary_only_balance_does_not_invent_fine_details(monkeypatch, amount, total):
    summary = {"currency": "MOP"}
    if amount is not None:
        summary["fineSum"] = amount
    result = _client(monkeypatch, {"fines": summary}).get_fines()
    assert result["items"] == [] and result["count"] == 0
    assert result["total_fines"] == total
    assert result["currency"] == "MOP"


def test_summary_and_details_are_not_added_together(monkeypatch):
    data = {"fines": {"fineSum": "25", "currency": "MOP", "fine": [{"fineId": "1", "fineSum": 25}]}}
    result = _client(monkeypatch, data).get_fines()
    assert result["count"] == 1 and result["items"][0]["amount"] == 25
    assert result["total_fines"] == 25 and result["currency"] == "MOP"


@pytest.mark.parametrize("as_list", [True, False])
def test_scalar_block_message_survives_single_record_and_list(monkeypatch, as_list):
    item = {"blockMessage": "Blocked"}
    result = _client(monkeypatch, {"blocks": [item] if as_list else item}).get_blocks()
    assert result["count"] == 1 and result["items"] == [item]


@pytest.mark.parametrize(
    "blocks",
    [[], {}, {"blockMessage": []}, {"blockMessage": {}}, {"blockMessage": None}, {"blockMessage": " "}],
)
def test_empty_blocks_do_not_generate_records(monkeypatch, blocks):
    result = _client(monkeypatch, {"blocks": blocks}).get_blocks()
    assert result["count"] == 0 and result["items"] == []
