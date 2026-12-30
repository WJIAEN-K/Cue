"""GuangYaPan adapter tests: device-code QR login, token refresh, offline tasks."""

from __future__ import annotations

import json

import httpx
import pytest

from cinebridge.guangya import GuangyaAuthError, GuangyaDirect, qr_poll, qr_start

MAGNET = "magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=Film.2024.2160p"


def test_qr_start_and_poll_states():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        body = json.loads(req.content or b"{}")
        if req.url.path == "/v1/auth/device/code":
            assert body["scope"] == "user"
            return httpx.Response(200, json={
                "device_code": "dev1", "user_code": "ABCD",
                "verification_uri_complete": "https://www.guangyapan.com/device?user_code=ABCD",
                "expires_in": 300, "interval": 2})
        if req.url.path == "/v1/auth/token":
            assert body["grant_type"].endswith("device_code")
            return httpx.Response(400, json={"error": "authorization_pending"})
        raise AssertionError(str(req.url))

    http = httpx.Client(transport=httpx.MockTransport(handler))
    tok = qr_start(http=http)
    assert tok["verification_uri"].endswith("user_code=ABCD")
    assert qr_poll(tok["device_code"], tok["client_id"], tok["device_id"], http=http)["state"] == "waiting"


def test_qr_poll_confirmed_fetches_account():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/auth/token":
            return httpx.Response(200, json={
                "access_token": "acc", "refresh_token": "ref", "expires_in": 3600})
        if req.url.path == "/v1/user/me":
            assert req.headers["authorization"] == "Bearer acc"
            return httpx.Response(200, json={"sub": "42", "nickname": "影迷"})
        raise AssertionError(str(req.url))

    http = httpx.Client(transport=httpx.MockTransport(handler))
    res = qr_poll("dev1", http=http)
    assert res["state"] == "confirmed"
    assert res["account"] == "影迷"
    assert res["uid"] == "42"


def test_token_refresh_persists_rotated_tokens():
    updates = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/auth/token":
            body = json.loads(req.content or b"{}")
            assert body["grant_type"] == "refresh_token"
            assert body["refresh_token"] == "old-refresh"
            return httpx.Response(200, json={
                "access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600})
        if "get_file_list" in str(req.url):
            assert req.headers["authorization"] == "Bearer new-access"
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"total": 0, "list": []}})
        raise AssertionError(str(req.url))

    http = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GuangyaDirect(
        {"access_token": "stale", "refresh_token": "old-refresh", "token_expires_at": "1"},
        http=http,
        on_config_update=updates.append,
    )
    assert adapter.ls("/") == []
    merged = {}
    for u in updates:
        merged.update(u)
    assert merged["access_token"] == "new-access"
    assert merged["refresh_token"] == "new-refresh"
    assert int(merged["token_expires_at"]) > 1


def test_refresh_failure_is_auth_error():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GuangyaDirect(
        {"access_token": "", "refresh_token": "dead"}, http=http)
    with pytest.raises(GuangyaAuthError):
        adapter.ls("/")


def test_submit_quota_error_surfaces_and_status_mapping():
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        body = json.loads(req.content or b"{}")
        if "get_file_list" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"total": 1, "list": [
                    {"fileName": "Cue影音", "fileId": "9", "fileSize": 0, "resType": 2}]}})
        if "resolve_res" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {
                "url": body["url"], "btResInfo": {"fileName": "Film", "subfiles": []}}})
        if "create_task" in url:
            return httpx.Response(200, json={"code": 1, "msg": "今日云添加次数已达上限", "data": {}})
        if "list_task" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {
                "total": 1, "cursor": "", "list": [{
                    "taskId": "t", "status": 1, "progress": 37, "res": MAGNET}]}})
        raise AssertionError(url)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GuangyaDirect({"access_token": "tok"}, http=http)
    with pytest.raises(ValueError, match="云添加次数"):
        adapter.submit(MAGNET, "/Cue影音")
    st = adapter.status("ab" * 20, "/Cue影音")
    assert st == {"status": "downloading", "progress": 37.0}
