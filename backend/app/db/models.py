from datetime import datetime, timezone
from sqlalchemy import (
    Column, Integer, BigInteger, Numeric, String, DateTime,
    SmallInteger, Boolean, Text, Index, UniqueConstraint, desc
)
from sqlalchemy.dialects.postgresql import JSONB
from app.db.session import Base


class WeatherMeasurement(Base):
    __tablename__ = "weather_measurements"

    __table_args__ = (
        Index("idx_weather_device_timestamp", "device_id", desc("timestamp")),
        Index("uq_weather_message_key", "message_key", unique=True),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    device_id = Column(String(50), nullable=False)
    timestamp = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    temperature = Column(Numeric(5, 2), nullable=False)
    humidity = Column(Numeric(5, 2), nullable=False)
    pressure = Column(Numeric(6, 2), nullable=False)
    rain_raw = Column(Integer, nullable=True)
    rain_detected = Column(SmallInteger, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    message_key = Column(String(64), nullable=True)


class ReferenceWeather(Base):
    __tablename__ = "reference_weather"
    __table_args__ = (Index("idx_reference_source_ts", "source", desc("timestamp")),
                      UniqueConstraint("source", "timestamp", name="uq_reference_source_ts"))
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    source = Column(String(30), nullable=False)
    timestamp = Column(DateTime(timezone=True), nullable=False)
    lat = Column(Numeric(8, 5), nullable=False)
    lon = Column(Numeric(8, 5), nullable=False)
    temperature = Column(Numeric(5, 2))
    humidity = Column(Numeric(5, 2))
    pressure = Column(Numeric(6, 2))
    precipitation = Column(Numeric(6, 2))
    fetched_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class AlertLog(Base):
    __tablename__ = "alert_logs"

    __table_args__ = (
        Index("idx_alert_logs_timestamp", desc("timestamp")),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    device_id = Column(String(50), nullable=False)
    timestamp = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    alert_type = Column(String(50), nullable=False)
    rain_probability = Column(Numeric(5, 4), nullable=False)
    threshold = Column(Numeric(5, 4), nullable=False)
    mqtt_sent = Column(Boolean, default=False)
    telegram_sent = Column(Boolean, default=False)
    notes = Column(Text, nullable=True)


class SystemConfig(Base):
    __tablename__ = "system_config"

    config_key = Column(String(100), primary_key=True)
    config_value = Column(String(255), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class ForecastSnapshot(Base):
    __tablename__ = "forecast_snapshots"

    device_id = Column(String(50), primary_key=True)
    slot_at = Column(DateTime(timezone=True), primary_key=True)
    horizon_minutes = Column(SmallInteger, primary_key=True)
    issued_at = Column(DateTime(timezone=True), nullable=False)
    reference_at = Column(DateTime(timezone=True), nullable=False)
    valid_at = Column(DateTime(timezone=True), nullable=False)
    temperature_c = Column(Numeric(5, 2))
    baseline_temperature_c = Column(Numeric(5, 2), nullable=False)
    rain_probability = Column(Numeric(5, 4))
    rain_threshold = Column(Numeric(5, 4), nullable=False)


class ForecastTestPeriod(Base):
    __tablename__ = "forecast_test_periods"

    device_id = Column(String(50), primary_key=True)
    starts_at = Column(DateTime(timezone=True), primary_key=True)
    ends_at = Column(DateTime(timezone=True), primary_key=True)


class NotificationRecipient(Base):
    __tablename__ = "notification_recipients"

    email = Column(String(254), primary_key=True)


class NotificationStationState(Base):
    __tablename__ = "notification_station_state"

    device_id = Column(String(50), primary_key=True)
    rain_wet = Column(Boolean)
    rain_sample_at = Column(DateTime(timezone=True))
    forecast_sample_at = Column(DateTime(timezone=True))
    forecast_notified = Column(Boolean, default=False, nullable=False)
    last_forecast_notification_at = Column(DateTime(timezone=True))


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    device_id = Column(String(50), nullable=False)
    kind = Column(String(24), nullable=False)
    channel = Column(String(8), nullable=False)
    destination = Column(String(254), nullable=False)
    subject = Column(String(160), nullable=False)
    body = Column(Text, nullable=False)
    presentation = Column(JSONB)
    created_at = Column(DateTime(timezone=True), nullable=False)
    next_attempt_at = Column(DateTime(timezone=True), nullable=False)
    attempts = Column(SmallInteger, default=0, nullable=False)
    status = Column(String(16), default="pending", nullable=False)
    result_code = Column(String(64))
    test_id = Column(String(32))

