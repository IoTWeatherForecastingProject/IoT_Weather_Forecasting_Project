from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

from PIL import Image
from pydantic import SecretStr

from app.config import settings
from app.services import notification_channels as channels
from app.services.notifications import forecast_notification


def test_gmail_sends_to_one_recipient_over_starttls(monkeypatch):
    smtp = Mock()
    connector = Mock(return_value=smtp)
    monkeypatch.setattr(channels.smtplib, "SMTP", connector)
    monkeypatch.setattr(settings, "GMAIL_APP_PASSWORD", SecretStr("example app password"))
    assert channels.send_email(channels.DEFAULT_EMAIL, "Đã phát hiện mưa", "Trạm ghi nhận mưa.").status == "accepted"
    connector.assert_called_once_with("smtp.gmail.com", 587, timeout=12)
    assert smtp.method_calls[0][0] == "starttls"
    smtp.login.assert_called_once_with(channels.GMAIL_SENDER, "exampleapppassword")
    message = smtp.send_message.call_args.args[0]
    assert message["To"] == channels.DEFAULT_EMAIL
    assert message["From"].addresses[0].addr_spec == channels.GMAIL_SENDER
    assert message["From"].addresses[0].display_name == "LocalWeather"

    smtp.send_message.side_effect = TimeoutError()
    assert channels.send_email(channels.DEFAULT_EMAIL, "Thử", "Thử").status == "unconfirmed"


def test_telegram_requires_api_acceptance_and_honors_retry_after(monkeypatch, caplog):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "secret-test-token")
    request = Mock(return_value={"ok": True})
    monkeypatch.setattr(channels, "telegram_request", request)
    assert channels.send_telegram("12345", "Dự báo mưa", "Xác suất 80%.").status == "accepted"
    request.assert_called_once_with("secret-test-token", "sendMessage", {
        "chat_id": "12345", "text": "<b>LocalWeather</b>\n<b>Dự báo mưa</b>\n\nXác suất 80%.", "parse_mode": "HTML",
    })
    request.return_value = {"ok": False}
    assert channels.send_telegram("12345", "Thử", "Thử").status == "failed"
    request.side_effect = HTTPError("https://example.com/secret-test-token", 429, "Rate limit", {},
                                    BytesIO(b'{"parameters":{"retry_after":90}}'))
    assert channels.send_telegram("12345", "Thử", "Thử") == channels.DeliveryResult("retry", "telegram_429", 90)
    request.side_effect = URLError("https://example.com/secret-test-token")
    assert channels.send_telegram("12345", "Thử", "Thử").status == "retry"
    assert "secret-test-token" not in caplog.text


def test_branded_forecast_email_keeps_plain_text_and_embeds_logo():
    subject, body, card = forecast_notification("station<01>", 0.85, 0.75, 30, datetime.now(timezone.utc))
    message = channels.build_email(channels.DEFAULT_EMAIL, subject, body, card)
    plain = message.get_body(preferencelist=("plain",)).get_content()
    html = message.get_body(preferencelist=("html",)).get_content()
    logo = next(part for part in message.walk() if part.get_content_type() == "image/png")
    assert plain.strip() == body
    assert logo.get_content_disposition() == "inline"
    assert "cid:" + logo["Content-ID"][1:-1] in html
    assert logo.get_payload(decode=True).startswith(b"\x89PNG")
    assert all(text in html for text in ("85.0%", "+30 phút", "75.0%", "station&lt;01&gt;"))


def test_styled_telegram_uploads_one_photo_and_formatted_caption(monkeypatch):
    request = Mock(return_value={"ok": True})
    monkeypatch.setattr(channels, "telegram_request", request)
    subject, body, card = forecast_notification("station<01>", 0.85, 0.75, 30, datetime.now(timezone.utc))
    assert channels.send_telegram("12345", subject, body, card).status == "accepted"
    _, method, payload = request.call_args.args
    assert method == "sendPhoto"
    assert payload["chat_id"] == "12345" and payload["parse_mode"] == "HTML"
    assert "<b>85.0%</b>" in payload["caption"] and "station&lt;01&gt;" in payload["caption"]
    with Image.open(BytesIO(request.call_args.kwargs["photo"])) as photo:
        assert photo.format == "PNG" and photo.size == (900, 520)
    request.assert_called_once()


def test_telegram_falls_back_to_styled_text_when_photo_cannot_render(monkeypatch):
    request = Mock(return_value={"ok": True})
    monkeypatch.setattr(channels, "telegram_request", request)
    monkeypatch.setattr(channels, "render_telegram_photo", Mock(side_effect=OSError))
    subject, body, card = forecast_notification("station01", 0.85, 0.75, 30, datetime.now(timezone.utc))
    assert channels.send_telegram("12345", subject, body, card).status == "accepted"
    assert request.call_args.args[1] == "sendMessage"
    assert "<b>85.0%</b>" in request.call_args.args[2]["text"]


def test_telegram_photo_request_encodes_upload_and_caption(monkeypatch):
    sender = Mock(return_value=BytesIO(b'{"ok":true}'))
    monkeypatch.setattr(channels, "urlopen", sender)
    result = channels.telegram_request("fake-test-token", "sendPhoto", {"chat_id": "12345", "caption": "Dự báo"},
                                       photo=b"sample-png")
    assert result["ok"] is True
    request = sender.call_args.args[0]
    assert "multipart/form-data; boundary=" in request.get_header("Content-type")
    assert b'name="photo"; filename="localweather.png"' in request.data
    assert b"sample-png" in request.data and "Dự báo".encode() in request.data
