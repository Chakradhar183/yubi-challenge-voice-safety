"""Small HTTP client the dashboard uses to talk to the FastAPI backend.

The dashboard never touches the database directly: every number it shows
comes from the same API (and therefore the same PostgreSQL records and
evaluation reports) that any other client would see.
"""

from __future__ import annotations

import os
from typing import Any

import httpx


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None, errors: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.errors = errors or []


class ApiClient:
    def __init__(self, base_url: str | None = None, timeout: float = 180.0) -> None:
        self.base_url = (base_url or os.environ.get("API_BASE_URL") or "http://localhost:8000").rstrip("/")
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout)

    def _call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            resp = self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ApiError(f"API not reachable at {self.base_url} ({type(exc).__name__})") from exc
        if resp.status_code >= 400:
            try:
                body = resp.json()
                raise ApiError(str(body.get("detail")), resp.status_code, body.get("errors"))
            except ValueError:
                raise ApiError(resp.text[:300], resp.status_code) from None
        return resp

    def get(self, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v not in (None, "", "All")}
        return self._call("GET", f"/api/v1{path}", params=clean).json()

    def get_bytes(self, path: str, **params: Any) -> bytes:
        return self._call("GET", f"/api/v1{path}", params=params).content

    def post_json(self, path: str, body: Any, **params: Any) -> Any:
        return self._call("POST", f"/api/v1{path}", json=body, params=params).json()

    def post_file(self, path: str, filename: str, data: bytes, content_type: str, **params: Any) -> Any:
        return self._call("POST", f"/api/v1{path}", files={"file": (filename, data, content_type)},
                          params=params).json()

    def health(self) -> dict:
        return self._call("GET", "/health").json()
