"""
Email (services/email_service.py + email_templates.py): the Resend API call
shape, graceful failure modes, and the customer-facing links in each email.
No real HTTP is made — httpx.AsyncClient is replaced with a recorder.
"""

import base64

import pytest

from services import email_service
from services.email_service import send_email
from services.email_templates import build_estimate_email, build_invoice_email


class FakeResponse:
    def __init__(self, status_code, text=""):
        self.status_code = status_code
        self.text = text


def install_fake_httpx(monkeypatch, status_code=200, text="", raise_exc=None):
    calls = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            calls.append({"init": kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None, headers=None):
            if raise_exc:
                raise raise_exc
            calls.append({"url": url, "json": json, "headers": headers})
            return FakeResponse(status_code, text)

    monkeypatch.setattr(email_service.httpx, "AsyncClient", FakeClient)
    return calls


@pytest.fixture
def email_on(monkeypatch):
    monkeypatch.setattr(email_service, "EMAIL_ENABLED", True)
    monkeypatch.setattr(email_service, "RESEND_API_KEY", "re_test_key")


async def test_send_email_when_not_configured(monkeypatch):
    calls = install_fake_httpx(monkeypatch)
    result = await send_email("a@b.com", "Hi", "<p>x</p>")
    assert result.success is False
    assert "not configured" in result.error
    assert calls == []                       # never even tries


async def test_send_email_builds_resend_request(monkeypatch, email_on):
    calls = install_fake_httpx(monkeypatch)
    result = await send_email("jane@x.com", "Your estimate", "<p>hello</p>")
    assert result.success is True
    post = calls[-1]
    assert post["url"] == "https://api.resend.com/emails"
    assert post["json"] == {
        "from": "Rad Power Washing <actionrequired@radpw.com>",
        "to": ["jane@x.com"],
        "reply_to": "zachr@radpw.com",
        "subject": "Your estimate",
        "html": "<p>hello</p>",
    }
    assert post["headers"]["Authorization"] == "Bearer re_test_key"
    assert calls[0]["init"].get("timeout") == 10.0


async def test_send_email_with_attachment(monkeypatch, email_on):
    calls = install_fake_httpx(monkeypatch)
    await send_email("jane@x.com", "Invoice", "<p/>", attachment_bytes=b"%PDF-1.7 data",
                     attachment_filename="jane_2026001.pdf")
    att = calls[-1]["json"]["attachments"]
    assert att == [{"filename": "jane_2026001.pdf",
                    "content": base64.b64encode(b"%PDF-1.7 data").decode()}]


async def test_attachment_needs_both_bytes_and_name(monkeypatch, email_on):
    calls = install_fake_httpx(monkeypatch)
    await send_email("jane@x.com", "Invoice", "<p/>", attachment_bytes=b"x")
    assert "attachments" not in calls[-1]["json"]


@pytest.mark.parametrize("status", [400, 401, 422, 500])
async def test_send_email_reports_resend_errors(monkeypatch, email_on, status):
    install_fake_httpx(monkeypatch, status_code=status, text="nope")
    result = await send_email("jane@x.com", "s", "h")
    assert result.success is False
    assert f"Resend returned {status}" in result.error


async def test_send_email_survives_network_errors(monkeypatch, email_on):
    install_fake_httpx(monkeypatch, raise_exc=ConnectionError("down"))
    result = await send_email("jane@x.com", "s", "h")
    assert result.success is False
    assert result.error.startswith("Email send failed")


def test_estimate_email_contents():
    html = build_estimate_email("Jane Doe", "Rad Power Washing", "2026007", "tok123")
    assert "Jane Doe" in html
    assert "Rad Power Washing" in html
    assert "Estimate #007" in html
    # The button itself (the link also appears as plain text under it).
    assert 'href="http://frontend.test/estimate/tok123"' in html


def test_estimate_email_without_number():
    html = build_estimate_email("Jane", "Rad Renovations", None, "tok")
    assert "your estimate" in html
    assert "#None" not in html


def test_invoice_email_contents():
    html = build_invoice_email("Jane Doe", "2026007", "Rad Renovations", "tok456")
    assert "Jane Doe" in html
    assert "Rad Renovations" in html
    assert "Invoice #2026007" in html
    assert 'href="http://frontend.test/api/public/invoices/tok456/pay"' in html


def test_invoice_email_without_number():
    html = build_invoice_email("Jane", None, "Rad Power Washing", "tok")
    assert "your invoice" in html
    assert "#None" not in html
