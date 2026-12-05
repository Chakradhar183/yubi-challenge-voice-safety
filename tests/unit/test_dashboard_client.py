"""The dashboard's HTTP client: error mapping without a running server."""

from __future__ import annotations

import httpx
import pytest

from src.dashboard.api_client import ApiClient, ApiError


def client_with(handler) -> ApiClient:
    c = ApiClient(base_url="http://test")
    c._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler))
    return c


def test_get_drops_empty_and_all_filters():
    seen = {}

    def handler(req):
        seen["params"] = dict(req.url.params)
        return httpx.Response(200, json={"total": 0, "items": []})

    client_with(handler).get("/findings", severity="All", category="", status=None, limit=5)
    assert seen["params"] == {"limit": "5"}


def test_api_error_detail_and_errors_are_surfaced():
    def handler(req):
        return httpx.Response(409, json={"detail": "already stored", "errors": ["already stored", "x"]})

    with pytest.raises(ApiError) as exc:
        client_with(handler).post_json("/audit", {"events": []})
    assert exc.value.status == 409 and str(exc.value) == "already stored" and exc.value.errors[-1] == "x"


def test_non_json_error_body():
    with pytest.raises(ApiError) as exc:
        client_with(lambda req: httpx.Response(502, text="Bad Gateway")).get("/stats/overview")
    assert exc.value.status == 502 and "Bad Gateway" in str(exc.value)


def test_unreachable_api_gives_friendly_message():
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(ApiError, match="API not reachable at http://test"):
        client_with(handler).health()


def test_file_upload_and_bytes():
    def handler(req):
        if req.method == "POST":
            assert b'filename="c.csv"' in req.content
            return httpx.Response(200, json={"total": 1})
        return httpx.Response(200, content=b"a,b\n")

    c = client_with(handler)
    assert c.post_file("/audit/upload/csv", "c.csv", b"x", "text/csv") == {"total": 1}
    assert c.get_bytes("/export/audits", format="csv") == b"a,b\n"


def test_base_url_from_environment(monkeypatch):
    monkeypatch.setenv("API_BASE_URL", "http://api:8000/")
    assert ApiClient().base_url == "http://api:8000"
