"""Tests for ALLOWED_HOST (CORS) with its default "*".

Only the CORS middleware answers these requests, so no Qdrant, Postgres or Redis is needed.
"""
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app

FRONTEND_ORIGIN = "https://app.example.org"

pytestmark = pytest.mark.skipif(settings.ALLOWED_HOST != "*", reason="tests the default ALLOWED_HOST=*")


def test_preflight_allows_any_origin_with_token_header():
    client = TestClient(app)
    response = client.options(
        "/api/documents/search",
        headers={
            "Origin": FRONTEND_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "internal_access_token,content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "internal_access_token" in response.headers["access-control-allow-headers"]


def test_normal_response_has_allow_origin_header():
    client = TestClient(app)
    response = client.get("/api/no-such-route", headers={"Origin": FRONTEND_ORIGIN})

    assert response.status_code == 404
    assert response.headers["access-control-allow-origin"] == "*"
