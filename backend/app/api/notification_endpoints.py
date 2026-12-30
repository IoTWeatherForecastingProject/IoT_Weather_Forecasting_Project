from datetime import datetime, timedelta, timezone
from hmac import compare_digest
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import NotificationDelivery, NotificationRecipient
from app.db.session import get_db
from app.services.notification_channels import DEFAULT_EMAIL, enabled_channels
from app.services.notification_presentation import NotificationPresentation
from app.services.notifications import enqueue, extra_recipients, forecast_notification, local_time, rain_notification
from app.services.rain_threshold import resolve_rain_threshold

bearer = HTTPBearer(auto_error=False)


def require_admin(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    token = settings.NOTIFICATION_ADMIN_TOKEN.get_secret_value()
    if len(token) < 24:
        raise HTTPException(503, "Chưa cấu hình mã quản lý thông báo trên backend.")
    if credentials is None or not compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(401, "Mã quản lý thông báo không đúng.", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/api/weather/notifications", tags=["Notifications"],
                   dependencies=[Depends(require_admin)])


class RecipientRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class AlertTestRequest(BaseModel):
    kind: Literal["forecast", "rain_detected"]


def normalize_email(value):
    email = value.strip().lower()
    local, _, domain = email.rpartition("@")
    if (len(local) > 64 or not re.fullmatch(r"[a-z0-9_+%!'=-]+(?:\.[a-z0-9_+%!'=-]+)*", local)
            or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", domain)):
        raise HTTPException(422, "Địa chỉ email không hợp lệ.")
    return email


@router.get("")
def notification_settings(db: Session = Depends(get_db)):
    return {"recipients": [{"email": DEFAULT_EMAIL, "is_default": True}, *(
        {"email": email, "is_default": False} for email in extra_recipients(db) if email != DEFAULT_EMAIL
    )], "channels": enabled_channels()}


@router.post("/recipients", status_code=201)
def add_recipient(payload: RecipientRequest, db: Session = Depends(get_db)):
    email = normalize_email(payload.email)
    if email == DEFAULT_EMAIL:
        raise HTTPException(409, "Email này đã có trong danh sách.")
    created = db.scalar(insert(NotificationRecipient).values(email=email)
                        .on_conflict_do_nothing().returning(NotificationRecipient.email))
    if created is None:
        raise HTTPException(409, "Email này đã có trong danh sách.")
    db.commit()
    return {"email": created, "is_default": False}


@router.delete("/recipients", status_code=204)
def delete_recipient(payload: RecipientRequest, db: Session = Depends(get_db)):
    email = normalize_email(payload.email)
    if email == DEFAULT_EMAIL:
        raise HTTPException(409, "Email mặc định luôn nhận cảnh báo và không thể xóa.")
    recipient = db.get(NotificationRecipient, email)
    if recipient is None:
        raise HTTPException(404, "Email này đã được xóa hoặc không tồn tại.")
    db.delete(recipient)
    db.execute(update(NotificationDelivery).where(
        NotificationDelivery.channel == "email", NotificationDelivery.destination == email,
        NotificationDelivery.status == "pending",
    ).values(status="cancelled"))
    db.commit()


@router.post("/test", status_code=202)
def queue_test(request: Request, payload: AlertTestRequest | None = None, db: Session = Depends(get_db)):
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('weather_notification_test'))"))
    now = datetime.now(timezone.utc)
    recent = db.scalar(select(NotificationDelivery.id).where(
        NotificationDelivery.kind == "test", NotificationDelivery.created_at > now - timedelta(seconds=30),
    ).limit(1))
    if recent is not None:
        raise HTTPException(429, "Chờ 30 giây trước khi gửi thử lại.")
    test_id = uuid4().hex
    device = settings.NOTIFICATION_DEVICE_ID
    timestamp = local_time(now)
    if payload is None:
        subject = "Kiểm tra cảnh báo Local Weather"
        body = f"Tin nhắn kiểm tra kênh cảnh báo. Thời điểm gửi yêu cầu {timestamp} (giờ Việt Nam)."
        card = NotificationPresentation(kind="test", station=device, time_label="Gửi thử lúc",
                                        time_value=timestamp, metric_label="KÊNH THÔNG BÁO", metric_value="Gửi thử")
    else:
        if payload.kind == "forecast":
            threshold, _, _ = resolve_rain_threshold(db)
            subject, body, card = forecast_notification(device, min(1, max(0.85, threshold + 0.05)), threshold, 30, now)
        else:
            subject, body, card = rain_notification({"device_id": device, "timestamp": now,
                                                     "temperature": 29.4, "humidity": 85, "pressure": 1005.0})
        subject = "[Mẫu thử] " + subject
        body = "Số liệu giả lập.\n" + body

    count = enqueue(db, device, "test", subject, body, now, test_id=test_id, card=card)
    if payload is None and not count:
        raise HTTPException(409, "Chưa bật kênh Gmail hoặc Telegram nào.")
    if payload is not None:
        station = NotificationDelivery(device_id=device, kind="test", channel="station", destination=device,
                                       subject=subject, body=body, created_at=now, next_attempt_at=now,
                                       test_id=test_id, status="unconfirmed", result_code="station_no_reply")
        db.add(station)
    db.commit()

    if payload is not None:
        worker = getattr(request.app.state, "mqtt_worker", None)
        status, code = (worker.alert_tests.send(worker.client, test_id, payload.kind)
                        if worker else ("failed", "mqtt_offline"))
        station.status = status
        station.result_code = code
        db.commit()
    return {"test_id": test_id}


@router.get("/test/{test_id}")
def test_result(test_id: str, db: Session = Depends(get_db)):
    if not re.fullmatch(r"[0-9a-f]{32}", test_id):
        raise HTTPException(404, "Không tìm thấy lượt gửi thử.")
    deliveries = db.scalars(select(NotificationDelivery).where(NotificationDelivery.test_id == test_id)
                            .order_by(NotificationDelivery.id)).all()
    if not deliveries:
        raise HTTPException(404, "Không tìm thấy lượt gửi thử.")
    return {"deliveries": [
        {"channel": row.channel, "recipient": row.destination if row.channel == "email" else None,
         "status": row.status, "code": row.result_code}
        for row in deliveries
    ]}
