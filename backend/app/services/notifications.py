import asyncio
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db.models import NotificationDelivery, NotificationRecipient, NotificationStationState
from app.db.session import get_db_context
from app.services.notification_channels import (
    DEFAULT_EMAIL, enabled_channels, send_email, send_telegram,
)
from app.services.notification_presentation import NotificationPresentation

logger = logging.getLogger(__name__)
LOCAL_TIMEZONE = timezone(timedelta(hours=7))
DELIVERY_LIFETIME = timedelta(minutes=15)
FORECAST_LIFETIME = timedelta(minutes=5)
SEND_DEADLINE = timedelta(minutes=2)
RETRY_DELAYS = (30, 120)


def local_time(value):
    return value.astimezone(LOCAL_TIMEZONE).strftime("%H:%M:%S %d/%m/%Y")


def extra_recipients(db):
    return list(db.scalars(select(NotificationRecipient.email).order_by(NotificationRecipient.email)))


def enqueue(db, device_id, kind, subject, body, now, *, test_id=None, card=None):
    channels = enabled_channels()
    destinations = []
    if channels["email"]:
        emails = dict.fromkeys([DEFAULT_EMAIL, *extra_recipients(db)])
        destinations = [("email", email) for email in emails]
    if channels["telegram"]:
        destinations.append(("telegram", settings.TELEGRAM_CHAT_ID.strip()))
    presentation = card.model_dump(mode="json") if card is not None else None
    for channel, destination in destinations:
        db.add(NotificationDelivery(
            device_id=device_id, kind=kind, channel=channel, destination=destination,
            subject=subject, body=body, presentation=presentation,
            created_at=now, next_attempt_at=now, test_id=test_id,
        ))
    return len(destinations)


def lock_station(db, device_id):
    db.execute(insert(NotificationStationState).values(device_id=device_id).on_conflict_do_nothing())
    return db.scalar(select(NotificationStationState).where(
        NotificationStationState.device_id == device_id
    ).with_for_update())


def observe_rain(db, sample, now):
    device_id = sample["device_id"]
    measured_at = sample["timestamp"]
    if (device_id != settings.NOTIFICATION_DEVICE_ID or not any(enabled_channels().values())
            or (now - measured_at).total_seconds() > settings.ALERT_MAX_DATA_AGE_SECONDS):
        return
    try:
        with db.begin_nested():
            update_rain_state(db, sample, now)
    except SQLAlchemyError:
        logger.error("Khong ghi duoc trang thai mua vao hang doi thong bao")


def update_rain_state(db, sample, now):
    device_id = sample["device_id"]
    measured_at = sample["timestamp"]
    station = lock_station(db, device_id)
    if station.rain_sample_at and measured_at <= station.rain_sample_at:
        return
    wet = bool(sample["rain_detected"])
    if wet and station.rain_wet is False:
        subject, body, card = rain_notification(sample)
        enqueue(db, device_id, "rain_detected", subject, body, now, card=card)
    station.rain_wet = wet
    station.rain_sample_at = measured_at


def rain_notification(sample):
    device_id = sample["device_id"]
    observed_at = local_time(sample["timestamp"])
    facts = []
    for field, label, unit, minimum, maximum in (
        ("temperature", "Nhiệt độ", "°C", -40, 85),
        ("humidity", "Độ ẩm", "%", 0, 100),
        ("pressure", "Áp suất", "hPa", 300, 1100),
    ):
        value = sample[field]
        if minimum <= value <= maximum:
            facts.append((label, f"{value:.1f} {unit}"))
    lines = [f"Trạm {device_id} phát hiện tấm dò mưa chuyển sang ướt.",
             f"Thời điểm ghi nhận {observed_at} (giờ Việt Nam).",
             *(f"{label} {value}" for label, value in facts)]
    card = NotificationPresentation(kind="rain_detected", station=device_id,
                                    time_label="Ghi nhận", time_value=observed_at,
                                    metric_label="TẤM DÒ MƯA", metric_value="Đang ướt", facts=facts)
    return "Đã phát hiện mưa", "\n".join(lines), card


def forecast_notification(device_id, probability, threshold, horizon, evaluated_at):
    timestamp = local_time(evaluated_at)
    probability_text, threshold_text = f"{probability:.1%}", f"{threshold:.1%}"
    horizon_text = f"+{horizon} phút"
    body = (f"Trạm {device_id} dự báo xác suất mưa {probability_text} "
            f"ở mốc {horizon_text} (ngưỡng {threshold_text}).\n"
            f"Thời điểm dự báo {timestamp} (giờ Việt Nam).")
    card = NotificationPresentation(kind="forecast", station=device_id,
                                    time_label="Dự báo lúc", time_value=timestamp,
                                    metric_label="XÁC SUẤT MƯA", metric_value=probability_text,
                                    facts=[("Mốc dự báo", horizon_text), ("Ngưỡng cảnh báo", threshold_text)])
    return "Dự báo sắp mưa", body, card


def observe_forecast(device_id, probability, threshold, horizon, evaluated_at, measured_at):
    if (device_id != settings.NOTIFICATION_DEVICE_ID or not any(enabled_channels().values())
            or not 0 <= probability <= 1
            or not 0 <= (evaluated_at - measured_at).total_seconds() <= settings.ALERT_MAX_DATA_AGE_SECONDS):
        return
    try:
        with get_db_context() as db:
            station = lock_station(db, device_id)
            if station.forecast_sample_at and evaluated_at <= station.forecast_sample_at:
                return
            station.forecast_sample_at = evaluated_at
            if probability < threshold:
                station.forecast_notified = False
                return
            cooldown = timedelta(seconds=settings.ALERT_COOLDOWN_SECONDS)
            last = station.last_forecast_notification_at
            if station.forecast_notified or (last and evaluated_at - last < cooldown):
                return
            subject, body, card = forecast_notification(device_id, probability, threshold, horizon, evaluated_at)
            if enqueue(db, device_id, "forecast", subject, body, evaluated_at, card=card):
                station.forecast_notified = True
                station.last_forecast_notification_at = evaluated_at
    except Exception:
        logger.error("Khong ghi duoc canh bao du bao vao hang doi")


def deliver_one(now=None):
    now = now or datetime.now(timezone.utc)
    with get_db_context() as db:
        delivery = db.scalar(select(NotificationDelivery).where(
            NotificationDelivery.status.in_(("pending", "sending")), NotificationDelivery.next_attempt_at <= now,
        ).order_by(NotificationDelivery.next_attempt_at, NotificationDelivery.id)
            .limit(1).with_for_update(skip_locked=True))
        if delivery is None:
            return False
        if delivery.status == "sending":
            # A previous process could have sent this row before it stopped.
            delivery.status = "unconfirmed"
            delivery.result_code = "worker_interrupted"
            return True
        expiry = delivery.created_at + (FORECAST_LIFETIME if delivery.kind == "forecast" else DELIVERY_LIFETIME)
        active = enabled_channels()[delivery.channel]
        if delivery.channel == "email":
            active = active and (delivery.destination == DEFAULT_EMAIL
                                 or db.get(NotificationRecipient, delivery.destination) is not None)
        else:
            active = active and delivery.destination == settings.TELEGRAM_CHAT_ID.strip()
        if now >= expiry:
            delivery.status = "expired"
            return True
        elif not active:
            delivery.status = "cancelled"
            return True
        delivery.status = "sending"
        delivery.attempts += 1
        delivery.next_attempt_at = now + SEND_DEADLINE
        delivery_id = delivery.id
        sender = send_email if delivery.channel == "email" else send_telegram
        card = NotificationPresentation.model_validate(delivery.presentation) if delivery.presentation else None
        args = (delivery.destination, delivery.subject, delivery.body, card)

    result = sender(*args)
    with get_db_context() as db:
        delivery = db.get(NotificationDelivery, delivery_id, with_for_update=True)
        delivery.result_code = result.code
        delivery.status = result.status
        if result.status == "retry":
            delivery.status = "failed"
            if delivery.attempts <= len(RETRY_DELAYS):
                delay = max(result.retry_after, RETRY_DELAYS[delivery.attempts - 1])
                due = now + timedelta(seconds=delay)
                if due < expiry:
                    delivery.status = "pending"
                    delivery.next_attempt_at = due
        logger.info("Notification id=%s channel=%s status=%s code=%s",
                    delivery.id, delivery.channel, delivery.status, delivery.result_code)
        return True


async def run_notifications(stop):
    while not stop.is_set():
        try:
            if await asyncio.to_thread(deliver_one):
                continue
        except Exception:
            logger.error("Khong xu ly duoc hang doi thong bao; se thu lai")
        try:
            await asyncio.wait_for(stop.wait(), timeout=2)
        except asyncio.TimeoutError:
            continue
