from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import NotificationDelivery, NotificationStationState, WeatherMeasurement
from app.db.session import get_db
from app.ingestion import mqtt_worker
from app import main
from app.services import notifications
from app.services.notification_channels import DEFAULT_EMAIL, DeliveryResult
from app.services.schema_migrations import apply_migrations
from app.services.station_alert_tests import StationAlertTests

TOKEN = "fake-notification-admin-key-32chars"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
URL = "/api/weather/notifications"
EXTRA = "other@example.com"
app = main.app


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "NOTIFICATION_ADMIN_TOKEN", SecretStr(TOKEN))
    monkeypatch.setattr(settings, "GMAIL_APP_PASSWORD", SecretStr("fake-password"))
    monkeypatch.setattr(settings, "ENABLE_EMAIL_NOTIFICATIONS", True)
    monkeypatch.setattr(settings, "ENABLE_TELEGRAM_NOTIFICATIONS", True)
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "12345")
    monkeypatch.setattr(settings, "NOTIFICATION_DEVICE_ID", "station01")
    monkeypatch.setattr(settings, "ALERT_MAX_DATA_AGE_SECONDS", 120)
    monkeypatch.setattr(settings, "ALERT_COOLDOWN_SECONDS", 180)

    schema = "test_notifications_" + uuid4().hex
    root = create_engine(settings.DATABASE_URL)
    with root.begin() as db:
        db.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = create_engine(settings.DATABASE_URL, connect_args={"options": f"-c search_path={schema}"})

    @contextmanager
    def connect():
        with Session(engine) as db, db.begin():
            yield db

    def dependency():
        with Session(engine) as db:
            yield db

    try:
        apply_migrations(engine)
        monkeypatch.setattr(notifications, "get_db_context", connect)
        monkeypatch.setattr(mqtt_worker, "get_db_context", connect)
        monkeys = [Mock(return_value=DeliveryResult("accepted", "test_accepted")) for _ in range(2)]
        monkeypatch.setattr(notifications, "send_email", monkeys[0])
        monkeypatch.setattr(notifications, "send_telegram", monkeys[1])
        monkeypatch.setitem(app.dependency_overrides, get_db, dependency)
        yield SimpleNamespace(connect=connect, client=TestClient(app), email=monkeys[0], telegram=monkeys[1])
    finally:
        engine.dispose()
        with root.begin() as db:
            db.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        root.dispose()


def test_recipient_management_and_test_send(configured):
    app_client = configured.client
    assert app_client.get(URL).status_code == 401
    assert app_client.get(URL, headers=AUTH).json()["recipients"] == [{"email": DEFAULT_EMAIL, "is_default": True}]
    assert app_client.request("DELETE", URL + "/recipients", json={"email": DEFAULT_EMAIL.upper()}, headers=AUTH).status_code == 409
    assert app_client.post(URL + "/recipients", json={"email": "bad@"}, headers=AUTH).status_code == 422
    assert app_client.post(URL + "/recipients", json={"email": EXTRA.upper()}, headers=AUTH).status_code == 201
    assert app_client.post(URL + "/recipients", json={"email": EXTRA}, headers=AUTH).status_code == 409
    assert app_client.get(URL, headers=AUTH).json()["recipients"][1]["email"] == EXTRA
    test_request = app_client.post(URL + "/test", headers=AUTH)
    assert test_request.status_code == 202
    assert app_client.post(URL + "/test", headers=AUTH).status_code == 429
    path = URL + "/test/" + test_request.json()["test_id"]
    queued = app_client.get(path, headers=AUTH).json()["deliveries"]
    assert [(row["channel"], row["recipient"], row["status"]) for row in queued] == [
        ("email", DEFAULT_EMAIL, "pending"), ("email", EXTRA, "pending"), ("telegram", None, "pending"),
    ]
    assert all(notifications.deliver_one() for _ in queued)
    assert not notifications.deliver_one()
    outcomes = app_client.get(path, headers=AUTH).json()["deliveries"]
    assert [(row["recipient"], row["status"]) for row in outcomes] == [
        (DEFAULT_EMAIL, "accepted"), (EXTRA, "accepted"), (None, "accepted"),
    ]
    assert [call.args[0] for call in configured.email.call_args_list] == [DEFAULT_EMAIL, EXTRA]
    configured.telegram.assert_called_once()
    assert configured.telegram.call_args.args[0] == "12345"
    assert configured.email.call_args.args[3].kind == "test"
    assert app_client.request("DELETE", URL + "/recipients", json={"email": EXTRA}, headers=AUTH).status_code == 204
    assert [row["email"] for row in app_client.get(URL, headers=AUTH).json()["recipients"]] == [DEFAULT_EMAIL]


@pytest.mark.parametrize("kind", ["forecast", "rain_detected"])
def test_typed_test_sends_to_station_and_saved_recipients_without_simulating_telemetry(configured, monkeypatch, kind):
    worker = Mock()
    worker.alert_tests.send.return_value = ("accepted", "station_started")
    monkeypatch.setattr(app.state, "mqtt_worker", worker, raising=False)
    assert configured.client.post(URL + "/recipients", json={"email": EXTRA}, headers=AUTH).status_code == 201
    result = configured.client.post(URL + "/test", json={"kind": kind}, headers=AUTH)
    assert result.status_code == 202
    test_id = result.json()["test_id"]
    worker.alert_tests.send.assert_called_once_with(worker.client, test_id, kind)
    for _ in range(3):
        assert notifications.deliver_one()
    assert not notifications.deliver_one()
    path = URL + "/test/" + test_id
    deliveries = configured.client.get(path, headers=AUTH).json()["deliveries"]
    assert [(row["channel"], row["recipient"]) for row in deliveries] == [
        ("email", DEFAULT_EMAIL), ("email", EXTRA), ("telegram", None), ("station", None),
    ]
    assert all(row["status"] == "accepted" for row in deliveries)
    assert deliveries[-1]["code"] == "station_started"
    assert configured.email.call_args.args[1].startswith("[Mẫu thử]")
    assert configured.email.call_args.args[3].kind == kind
    with configured.connect() as db:
        assert not db.scalars(select(WeatherMeasurement)).all()
        assert not db.scalars(select(NotificationStationState)).all()


def test_station_confirmed_only_by_correlated_device_reply():
    service = StationAlertTests("station01")
    client = Mock()

    def publish(topic, content, *, qos, retain):
        assert (topic, qos, retain) == ("weather/station01/alert", 1, False)
        assert json.loads(content) == {"type": "rain_alert_test", "device_id": "station01",
                                       "request_id": "sample-id", "kind": "rain_detected"}
        service.receive(b'{"device_id":"other","request_id":"sample-id","result":"started"}')
        service.receive(b'{"device_id":"station01","request_id":"unrelated","result":"started"}')
        service.receive(b'{"device_id":"station01","request_id":"sample-id","result":"wet"}')
        return SimpleNamespace(rc=0)

    client.publish.side_effect = publish
    assert service.send(client, "sample-id", "rain_detected") == ("failed", "station_wet")


def test_mqtt_rain_transition_and_forecast_have_independent_durable_state(configured):
    start = datetime.now(timezone.utc) - timedelta(seconds=20)
    worker = mqtt_worker.MQTTIngestionWorker()

    def record(second, wet, device="station01", retain=False):
        sample = {"device_id": device, "temperature": 29.4, "humidity": 85, "pressure": 1005,
                  "rain_detected": wet, "timestamp": (start + timedelta(seconds=second)).isoformat()}
        message = SimpleNamespace(topic=f"weather/{device}/data", payload=json.dumps(sample).encode(), retain=retain)
        worker._on_message(None, None, message)

    def forecast(second, probability, *, age_seconds=1):
        now = start + timedelta(seconds=second)
        notifications.observe_forecast("station01", probability, 0.7, 30, now, now - timedelta(seconds=age_seconds))

    record(0, 0)
    record(1, 1, retain=True)
    record(2, 1)
    record(3, 1)
    record(1.5, 0)  # Out-of-order dry sample cannot rearm the detector.
    record(4, 1)
    record(5, 0)
    record(6, 1)
    record(6, 1)  # MQTT retransmission.
    record(7, 0, "simulator")
    record(8, 1, "simulator")
    forecast(10, 0.8, age_seconds=121)
    forecast(11, 0.7)
    forecast(210, 0.8)  # Still above threshold after cooldown.
    forecast(215, 0.69)
    forecast(216, 0.8)
    forecast(217, 0.6)
    forecast(218, 0.8)  # Rearmed but still in cooldown.

    with configured.connect() as db:
        rows = db.scalars(select(NotificationDelivery).order_by(NotificationDelivery.id)).all()
        assert [(r.kind, r.channel) for r in rows] == [
            (kind, channel) for kind in ("rain_detected", "rain_detected", "forecast", "forecast")
            for channel in ("email", "telegram")
        ]
        assert "29.4 °C" in rows[0].body and "85.0 %" in rows[0].body and "1005.0 hPa" in rows[0].body
        assert "+30 phút" in rows[-1].body
        assert rows[0].presentation["metric_value"] == "Đang ướt"
        assert rows[-1].presentation["facts"][0] == ["Mốc dự báo", "+30 phút"]
        assert len(db.scalars(select(WeatherMeasurement)).all()) == 10
    configured.email.assert_not_called()
    configured.telegram.assert_not_called()


def test_worker_retries_only_temporary_failure_and_cancels_removed_recipient(configured):
    now = datetime.now(timezone.utc)
    configured.client.post(URL + "/recipients", json={"email": EXTRA}, headers=AUTH)
    with configured.connect() as db:
        notifications.enqueue(db, "station01", "forecast", "Thử dự báo", "Nội dung", now)
    configured.client.request("DELETE", URL + "/recipients", json={"email": EXTRA}, headers=AUTH)

    configured.email.side_effect = [DeliveryResult("retry", "smtp_451"), DeliveryResult("accepted", "smtp_accepted")]
    assert notifications.deliver_one(now)
    assert notifications.deliver_one(now)
    assert not notifications.deliver_one(now + timedelta(seconds=29))
    assert notifications.deliver_one(now + timedelta(seconds=30))
    assert not notifications.deliver_one(now + timedelta(seconds=31))
    assert configured.email.call_count == 2
    assert configured.telegram.call_count == 1

    with configured.connect() as db:
        interrupted = db.scalar(select(NotificationDelivery).where(NotificationDelivery.destination == DEFAULT_EMAIL))
        interrupted.status = "sending"
        interrupted.next_attempt_at = now
    assert notifications.deliver_one(now)
    with configured.connect() as db:
        statuses = {row.destination: row.status for row in db.scalars(select(NotificationDelivery))}
    assert statuses == {DEFAULT_EMAIL: "unconfirmed", EXTRA: "cancelled", "12345": "accepted"}
    assert configured.email.call_count == 2


def test_lifespan_worker_delivers_queued_test_automatically(configured, monkeypatch):
    monkeypatch.setattr(settings, "ALERT_MONITOR_ENABLED", False)
    monkeypatch.setattr(settings, "AUTO_MIGRATE", False)  # The isolated test schema is already migrated.
    mqtt = Mock()
    monkeypatch.setattr(main, "MQTTIngestionWorker", Mock(return_value=mqtt))
    with TestClient(app) as client:
        queued = client.post(URL + "/test", headers=AUTH)
        assert queued.status_code == 202
        path = URL + "/test/" + queued.json()["test_id"]
        deadline = monotonic() + 6
        while monotonic() < deadline:
            statuses = {row["status"] for row in client.get(path, headers=AUTH).json()["deliveries"]}
            if statuses == {"accepted"}:
                break
            sleep(0.05)
        assert statuses == {"accepted"}
    mqtt.stop.assert_called_once()
