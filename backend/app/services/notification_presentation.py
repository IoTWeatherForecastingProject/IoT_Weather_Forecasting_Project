from dataclasses import dataclass
from functools import lru_cache
from html import escape
from io import BytesIO
import os
from pathlib import Path
from string import Template
from typing import Literal

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field

ASSETS = Path(__file__).resolve().parents[1] / "assets"


class NotificationPresentation(BaseModel):
    kind: Literal["forecast", "rain_detected", "test"]
    station: str
    time_label: str
    time_value: str
    metric_label: str
    metric_value: str
    facts: list[tuple[str, str]] = Field(default_factory=list)


@dataclass(frozen=True)
class Theme:
    category: str
    accent: str
    tint: str
    ink: str


THEMES = {
    "forecast": Theme("DỰ BÁO MƯA", "#ffc277", "#fff0d9", "#85480e"),
    "rain_detected": Theme("CẢM BIẾN MƯA", "#89dfe5", "#e1f7f6", "#126268"),
    "test": Theme("THỬ THÔNG BÁO", "#bfcbff", "#edf0ff", "#394b8a"),
}


@lru_cache(maxsize=1)
def logo_bytes():
    return (ASSETS / "localweather-mark.png").read_bytes()


@lru_cache(maxsize=1)
def email_template():
    return Template((ASSETS / "notification_email.html").read_text(encoding="utf-8"))


def render_email(subject, body, card, logo_id):
    theme = THEMES[card.kind] if card else Theme("THÔNG BÁO", "#89dfe5", "#e1f7f6", "#126268")
    footer = ""
    if card:
        content = (
            '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
            f'style="background:{theme.tint};border-radius:14px"><tr><td style="padding:18px 20px">'
            f'<div style="color:{theme.ink};font-size:14px;font-weight:700">{escape(card.metric_label)}</div>'
            f'<div style="margin-top:4px;color:#10283b;font-size:47px;font-weight:700;line-height:1.12;'
            f'word-break:break-word">{escape(card.metric_value)}</div></td></tr></table>'
        )
        if card.facts:
            facts = "".join(
                f'<td valign="top" style="padding:16px 8px 6px 0"><div style="font-size:12px;'
                f'color:#486579;line-height:1.4">{escape(label)}</div><div style="margin-top:4px;'
                f'font-size:18px;font-weight:700;color:#10283b;line-height:1.3">{escape(value)}</div></td>'
                for label, value in card.facts
            )
            content += f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>{facts}</tr></table>'
        footer = (
            '<tr><td style="padding:16px 24px 19px;background:#f3f8fb;border-radius:0 0 19px 19px;'
            'border-top:1px solid #d5e4ec;font-size:13px;line-height:1.65;color:#476476;overflow-wrap:anywhere">'
            f'<b style="color:#10283b">Trạm {escape(card.station)}</b><br>'
            f'{escape(card.time_label)} · {escape(card.time_value)} (giờ Việt Nam)</td></tr>'
        )
    else:
        content = f'<div style="font-size:16px;line-height:1.55">{escape(body).replace(chr(10), "<br>")}</div>'
    return email_template().substitute(
        subject=escape(subject), category=theme.category, accent=theme.accent, tint=theme.tint,
        ink=theme.ink, logo_id=escape(logo_id, quote=True), content=content, footer=footer,
    )


def telegram_text(subject, body, card):
    if card is None:
        return f"<b>LocalWeather</b>\n<b>{escape(subject, quote=False)}</b>\n\n{escape(body, quote=False)}"
    icon = {"forecast": "☔", "rain_detected": "🌧", "test": "🔔"}[card.kind]
    title = f"{icon} <b>{escape(subject, quote=False)}</b>"
    facts = [(card.metric_label, card.metric_value), *card.facts]
    details = "\n".join(f"{escape(label, quote=False)} · <b>{escape(value, quote=False)}</b>" for label, value in facts)
    station = escape(card.station, quote=False)
    time = escape(card.time_value, quote=False)
    return f"{title}\n\n{details}\n\nTrạm <b>{station}</b> · <i>{time} (giờ Việt Nam)</i>"


@lru_cache(maxsize=12)
def card_font(size, bold=False):
    windows_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        windows_fonts / ("arialbd.ttf" if bold else "arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu") / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
    )
    font_path = next((path for path in candidates if path.is_file()), None)
    if font_path is None:
        raise OSError("Vietnamese notification font unavailable")
    return ImageFont.truetype(str(font_path), size)


def fit_text(draw, text, font, width):
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def render_telegram_photo(subject, card):
    theme = THEMES[card.kind]
    canvas = Image.new("RGB", (900, 520), "#081725")
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((22, 22, 878, 498), radius=34, fill="#10283b", outline="#294657", width=2)
    draw.rounded_rectangle((57, 53, 123, 119), radius=18, fill="#1d3b50")
    logo = Image.open(BytesIO(logo_bytes())).convert("RGBA").resize((54, 54), Image.Resampling.LANCZOS)
    canvas.paste(logo, (63, 59), logo)
    draw.text((139, 68), "LocalWeather", font=card_font(30, True), fill="#effaff", anchor="lt")

    badge_font = card_font(17, True)
    badge_width = round(draw.textlength(theme.category, font=badge_font)) + 38
    draw.rounded_rectangle((842 - badge_width, 67, 842, 105), radius=19, fill=theme.tint)
    draw.text((842 - badge_width // 2, 86), theme.category, font=badge_font, fill=theme.ink, anchor="mm")
    title_font = card_font(43, True)
    draw.text((58, 145), fit_text(draw, subject, title_font, 777), font=title_font, fill="#effaff", anchor="lt")

    draw.rounded_rectangle((58, 222, 842, 396), radius=24, fill="#18384d", outline="#365569", width=2)
    draw.rounded_rectangle((76, 250, 81, 367), radius=2, fill=theme.accent)
    label_font = card_font(23)
    draw.text((102, 250), card.metric_label, font=label_font, fill="#c5dce7", anchor="lt")
    metric_font = card_font(57 if len(card.metric_value) <= 10 else 42, True)
    metric_width = 300 if card.facts else 710
    draw.text((101, 292), fit_text(draw, card.metric_value, metric_font, metric_width),
              font=metric_font, fill=theme.accent, anchor="lt")
    if card.facts:
        draw.line((425, 244, 425, 374), fill="#416074", width=2)
        for i, (label, value) in enumerate(card.facts):
            y = 249 + i * 43
            draw.text((452, y), label, font=card_font(20), fill="#c5dce7", anchor="lt")
            draw.text((817, y), value, font=card_font(22, True), fill="#effaff", anchor="rt")

    footer_font = card_font(20, True)
    draw.text((59, 418), fit_text(draw, f"Trạm {card.station}", footer_font, 776),
              font=footer_font, fill="#e1f2f8", anchor="lt")
    draw.text((59, 451), f"{card.time_label} · {card.time_value} (giờ Việt Nam)", font=card_font(19),
              fill="#accbd9", anchor="lt")
    output = BytesIO()
    canvas.save(output, "PNG", optimize=True)
    return output.getvalue()
