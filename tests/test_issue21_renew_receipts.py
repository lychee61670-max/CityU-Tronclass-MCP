"""Issue #21 — match batch receipts to the loan IDs in the consumed confirmation."""

import asyncio
import json

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient
from cityu_tronclass_mcp.server import build_server

_A = {"loanId": "A", "renewed": "Y"}
_B = {"loanId": "B", "renewed": "Y"}


@pytest.mark.parametrize("kwargs", [{}, {"expected_loan_ids": []}, {"expected_loan_ids": ["A", " "]}])
def test_unscoped_batch_is_rejected_before_sending(monkeypatch, kwargs):
    client = LibraryAccountClient()
    monkeypatch.setattr(client, "_request", lambda *a, **kw: pytest.fail("unexpected request"))
    with pytest.raises(AppError) as caught:
        client.renew_loans(renew_all=True, **kwargs)
    assert caught.value.code == "library_renew_preview_incomplete"


def _renew_batch(monkeypatch, receipt):
    client = LibraryAccountClient()
    calls = []

    def request(endpoint, **kwargs):
        calls.append(endpoint)
        if endpoint == "loans":
            items = [{"loanId": key, "canRenew": "Y"} for key in ("A", "B")]
        else:
            assert endpoint == "renew_all_loans"
            assert kwargs["method"] == "POST" and kwargs["retry"] is False
            assert kwargs["json_body"] == {"lang": "zh_TW"}
            items = receipt
        return {"data": {"loans": {"loan": items}}}, "/demo"

    monkeypatch.setattr(client, "_request", request)
    server = build_server(library_account=client, allow_local_download_server=False)

    def call(name, **kwargs):
        result = asyncio.run(server.call_tool(name, {"renew_all": True, **kwargs}))
        return json.loads(result.content[0].text)

    token = call("preview_library_renewal")["confirmation_token"]
    result = call("renew_library_loans", confirmation_token=token)
    replay = call("renew_library_loans", confirmation_token=token)
    assert replay["error"]["code"] == "confirmation_invalid"
    assert calls == ["loans", "loans", "renew_all_loans"]
    return result


@pytest.mark.parametrize(
    "items",
    [
        [_A],
        [{"loanId": "X", "renewed": "Y"}],
        [_A, _A],
        [_A, {**_B, "loan_id": "X"}],
        [_A, {"loanId": "B", "renewStatus": "Y", "renew_status": "FAILED"}],
        [_A, _B, _B],
        [_A, _B, {"loanId": "X", "renewed": "Y"}],
        [_A, _B, None],
        [_A, {"renewed": "Y"}],
        [_A, {"loanId": "B"}],
        [_A, {"loanId": "B", "renewed": "pending"}],
        [_A, {**_B, "renewStatus": "FAILED"}],
        [_A, _B, {**_B, "renewed": "N"}],
    ],
)
def test_unverifiable_batch_is_unknown_and_not_retried(monkeypatch, items):
    result = _renew_batch(monkeypatch, items)
    assert result["error"]["code"] == "library_renew_result_unknown"
    assert "借閱清單" in result["error"]["hint"]
    assert "勿立即重複續借" in result["error"]["hint"]


@pytest.mark.parametrize(("status", "count"), [("RENEWED", 2), ("N", 1), (False, 1)])
def test_complete_batch_counts_each_target_once_in_any_order(monkeypatch, status, count):
    result = _renew_batch(monkeypatch, [{"loan_id": " B ", "renewStatus": status}, _A])
    assert result["renewed_count"] == count
    assert result["not_renewed_count"] == 2 - count
    assert result["all_renewed"] is (count == 2)
    assert ("全部項目續借成功" in result["message"]) is (count == 2)


def test_batch_uses_the_validated_status_for_counts_and_details(monkeypatch):
    result = _renew_batch(monkeypatch, [_A, {"loanId": "B", "renewStatus": "", "renew_status": "Y"}])
    assert result["renewed_count"] == 2 and result["all_renewed"]
    assert result["loans"][1]["renewed"] == "Y"


@pytest.mark.parametrize("renew_all", [True, False])
@pytest.mark.parametrize("switch_at", ["preview", "consume"])
def test_change_of_account_stops_post(monkeypatch, renew_all, switch_at):
    import httpx

    from cityu_tronclass_mcp.config import PRIMO_HOST
    from cityu_tronclass_mcp.confirmation import ConfirmationStore
    from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

    vault = SessionVault()

    def login(lineage):
        vault.save(
            SessionRecord(
                auth_method="browser_sso",
                library_lineage_id=lineage,
                cookies=[StoredCookie(name="JSESSIONID", value=lineage, domain=PRIMO_HOST)],
            )
        )

    login("first")
    calls = []

    def respond(request):
        calls.append(request.method)
        if switch_at == "preview":
            login("second")
        return httpx.Response(200, json={"data": {"loans": {"loan": [{**_A, "canRenew": "Y"}]}}})

    consume = ConfirmationStore.consume

    def switch_after_check(*args, **kwargs):
        consume(*args, **kwargs)
        login("second")

    monkeypatch.setattr(ConfirmationStore, "consume", switch_after_check)
    client = LibraryAccountClient(vault, transport=httpx.MockTransport(respond))
    server = build_server(vault=vault, library_account=client, allow_local_download_server=False)
    args = {"renew_all": True} if renew_all else {"loan_id": "A"}
    preview = asyncio.run(server.call_tool("preview_library_renewal", args))
    if switch_at == "preview":
        assert calls == ["GET"]
        assert json.loads(preview.content[0].text)["error"]["code"] == "confirmation_mismatch"
        return
    token = json.loads(preview.content[0].text)["confirmation_token"]
    submitted = asyncio.run(server.call_tool("renew_library_loans", {**args, "confirmation_token": token}))
    assert calls == (["GET", "GET"] if renew_all else ["GET"])
    assert json.loads(submitted.content[0].text)["error"]["code"] == "confirmation_mismatch"
