import json
from threading import Event, Lock

import paho.mqtt.client as mqtt

from app.services.alert_service import alert_topic


class StationAlertTests:
    def __init__(self, device_id):
        self.device_id = device_id
        self.reply_topic = f"commissioning/{device_id}/alert-test-result"
        self._pending = {}
        self._lock = Lock()

    def send(self, client, request_id, kind):
        if not client.is_connected():
            return "failed", "mqtt_offline"
        ready = Event()
        with self._lock:
            self._pending[request_id] = (ready, None)
        try:
            payload = {"type": "rain_alert_test", "device_id": self.device_id,
                       "request_id": request_id, "kind": kind}
            try:
                published = client.publish(alert_topic(self.device_id), json.dumps(payload), qos=1, retain=False)
                if published.rc != mqtt.MQTT_ERR_SUCCESS:
                    return "failed", "mqtt_publish_failed"
            except Exception:
                return "unconfirmed", "station_no_reply"
            if not ready.wait(5):
                return "unconfirmed", "station_no_reply"
            with self._lock:
                _, result = self._pending[request_id]
            return ("accepted" if result == "started" else "failed"), f"station_{result}"
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    def receive(self, payload):
        try:
            reply = json.loads(payload)
            request_id = reply["request_id"]
            result = reply["result"]
            if (reply["device_id"] != self.device_id or not isinstance(request_id, str)
                    or result not in ("started", "busy", "wet")):
                return
        except (KeyError, TypeError, ValueError):
            return
        with self._lock:
            pending = self._pending.get(request_id)
            if pending is not None and pending[1] is None:
                self._pending[request_id] = (pending[0], result)
                pending[0].set()
