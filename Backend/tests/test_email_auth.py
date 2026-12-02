"""
Backend/tests/test_email_auth.py

Tests for Brevo email delivery service and auth email endpoints
(forgot-password OTP & email verification).
"""

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from Backend.db.session import get_db
from Backend.routers.auth import router as auth_router
from Backend.services import email_service


class TestBrevoEmailService(unittest.TestCase):
    def setUp(self):
        email_service._sender_cache.update(
            {"expires_at": 0.0, "api_key": "", "senders": [], "domains": set()}
        )

    def test_missing_api_key_returns_false_in_production(self):
        with patch.dict("os.environ", {"BREVO_API_KEY": "", "RENDER": "1"}, clear=False):
            ok_otp = asyncio.run(email_service.send_otp_email("u@example.com", "123456"))
            ok_ver = asyncio.run(email_service.send_verification_email("u@example.com", "tok"))
        self.assertFalse(ok_otp)
        self.assertFalse(ok_ver)

    def test_brevo_http_error_returns_false(self):
        mock_resp = MagicMock(status_code=400, text='{"message":"invalid sender"}')
        mock_senders = MagicMock(status_code=200, json=lambda: {"senders": []})
        mock_domains = MagicMock(status_code=200, json=lambda: {"domains": []})

        mock_client = AsyncMock()
        mock_client.get.side_effect = [mock_senders, mock_domains]
        mock_client.post.return_value = mock_resp
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = None

        with patch.dict("os.environ", {"BREVO_API_KEY": "fake-key"}, clear=False):
            with patch("Backend.services.email_service.httpx.AsyncClient", return_value=mock_client):
                ok_otp = asyncio.run(email_service.send_otp_email("u@example.com", "123456"))
        self.assertFalse(ok_otp)

    def test_unverified_sender_falls_back_to_active_verified_sender(self):
        mock_senders = MagicMock(
            status_code=200,
            json=lambda: {
                "senders": [{"email": "surinderkumar3182@gmail.com", "active": True}]
            },
        )
        mock_domains = MagicMock(status_code=200, json=lambda: {"domains": []})

        mock_client = AsyncMock()
        mock_client.get.side_effect = [mock_senders, mock_domains]
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = None

        with patch("Backend.services.email_service.httpx.AsyncClient", return_value=mock_client):
            resolved = asyncio.run(
                email_service._resolve_verified_sender("key-1", "noreply@growthosai.tech")
            )
        self.assertEqual(resolved, "surinderkumar3182@gmail.com")

    def test_verification_email_uses_explicit_frontend_url(self):
        captured = {}

        async def fake_post(url, json=None, headers=None):
            captured["payload"] = json
            return MagicMock(status_code=201, text='{"messageId":"m1"}', json=lambda: {"messageId": "m1"})

        mock_senders = MagicMock(
            status_code=200,
            json=lambda: {"senders": [{"email": "surinderkumar3182@gmail.com", "active": True}]},
        )
        mock_domains = MagicMock(status_code=200, json=lambda: {"domains": []})

        mock_client = AsyncMock()
        mock_client.get.side_effect = [mock_senders, mock_domains]
        mock_client.post.side_effect = fake_post
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = None

        with patch.dict(
            "os.environ",
            {"BREVO_API_KEY": "key-1", "BREVO_SENDER_EMAIL": "surinderkumar3182@gmail.com"},
            clear=False,
        ):
            with patch("Backend.services.email_service.httpx.AsyncClient", return_value=mock_client):
                ok = asyncio.run(
                    email_service.send_verification_email(
                        "u@example.com",
                        "tok123",
                        "Alice",
                        frontend_url="https://growthosai.tech",
                    )
                )
        self.assertTrue(ok)
        self.assertIn("https://growthosai.tech/verify-email?token=tok123", captured["payload"]["htmlContent"])
        self.assertEqual(captured["payload"]["sender"]["email"], "surinderkumar3182@gmail.com")


class TestAuthEmailEndpoints(unittest.TestCase):
    def _make_client(self, user_obj):
        app = FastAPI()
        app.include_router(auth_router)

        mock_db = MagicMock()
        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.first.return_value = user_obj
        mock_query.update.return_value = 0
        mock_db.query.return_value = mock_query

        def override_get_db():
            yield mock_db

        app.dependency_overrides[get_db] = override_get_db
        return TestClient(app), mock_db

    def test_forgot_password_rolls_back_and_returns_500_when_send_fails(self):
        fake_user = MagicMock(id=uuid4(), email="u@example.com")
        client, mock_db = self._make_client(fake_user)

        with patch("Backend.routers.auth.send_otp_email", new=AsyncMock(return_value=False)):
            resp = client.post(
                "/auth/forgot-password/request-otp",
                json={"email": "u@example.com", "purpose": "password_reset"},
            )
        self.assertEqual(resp.status_code, 500)
        self.assertTrue(mock_db.delete.called)

    def test_resend_verification_rolls_back_and_returns_500_when_send_fails(self):
        fake_user = MagicMock(id=uuid4(), email="u@example.com", name="Alice", email_verified=False)
        client, mock_db = self._make_client(fake_user)

        with patch("Backend.routers.auth.rate_limiter.check_rate_limit"):
            with patch("Backend.routers.auth.send_verification_email", new=AsyncMock(return_value=False)):
                resp = client.post(
                    "/auth/resend-verification",
                    json={"email": "u@example.com"},
                )
        self.assertEqual(resp.status_code, 500)
        self.assertTrue(mock_db.delete.called)

    def test_resend_verification_succeeds_when_send_succeeds(self):
        fake_user = MagicMock(id=uuid4(), email="u@example.com", name="Alice", email_verified=False)
        client, _ = self._make_client(fake_user)

        with patch("Backend.routers.auth.rate_limiter.check_rate_limit"):
            with patch("Backend.routers.auth.send_verification_email", new=AsyncMock(return_value=True)) as mock_send:
                resp = client.post(
                    "/auth/resend-verification",
                    json={"email": "u@example.com"},
                )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["success"])
        mock_send.assert_awaited_once()
