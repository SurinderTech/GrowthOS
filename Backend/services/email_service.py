# Backend/services/email_service.py
#
# Brevo (Sendinblue) REST API service for sending transactional emails
# (OTP, Password Reset, 2FA, Email Verification)

import logging
import os
import time
from typing import Optional

import httpx

logger = logging.getLogger(__name__)

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"
BREVO_SENDERS_URL = "https://api.brevo.com/v3/senders"
BREVO_DOMAINS_URL = "https://api.brevo.com/v3/senders/domains"

DEFAULT_VERIFIED_SENDER = "hello@growthosai.tech"
_SENDER_CACHE_TTL_S = 300.0
_sender_cache: dict = {"expires_at": 0.0, "api_key": "", "senders": [], "domains": set()}


def _is_production_env() -> bool:
    return (
        os.getenv("RENDER") is not None
        or os.getenv("RENDER_SERVICE_ID") is not None
        or os.getenv("ENVIRONMENT", "").strip().lower() in ("production", "prod")
    )


def get_brevo_api_key() -> str:
    return os.getenv("BREVO_API_KEY", "").strip()


def get_sender_email() -> str:
    email = os.getenv("BREVO_SENDER_EMAIL", "").strip()
    return email if email else DEFAULT_VERIFIED_SENDER


def get_sender_name() -> str:
    return os.getenv("BREVO_SENDER_NAME", "GrowthOS").strip() or "GrowthOS"


async def _resolve_verified_sender(api_key: str, configured_sender: str) -> str:
    """
    Validates configured_sender against Brevo's active verified senders/domains.
    If the configured sender is unverified (which Brevo SMTP relay rejects),
    automatically falls back to the first active verified sender on the account.
    """
    now = time.time()
    if (
        _sender_cache["api_key"] != api_key
        or now >= _sender_cache["expires_at"]
    ):
        try:
            headers = {"accept": "application/json", "api-key": api_key}
            async with httpx.AsyncClient(timeout=6.0) as client:
                senders_res = await client.get(BREVO_SENDERS_URL, headers=headers)
                domains_res = await client.get(BREVO_DOMAINS_URL, headers=headers)

            active_senders: list[str] = []
            if senders_res.status_code == 200:
                for s in senders_res.json().get("senders", []):
                    if s.get("active") and s.get("email"):
                        active_senders.append(s["email"].strip())

            verified_domains: set[str] = set()
            if domains_res.status_code == 200:
                for d in domains_res.json().get("domains", []):
                    if d.get("authenticated") and d.get("domain_name"):
                        verified_domains.add(d["domain_name"].strip().lower())

            _sender_cache["api_key"] = api_key
            _sender_cache["senders"] = active_senders
            _sender_cache["domains"] = verified_domains
            _sender_cache["expires_at"] = now + _SENDER_CACHE_TTL_S
        except Exception as exc:
            logger.warning(f"Could not verify Brevo sender list: {exc}")
            return configured_sender

    active_senders = _sender_cache["senders"]
    verified_domains = _sender_cache["domains"]
    configured_lower = configured_sender.strip().lower()
    configured_domain = configured_lower.split("@")[-1] if "@" in configured_lower else ""

    if any(s.lower() == configured_lower for s in active_senders) or configured_domain in verified_domains:
        return configured_sender

    if active_senders:
        fallback = active_senders[0]
        logger.warning(
            f"Configured BREVO_SENDER_EMAIL '{configured_sender}' is not verified in Brevo; "
            f"falling back to active verified sender '{fallback}'."
        )
        print(
            f"[WARNING] Brevo sender '{configured_sender}' is unverified — "
            f"using verified sender '{fallback}' instead."
        )
        return fallback

    return configured_sender


async def _send_brevo_email(
    to_email: str,
    subject: str,
    html_content: str,
    dev_fallback_note: str,
) -> bool:
    """Posts a transactional email via Brevo REST API with honest error reporting."""
    api_key = get_brevo_api_key()
    if not api_key:
        logger.error("BREVO_API_KEY environment variable is not configured.")
        print("[ERROR] BREVO_API_KEY is not set.")
        if not _is_production_env():
            print(f"\n=======================================================")
            print(f"[DEV EMAIL FALLBACK] {dev_fallback_note}")
            print(f"=======================================================\n")
            return True
        return False

    sender_email = await _resolve_verified_sender(api_key, get_sender_email())
    sender_name = get_sender_name()

    payload = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [{"email": to_email}],
        "subject": subject,
        "htmlContent": html_content,
    }
    headers = {
        "accept": "application/json",
        "api-key": api_key,
        "content-type": "application/json",
    }

    async with httpx.AsyncClient(timeout=12.0) as client:
        try:
            response = await client.post(BREVO_API_URL, json=payload, headers=headers)
            if response.status_code in (200, 201, 202):
                res_data = response.json() if response.text else {}
                msg_id = res_data.get("messageId", "")
                logger.info(
                    f"Email sent to {to_email} via Brevo (sender={sender_email}, messageId={msg_id})"
                )
                print(
                    f"[SUCCESS] Email sent to {to_email} via Brevo! "
                    f"(Sender: {sender_email}, Message ID: {msg_id})"
                )
                return True

            logger.error(f"Brevo API error ({response.status_code}): {response.text}")
            print(f"[ERROR] Brevo API returned status {response.status_code}: {response.text}")
            return False
        except Exception as e:
            logger.error(f"Failed to send email via Brevo: {e}")
            print(f"[EXCEPTION] sending Brevo email: {e}")
            return False


async def send_otp_email(to_email: str, otp_code: str, purpose: str = "Password Reset") -> bool:
    """
    Sends a styled HTML email containing the 6-digit OTP code using the Brevo API.
    """
    subject = f"Your {purpose} Code: {otp_code} - GrowthOS"

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #080e20; color: #ffffff; margin: 0; padding: 0; }}
            .container {{ max-width: 520px; margin: 30px auto; background: #0f172a; border: 1px solid rgba(99, 102, 241, 0.3); border-radius: 16px; overflow: hidden; box-shadow: 0 20px 50px rgba(0,0,0,0.5); }}
            .header {{ background: linear-gradient(135deg, #4f46e5, #06b6d4); padding: 24px; text-align: center; }}
            .header h1 {{ margin: 0; font-size: 24px; font-weight: 800; letter-spacing: 1px; color: #ffffff; }}
            .content {{ padding: 32px 24px; text-align: center; }}
            .title {{ font-size: 20px; font-weight: 700; color: #e2e8f0; margin-bottom: 12px; }}
            .desc {{ font-size: 14px; color: #94a3b8; line-height: 1.6; margin-bottom: 24px; }}
            .otp-box {{ background: rgba(34, 211, 238, 0.1); border: 2px dashed #22d3ee; border-radius: 12px; padding: 18px 24px; display: inline-block; margin: 16px 0; }}
            .otp-code {{ font-size: 36px; font-weight: 900; letter-spacing: 10px; color: #22d3ee; font-family: monospace; }}
            .expiry {{ font-size: 12px; color: #f59e0b; margin-top: 12px; font-weight: 600; }}
            .footer {{ background: #0b1120; padding: 18px; text-align: center; font-size: 12px; color: #64748b; border-top: 1px solid rgba(255,255,255,0.05); }}
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header">
                <h1>GrowthOS</h1>
            </div>
            <div class="content">
                <div class="title">{purpose} Request</div>
                <div class="desc">You requested a verification code for your GrowthOS account. Use the 6-digit OTP below to proceed:</div>
                <div class="otp-box">
                    <div class="otp-code">{otp_code}</div>
                </div>
                <div class="expiry">This verification code is valid for 10 minutes.</div>
                <div style="margin-top: 24px; font-size: 12px; color: #64748b;">If you did not request this email, please ignore it or secure your account.</div>
            </div>
            <div class="footer">
                &copy; GrowthOS AI Career Acceleration Platform. All rights reserved.
            </div>
        </div>
    </body>
    </html>
    """

    return await _send_brevo_email(
        to_email=to_email,
        subject=subject,
        html_content=html_content,
        dev_fallback_note=f"OTP Code for {to_email}: {otp_code}",
    )


async def send_verification_email(
    to_email: str,
    token: str,
    user_name: str = "User",
    frontend_url: Optional[str] = None,
) -> bool:
    """
    Sends a styled HTML email containing the verification link using the Brevo API.
    """
    resolved_url = (frontend_url or "").strip().rstrip("/")
    if not resolved_url:
        env_url = os.getenv("FRONTEND_URL", "").strip().rstrip("/")
        if env_url and "localhost" not in env_url and "127.0.0.1" not in env_url:
            resolved_url = env_url
        elif _is_production_env():
            resolved_url = "https://growthosai.tech"
        else:
            resolved_url = env_url or "http://localhost:3000"

    verification_link = f"{resolved_url}/verify-email?token={token}"
    subject = "Verify Your GrowthOS Account"

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #080e20; color: #ffffff; margin: 0; padding: 0; }}
            .container {{ max-width: 540px; margin: 30px auto; background: #0f172a; border: 1px solid rgba(99, 102, 241, 0.3); border-radius: 16px; overflow: hidden; box-shadow: 0 20px 50px rgba(0,0,0,0.5); }}
            .header {{ background: linear-gradient(135deg, #4f46e5, #06b6d4); padding: 28px 24px; text-align: center; }}
            .header h1 {{ margin: 0; font-size: 26px; font-weight: 800; letter-spacing: 1px; color: #ffffff; }}
            .content {{ padding: 32px 24px; text-align: center; }}
            .title {{ font-size: 22px; font-weight: 700; color: #e2e8f0; margin-bottom: 12px; }}
            .desc {{ font-size: 14px; color: #94a3b8; line-height: 1.6; margin-bottom: 28px; }}
            .btn {{ display: inline-block; background: linear-gradient(135deg, #4f46e5 0%, #06b6d4 100%); color: #ffffff !important; font-weight: 700; font-size: 15px; text-decoration: none; padding: 14px 32px; border-radius: 12px; box-shadow: 0 4px 15px rgba(79, 70, 229, 0.4); margin: 10px 0 24px; }}
            .link-text {{ font-size: 12px; color: #64748b; word-break: break-all; margin-top: 16px; }}
            .expiry {{ font-size: 12px; color: #f59e0b; margin-top: 16px; font-weight: 600; }}
            .footer {{ background: #0b1120; padding: 18px; text-align: center; font-size: 12px; color: #64748b; border-top: 1px solid rgba(255,255,255,0.05); }}
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header">
                <h1>GrowthOS</h1>
            </div>
            <div class="content">
                <div class="title">Welcome, {user_name}!</div>
                <div class="desc">Please verify your email address to unlock full access to the GrowthOS AI Career Acceleration Platform.</div>
                <div>
                    <a href="{verification_link}" class="btn" target="_blank">Verify Email Address</a>
                </div>
                <div class="expiry">This verification link expires in 24 hours.</div>
                <div class="link-text">If the button doesn't work, copy and paste this link into your browser:<br/><a href="{verification_link}" style="color: #38bdf8;">{verification_link}</a></div>
            </div>
            <div class="footer">
                &copy; GrowthOS AI Career Acceleration Platform. All rights reserved.
            </div>
        </div>
    </body>
    </html>
    """

    return await _send_brevo_email(
        to_email=to_email,
        subject=subject,
        html_content=html_content,
        dev_fallback_note=f"Verification link for {to_email}: {verification_link}",
    )
