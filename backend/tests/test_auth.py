import pytest

from prism.auth import SESSION_COOKIE_NAME, create_session_token, verify_session_token
from prism.config import get_settings


def test_signed_session_round_trips_and_rejects_tampering():
    secret = "test-session-secret-with-more-than-thirty-two-characters"
    token = create_session_token("Rohit Sharma", secret, now=1000)

    assert verify_session_token(token, secret, now=1001) == "Rohit Sharma"
    assert verify_session_token(token + "x", secret, now=1001) is None
    assert verify_session_token(token, secret, now=1000 + 8 * 60 * 60) is None


@pytest.mark.asyncio
async def test_api_requires_a_valid_session(client):
    client.cookies.clear()

    response = await client.get("/api/repositories")
    health = await client.get("/health")

    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required."
    assert health.status_code == 200


@pytest.mark.asyncio
async def test_test_client_uses_the_configured_session_cookie(client):
    assert client.cookies.get(SESSION_COOKIE_NAME)
    assert len(get_settings().auth_session_secret) >= 32
