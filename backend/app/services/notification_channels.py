import json
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import httpx

from app.config import settings
from app.services.notification_presentation import logo_bytes, render_email, render_telegram_photo, telegram_text

GMAIL_SENDER = "lequocban2005@gmail.com"
DEFAULT_EMAIL = "n23dccn140@student.ptithcm.edu.vn"


def enabled_channels():
    return {
        "email": bool(settings.ENABLE_EMAIL_NOTIFICATIONS and settings.GMAIL_APP_PASSWORD.get_secret_value()),
        "telegram": bool(settings.ENABLE_TELEGRAM_NOTIFICATIONS and settings.TELEGRAM_BOT_TOKEN
                         and settings.TELEGRAM_CHAT_ID.strip().isdigit()),
    }


@dataclass(frozen=True)
class DeliveryResult:
    status: str
    code: str
    retry_after: int = 0


def build_email(destination, subject, body, card=None):
    message = EmailMessage()
    message["From"] = formataddr(("LocalWeather", GMAIL_SENDER))
    message["To"] = destination
    message["Subject"] = subject
    message.set_content(body)
    logo_id = make_msgid(domain="localweather.invalid")
    message.add_alternative(render_email(subject, body, card, logo_id[1:-1]), subtype="html")
    message.get_payload()[-1].add_related(logo_bytes(), maintype="image", subtype="png", cid=logo_id,
                                          disposition="inline")
    return message


def send_email(destination, subject, body, card=None):
    message = build_email(destination, subject, body, card)

    connection = None
    submitting = False
    try:
        connection = smtplib.SMTP("smtp.gmail.com", 587, timeout=12)
        connection.starttls(context=ssl.create_default_context())
        connection.login(GMAIL_SENDER, "".join(settings.GMAIL_APP_PASSWORD.get_secret_value().split()))
        submitting = True
        connection.send_message(message)
        return DeliveryResult("accepted", "smtp_accepted")
    except smtplib.SMTPRecipientsRefused as exc:
        code = exc.recipients[destination][0]
        return DeliveryResult("retry" if 400 <= code < 500 else "failed", f"smtp_{code}")
    except smtplib.SMTPResponseException as exc:
        code = exc.smtp_code
        return DeliveryResult("retry" if 400 <= code < 500 else "failed", f"smtp_{code}")
    except (smtplib.SMTPException, OSError):
        return DeliveryResult("unconfirmed" if submitting else "retry", "smtp_connection")
    finally:
        if connection is not None:
            connection.close()


def telegram_request(token, method, payload, *, timeout=5, photo=None):
    # The token is part of Telegram's URL. Callers must never log raw exceptions or the URL.
    url = f"https://api.telegram.org/bot{token}/{method}"
    if photo is None:
        data, content_type = json.dumps(payload).encode(), "application/json"
    else:
        # Use HTTPX's multipart encoder. urllib handles the request without logging the URL.
        multipart = httpx.Request("POST", url, data=payload, files={"photo": ("localweather.png", photo, "image/png")})
        data, content_type = multipart.read(), multipart.headers["Content-Type"]
    request = Request(url, data=data, headers={"Content-Type": content_type})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def send_telegram(destination, subject, body, card=None):
    caption = telegram_text(subject, body, card)
    photo = None
    if card is not None:
        try:
            photo = render_telegram_photo(subject, card)
        except OSError:
            # A missing font or local asset still allows the same alert as formatted text.
            pass
    try:
        if photo is not None:
            response = telegram_request(settings.TELEGRAM_BOT_TOKEN, "sendPhoto", {
                "chat_id": destination, "caption": caption, "parse_mode": "HTML",
            }, timeout=15, photo=photo)
        else:
            response = telegram_request(settings.TELEGRAM_BOT_TOKEN, "sendMessage", {
                "chat_id": destination, "text": caption, "parse_mode": "HTML",
            })
        if response.get("ok") is True:
            return DeliveryResult("accepted", "telegram_accepted")
        return DeliveryResult("failed", "telegram_rejected")
    except HTTPError as exc:
        code = exc.code
        with exc:
            if code == 429:
                try:
                    delay = int(json.load(exc).get("parameters", {}).get("retry_after", 0))
                except (ValueError, TypeError, AttributeError, OSError):
                    delay = 0
                return DeliveryResult("retry", "telegram_429", max(0, min(delay, 901)))
        return DeliveryResult("retry" if 500 <= code < 600 else "failed", f"telegram_{code}")
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return DeliveryResult("unconfirmed", "telegram_timeout")
        return DeliveryResult("retry", "telegram_connection")
    except (OSError, ValueError, AttributeError):
        return DeliveryResult("unconfirmed", "telegram_response")
