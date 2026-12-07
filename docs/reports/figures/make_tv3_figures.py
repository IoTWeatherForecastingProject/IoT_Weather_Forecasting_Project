"""Vẽ các hình Chương 5 của báo cáo TV3 vào docs/reports/figures/.

Chạy từ thư mục gốc:  ai_engine/.venv/Scripts/python.exe docs/reports/figures/make_tv3_figures.py
Dữ liệu trong hình đều là dữ liệu tổng hợp hoặc file mẫu của repo; hình chỉ minh họa phương pháp.
"""
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "ai_engine"))

from rain_classification.features import build_rain_dataset
from sensor_analytics.anomaly_detector import SensorAnomalyDetector

plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
BLUE, ORANGE, RED, GREY, GREEN = "#2b6cb0", "#dd6b20", "#c53030", "#a0aec0", "#2f855a"


def fig_causal_windows():
    """Hình 5.1: ô lưới (t-Δ, t], cửa sổ đặc trưng, cửa sổ nhãn (t, t+h] và chia tập có purge."""
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(9, 5.2), gridspec_kw={"height_ratios": [1.3, 1]})
    t = 0
    ax.axvline(t, color="black", lw=1.5)
    ax.text(t + 1.5, 3.65, "t (thời điểm dự báo)", ha="left", fontsize=9)
    ax.barh(3, 60, left=-60, height=0.5, color=BLUE, alpha=0.35)
    ax.text(-30, 3, "Đặc trưng: chỉ dùng dữ liệu ≤ t\n(press_diff_60m, hum_diff_60m, …)", ha="center", va="center", fontsize=8.5)
    ax.barh(2, 1, left=-1, height=0.5, color=BLUE)
    ax.annotate("Ô lưới (t − Δ, t] gán nhãn t", xy=(-0.5, 2), xytext=(-40, 2), va="center", fontsize=8.5,
                arrowprops={"arrowstyle": "->", "color": BLUE})
    for h, y in ((10, 1), (30, 0.4), (60, -0.2)):
        ax.barh(y, h, left=t, height=0.4, color=ORANGE, alpha=0.6)
        ax.text(h + 1, y, f"Nhãn +{h} phút: có mưa trong (t, t + {h}]", va="center", fontsize=8.5)
    ax.set_xlim(-65, 110)
    ax.set_ylim(-0.6, 4)
    ax.set_yticks([])
    ax.set_xlabel("Phút so với t")
    ax.set_title("(a) Cửa sổ đặc trưng và cửa sổ nhãn")

    spans = [("Train 70%", 0, 70, BLUE), ("Calibration 15%", 70, 85, GREEN), ("Test 15%", 85, 100, ORANGE)]
    for name, a, b, c in spans:
        ax2.barh(0, b - a, left=a, color=c, alpha=0.55, height=0.5)
        ax2.text((a + b) / 2 - 1.5, 0, name, ha="center", va="center", fontsize=8.5)
    for edge in (70, 85):
        ax2.barh(0, 3, left=edge - 3, color=RED, height=0.5, hatch="///", alpha=0.6)
    ax2.text(68.5, -0.55, "purged: t + h vượt ranh giới", color=RED, ha="center", fontsize=8.5)
    ax2.set_xlim(0, 100)
    ax2.set_ylim(-0.9, 0.5)
    ax2.set_yticks([])
    ax2.set_xlabel("Thứ tự thời gian (%)")
    ax2.set_title("(b) Chia tập theo thời gian, loại mẫu ở biên")
    fig.tight_layout()
    fig.savefig(OUT / "tv3_fig5_1_causal_split.png", dpi=150)
    plt.close(fig)


def _series(minutes, step_s=10, start="2026-12-01T00:00:00Z", **cols):
    n = int(minutes * 60 / step_s)
    ts = pd.date_range(start, periods=n, freq=f"{step_s}s")
    rng = np.random.default_rng(0)
    data = {"timestamp": ts}
    for name, (base, noise) in cols.items():
        data[name] = base + rng.normal(0, noise, n) if noise else np.full(n, float(base))
    return pd.DataFrame(data)


def fig_anomaly_scenarios():
    """Hình 5.3: chạy SensorAnomalyDetector.analyze thật trên 4 chuỗi tổng hợp."""
    base = {"temperature": (31.5, 0.08), "humidity": (75, 0.3), "pressure": (1008, 0.05), "rain_detected": (0, 0)}

    spike = _series(30, **base)
    spike.loc[spike.index[-1], "temperature"] = 40.0

    frozen = _series(60, **base)
    frozen.loc[frozen.index[-240:], "pressure"] = frozen["pressure"].iloc[-241]

    stuck = _series(420, step_s=60, **{**base, "humidity": (55, 1.0)})
    stuck.loc[stuck.index[-390:], "rain_detected"] = 1

    rain = _series(420, step_s=60, **base)
    rain.loc[rain.index[-390:], "rain_detected"] = 1
    rain.loc[rain.index[-390:], "humidity"] = 96 + np.random.default_rng(1).normal(0, 0.5, 390)
    rain.loc[rain.index[-390:], "pressure"] = np.linspace(1008, 1005.5, 390)

    cases = [
        ("Đột biến nhiệt độ (+8,5 °C trong 10 s)", spike, "temperature", "°C"),
        ("Áp suất kẹt 40 phút (treo I2C)", frozen, "pressure", "hPa"),
        ("Tấm dò báo ướt 6,5 giờ, độ ẩm 55%", stuck, "rain_detected", ""),
        ("Mưa thật: ướt, độ ẩm 96%, áp suất giảm", rain, "rain_detected", ""),
    ]
    fig, axes = plt.subplots(2, 2, figsize=(10, 6))
    for ax, (title, df, col, unit) in zip(axes.flat, cases):
        report = SensorAnomalyDetector.analyze(df)
        kinds = sorted({a["type"] for a in report["anomalies"]}) or ["không có dị thường"]
        color = {"OK": GREEN, "WARNING": ORANGE, "FAULT": RED}.get(report["status"], GREY)
        x = (df["timestamp"] - df["timestamp"].iloc[-1]).dt.total_seconds() / 60
        if col == "rain_detected":
            ax.fill_between(x, df[col], step="post", color=BLUE, alpha=0.3, label="rain_detected")
            ax2 = ax.twinx()
            ax2.plot(x, df["humidity"], color=ORANGE, lw=1, label="Độ ẩm (%)")
            ax2.set_ylim(0, 130)
            ax2.set_ylabel("Độ ẩm (%)", color=ORANGE)
            ax.set_ylim(0, 1.6)
            ax.set_ylabel("Báo ướt (0/1)")
        else:
            ax.plot(x, df[col], color=BLUE, lw=1)
            ax.set_ylabel(unit)
        ax.set_title(title, fontsize=9.5)
        ax.set_xlabel("Phút trước bản ghi mới nhất")
        ax.text(0.02, 0.95, f"{report['status']}: {', '.join(kinds)}", transform=ax.transAxes, va="top",
                fontsize=8.5, color="white", bbox={"boxstyle": "round", "fc": color, "ec": "none"})
    fig.suptitle("Kết quả SensorAnomalyDetector.analyze trên dữ liệu tổng hợp", fontsize=11)
    fig.tight_layout()
    fig.savefig(OUT / "tv3_fig5_3_anomaly_scenarios.png", dpi=150)
    plt.close(fig)


def fig_rain_features():
    """Hình 5.2: đặc trưng áp suất/độ ẩm quanh trận mưa trong file dữ liệu mẫu của repo."""
    raw = pd.read_csv(ROOT / "ai_engine" / "data" / "sample" / "sample_weather_data.csv")
    ds = build_rain_dataset(raw, horizons=[30])
    f = ds["features"]
    rain_idx = f.index[f["rain_observed"] == 1]
    win = f.loc[rain_idx[0] - pd.Timedelta(hours=2): rain_idx[-1] + pd.Timedelta(minutes=30)]
    x = (win.index - rain_idx[0]).total_seconds() / 60
    fig, axes = plt.subplots(3, 1, figsize=(9, 6), sharex=True)
    for ax in axes:
        ax.axvspan(0, (rain_idx[-1] - rain_idx[0]).total_seconds() / 60, color=BLUE, alpha=0.12)
    axes[0].plot(x, win["pressure"], color=BLUE)
    axes[0].set_ylabel("Áp suất (hPa)")
    axes[1].plot(x, win["press_diff_30m"], color=RED, label="press_diff_30m")
    axes[1].plot(x, win["press_diff_60m"], color=ORANGE, label="press_diff_60m")
    axes[1].axhline(0, color=GREY, lw=0.8)
    axes[1].set_ylabel("ΔP (hPa)")
    axes[1].legend(fontsize=8, loc="lower left")
    axes[2].plot(x, win["hum_diff_30m"], color=GREEN, label="hum_diff_30m")
    axes[2].axhline(0, color=GREY, lw=0.8)
    axes[2].set_ylabel("ΔRH (%)")
    axes[2].legend(fontsize=8, loc="upper left")
    axes[2].set_xlabel("Phút so với lúc cảm biến bắt đầu báo mưa (vùng xanh: đang mưa)")
    fig.suptitle("Đặc trưng tụt áp và tăng ẩm quanh trận mưa trong dữ liệu mẫu (tổng hợp)", fontsize=11)
    fig.tight_layout()
    fig.savefig(OUT / "tv3_fig5_2_rain_features.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    fig_causal_windows()
    fig_rain_features()
    fig_anomaly_scenarios()
    print("Saved figures to", OUT)
