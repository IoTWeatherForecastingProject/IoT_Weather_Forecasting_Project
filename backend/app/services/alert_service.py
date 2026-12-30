import json
import logging
import math
import threading
import time
from datetime import datetime, timezone
import paho.mqtt.client as mqtt
from app.config import settings
from app.db.session import get_db_context
from app.db.models import AlertLog

logger = logging.getLogger(__name__)


def alert_topic(device_id):
    template = settings.MQTT_ALERT_TOPIC
    if template == "weather/station01/alert":
        template = "weather/{device_id}/alert"
    return template.replace("{device_id}", device_id)


class AlertService:
    # One uvicorn process: serialize each device across API and monitor threads.
    _lock = threading.Lock()
    _in_flight: set[str] = set()
    _last_sent: dict[str, float] = {}

    @classmethod
    def evaluate_and_trigger(
        cls,
        device_id: str,
        rain_probability: float,
        horizon_minutes: int,
        mqtt_client=None,
        threshold: float = None
    ) -> bool:
        """Đánh giá xác suất mưa và kích hoạt vòng lặp điều khiển phản hồi 2 chiều nếu vượt ngưỡng."""
        if threshold is None:
            threshold = settings.RAIN_ALERT_THRESHOLD

        if (not math.isfinite(rain_probability) or not math.isfinite(threshold)
                or not 0 <= rain_probability <= 1 or not 0 <= threshold <= 1
                or rain_probability < threshold):
            return False
        if not device_id or any(char in device_id for char in ("/", "+", "#", "\x00")):
            logger.error("[ALERT ENGINE] Device ID khong hop le cho MQTT topic")
            return False

        now = time.monotonic()
        with cls._lock:
            if device_id in cls._in_flight:
                return False
            if now - cls._last_sent.get(device_id, -math.inf) < settings.ALERT_COOLDOWN_SECONDS:
                return False
            cls._in_flight.add(device_id)

        try:
            mqtt_sent = False
            mqtt_status = "unavailable"
            if mqtt_client is not None and mqtt_client.is_connected():
                mqtt_sent = cls._publish_alert(mqtt_client, device_id, rain_probability, horizon_minutes)
                mqtt_status = "acknowledged" if mqtt_sent else "failed"
            if mqtt_sent:
                with cls._lock:
                    cls._last_sent[device_id] = time.monotonic()
            cls._log_alert_to_db(
                device_id=device_id, rain_prob=rain_probability, threshold=threshold,
                mqtt_sent=mqtt_sent, notes=f"+{horizon_minutes}m; mqtt={mqtt_status}",
            )
            return mqtt_sent
        finally:
            with cls._lock:
                cls._in_flight.discard(device_id)

    @staticmethod
    def _publish_alert(mqtt_client, device_id, rain_probability, horizon_minutes) -> bool:
        topic = alert_topic(device_id)
        alert_payload = {
            "type": "rain_warning",
            "device_id": device_id,
            "probability": round(rain_probability, 4),
            "forecast_minutes": horizon_minutes,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": {
                "buzzer": True,
                "led_blink": True,
                "oled_message": f"MUA (+{horizon_minutes}m: {int(rain_probability * 100)}%)"
            }
        }
        try:
            info = mqtt_client.publish(topic, json.dumps(alert_payload), qos=1, retain=False)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                logger.warning("[ALERT ENGINE] Publish bi tu choi: rc=%s", info.rc)
                return False
            info.wait_for_publish(timeout=settings.ALERT_MQTT_ACK_TIMEOUT_SECONDS)
            if not info.is_published():
                logger.warning("[ALERT ENGINE] Het thoi gian cho PUBACK: %s", topic)
                return False
            logger.info("[ALERT ENGINE] Broker da ACK canh bao: %s", topic)
            return True
        except Exception as exc:
            logger.error("[ALERT ENGINE] Publish that bai: %s", type(exc).__name__)
            return False

    @staticmethod
    def _log_alert_to_db(device_id: str, rain_prob: float, threshold: float, mqtt_sent: bool, notes: str):
        try:
            with get_db_context() as db:
                log = AlertLog(
                    device_id=device_id,
                    alert_type="rain_warning",
                    rain_probability=rain_prob,
                    threshold=threshold,
                    mqtt_sent=mqtt_sent,
                    notes=notes
                )
                db.add(log)
        except Exception as e:
            logger.error("[ALERT ENGINE] Khong the ghi alert log vao DB: %s", e)

