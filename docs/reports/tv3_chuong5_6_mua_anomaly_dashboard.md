# Báo cáo Đồ án: Phần TV3

> **Task:** `SYS-04` (phần của TV3), tổng hợp kết quả `SA-01` … `SA-06` và phần TV3 trong `SYS-02`.
> **Người viết:** TV3 (AI + Analytics + Frontend).
> **Cập nhật:** 07/12/2026, theo mã nguồn nhánh `develop` tại commit `31d9ed4` (đã có PR #24–#29).
> **Phạm vi:** Chương 5 và Chương 6 theo bảng phân công trong [`docs/README.md`](../README.md).

Bản này là bản thảo Markdown để đưa vào file báo cáo `.docx`. Số liệu nào chưa có kết quả chạy lại được ghi **[cần bổ sung]**, không điền số ước đoán.

Sơ đồ viết bằng Mermaid, GitHub hiển thị trực tiếp. Khi chuyển sang `.docx`, xuất từng sơ đồ thành PNG (ví dụ qua mermaid.live). Hình PNG nằm trong [`figures/`](figures/). Hình Chương 5 được vẽ lại bằng `ai_engine/.venv/Scripts/python.exe docs/reports/figures/make_tv3_figures.py`.

---

# CHƯƠNG 5. DỰ BÁO XÁC SUẤT MƯA VÀ PHÂN TÍCH DỊ THƯỜNG CẢM BIẾN

## 5.1. Bài toán

Trạm IoT đo nhiệt độ, độ ẩm (DHT11), áp suất (BMP280) và trạng thái mưa (tấm dò mưa, ngõ ra số DO). Hệ thống cần:

1. Ước lượng **xác suất có mưa** trong 10, 30 và 60 phút tới. Xác suất này phải đúng nghĩa tần suất: trong các lần mô hình báo 70%, khoảng 70% số lần thực sự có mưa. Ngưỡng cảnh báo do người dùng chỉnh trên Dashboard được so trực tiếp với xác suất này, nên xác suất lệch thì ngưỡng mất ý nghĩa.
2. **Phát hiện lỗi cảm biến** (đột biến, giá trị kẹt, tấm dò mưa đọng nước) để không đưa dữ liệu hỏng vào mô hình và cảnh báo người vận hành.
3. **Đối chuẩn** số đo của trạm giá rẻ với nguồn khí tượng tham chiếu (Open-Meteo, OpenWeatherMap).

Mã nguồn tương ứng:

| Thư mục / file | Nội dung |
|---|---|
| `ai_engine/rain_classification/features.py` | Lưới thời gian nhân quả, đặc trưng mưa, nhãn tương lai |
| `ai_engine/rain_classification/calibration.py` | Platt scaling, Isotonic regression, `CalibratedRainModel` |
| `ai_engine/rain_classification/evaluation.py` | Chia tập theo thời gian, Brier/ROC-AUC/PR-AUC, BSS, bảng reliability |
| `ai_engine/rain_classification/train_rain.py` | Pipeline huấn luyện trên dữ liệu trạm |
| `ai_engine/sensor_analytics/anomaly_detector.py` | Phát hiện dị thường và trôi cảm biến |
| `ai_engine/openweather_benchmark/` | Crawler, ghép chuỗi thời gian, phân tích sai số |

Vị trí các module của TV3 trong hệ thống (khối màu xanh):

```mermaid
flowchart LR
    ESP["Trạm ESP8266<br/>DHT11 · BMP280 · tấm dò mưa"] -->|MQTT weather/+/data| W["Ingestion Worker"]
    W --> DB[("PostgreSQL<br/>weather_measurements")]
    CR["Crawler Open-Meteo / OWM"]:::tv3 --> REF[("reference_weather")]
    DB --> API["FastAPI<br/>REST + WebSocket"]
    REF --> API
    API --> FC["Dự báo nhiệt độ + mưa<br/>(model đã hiệu chuẩn)"]:::tv3
    API --> AN["SensorAnomalyDetector"]:::tv3
    API --> BM["Đối chuẩn sai số"]:::tv3
    FC --> API
    AN --> API
    BM --> API
    API -->|WebSocket, REST| DASH["Dashboard SCADA"]:::tv3
    DASH -->|POST /alerts/threshold| API
    API -->|MQTT lệnh còi / LED| ESP
    classDef tv3 fill:#d6ecff,stroke:#2b6cb0,color:#1a365d
```

*Sơ đồ 5.1: Các thành phần TV3 trong chuỗi xử lý toàn hệ thống.*

## 5.2. Dữ liệu và nguyên tắc chống rò rỉ thông tin

Dữ liệu chuỗi thời gian dễ bị rò rỉ thông tin tương lai vào đặc trưng, làm kết quả kiểm định đẹp giả. Pipeline áp dụng bốn quy tắc:

1. **Lưới thời gian nhân quả.** Bản ghi thô (chu kỳ 5–10 giây, có thể mất mẫu) được gom về lưới đều. Mỗi ô gồm khoảng `(t − Δ, t]` và mang nhãn `t`, nên giá trị tại `t` chỉ dùng mẫu đo tới `t`. Cảm biến liên tục lấy trung bình trong ô, `rain_detected` lấy giá trị lớn nhất.
2. **Chỉ điền xuôi có giới hạn.** Ô thiếu được forward-fill tối đa 2 bước. Không nội suy, không backward-fill. Khoảng trống dài hơn giữ `NaN` và mẫu đó bị loại.
3. **Nhãn chỉ nhìn về tương lai.** Nhãn horizon `h` tại `t` bằng 1 nếu có mưa trong `(t, t + h]`, không tính chính `t`. Nếu chưa quan sát đủ khoảng này (đuôi chuỗi, mất mẫu) và chưa thấy mưa thì nhãn là `NaN`, không ép về 0. Nhãn được tạo từ cột `rain_observed` chưa điền, để giá trị điền không trở thành nhãn.
4. **Chia tập theo thời gian, có loại mẫu biên.** Train / calibration / test = 70 / 15 / 15 theo thứ tự thời gian, dùng chung ranh giới cho mọi horizon. Mẫu cuối mỗi tập có `t + h` vượt sang tập kế tiếp bị đánh dấu `purged` và loại bỏ.

![Hình 5.1](figures/tv3_fig5_1_causal_split.png)

*Hình 5.1: (a) Đặc trưng tại `t` chỉ dùng dữ liệu tới `t`, nhãn nhìn về khoảng `(t, t + h]`. (b) Chia train / calibration / test theo thời gian, bỏ các mẫu có cửa sổ nhãn vượt ranh giới.*

## 5.3. Đặc trưng

| Nhóm | Đặc trưng | Ý nghĩa vật lý |
|---|---|---|
| Áp suất | `press_diff_{15,30,60}m` | Áp suất tụt nhanh báo hiệu vùng áp thấp hoặc dông |
| Độ ẩm | `hum_diff_{15,30,60}m` | Độ ẩm tăng nhanh trước mưa |
| Nhiệt độ | `temp_diff_30m` | Nhiệt độ giảm đột ngột khi có luồng gió lạnh trước dông |
| Điểm sương | `dew_point_approx ≈ T − (100 − RH)/5` | Chênh lệch nhiệt độ – điểm sương nhỏ thì không khí gần bão hòa |
| Trạng thái mưa | `rain_detected`, `rain_raw`, `rain_raw_roll_mean_10m` | Mưa đang diễn ra có xu hướng kéo dài |

Thứ tự cột đặc trưng là cố định. Một đặc trưng chỉ bị bỏ khi **cột cảm biến nguồn** không có, ví dụ firmware DO gửi `rain_raw = null`. Đặc trưng `NaN` do thiếu lịch sử vẫn được giữ để mẫu đó bị loại, tránh việc bộ đặc trưng tự thay đổi khi dữ liệu ngắn.

![Hình 5.2](figures/tv3_fig5_2_rain_features.png)

*Hình 5.2: Đặc trưng tính bằng `build_rain_dataset` trên file mẫu `ai_engine/data/sample/sample_weather_data.csv` (dữ liệu tổng hợp). `press_diff_30m` âm dần và `hum_diff_30m` dương khoảng 40 phút trước khi cảm biến báo mưa, đúng tín hiệu mô hình cần học. Khi đang mưa, độ ẩm chạm trần nên `hum_diff_30m` về 0.*

## 5.4. Mô hình phân loại và xử lý mất cân bằng

Mưa là sự kiện hiếm trên lưới 1 phút, nên tập dữ liệu mất cân bằng mạnh. Mô hình gốc là `RandomForestClassifier` (200 cây, `max_depth=5`, `min_samples_leaf=5`, `class_weight="balanced"`). Trọng số lớp giúp cây không bỏ qua lớp mưa. Hệ quả là xác suất thô bị đẩy lên so với tần suất thật, nên **bắt buộc** phải hiệu chuẩn lại (mục 5.5).

Pipeline có các cổng chặn trước khi lưu mô hình:

- Mỗi lớp cần ít nhất 5 mẫu trong tập train và tập calibration, nếu không horizon đó bị bỏ qua.
- Isotonic cần ít nhất 100 mẫu calibration. Nếu thiếu, dùng Platt.
- Mặc định **không triển khai xác suất chưa hiệu chuẩn** (`allow_uncalibrated=False`).
- Dữ liệu ngắn hơn 7 ngày chỉ được ghi là kiểm tra kỹ thuật, không dùng để kết luận chất lượng.
- Mô hình chỉ được lưu khi Brier score trên tập test thấp hơn các phương án đối chiếu (mục 5.6).

```mermaid
flowchart TD
    A["Bản ghi thô của một trạm"] --> B["resample_to_grid<br/>lưới 1 phút, bin (t − Δ, t]"]
    B --> C["extract_rain_features"]
    B --> D["make_future_rain_labels<br/>nhãn (t, t + h], thiếu → NaN"]
    C --> E["chronological_boundaries + assign_split<br/>70 / 15 / 15, purge biên"]
    D --> E
    E -->|train| F{"Mỗi lớp ≥ 5 mẫu?"}
    F -->|không| X["Bỏ horizon này"]
    F -->|có| G["RandomForest<br/>class_weight = balanced"]
    G --> H["Fit calibrator trên tập calibration<br/>Platt, hoặc Isotonic nếu ≥ 100 mẫu"]
    H --> I["Đánh giá trên test<br/>Brier, BSS, ROC-AUC, PR-AUC, reliability"]
    I --> J{"Thắng phương án đối chiếu?"}
    J -->|có| K["Lưu CalibratedRainModel"]
    J -->|không| X
```

*Sơ đồ 5.2: Quy trình huấn luyện cho mỗi horizon trong `train_rain.py`.*

## 5.5. Hiệu chuẩn xác suất

Calibrator được fit trên **tập calibration riêng**, nằm sau tập train về thời gian. Không dùng `CalibratedClassifierCV` vì cross-validation mặc định trộn quá khứ với tương lai, còn `cv="prefit"` / `FrozenEstimator` thay đổi theo phiên bản scikit-learn.

- **Platt scaling (sigmoid):** `P_cal = σ(a · logit(p_raw) + b)`, fit bằng hồi quy logistic trên logit của xác suất thô. Chỉ có 2 tham số nên ổn định khi ít mẫu.
- **Isotonic regression:** ánh xạ đơn điệu không tham số, giới hạn trong `[0, 1]`. Linh hoạt hơn nhưng cần nhiều mẫu, dễ quá khớp khi tập calibration nhỏ.

`CalibratedRainModel` gói mô hình gốc và calibrator, có giao diện `predict_proba` giống scikit-learn để Inference Engine dùng được ngay. Lớp này **từ chối dự đoán** (ném `ValueError`) khi thiếu cột hoặc đặc trưng có `NaN`, thay vì âm thầm suy luận trên dữ liệu không đủ lịch sử.

## 5.6. Phương pháp đánh giá

| Chỉ số | Công thức / cách tính | Đánh giá điều gì |
|---|---|---|
| Brier score | `BS = mean((p − y)²)` | Độ chính xác của xác suất (càng thấp càng tốt) |
| Brier Skill Score | `BSS = 1 − BS / BS_ref` | Mức cải thiện so với phương án đối chiếu (> 0 là tốt hơn) |
| ROC-AUC | `roc_auc_score` | Khả năng xếp hạng mẫu mưa trên mẫu khô |
| PR-AUC | `average_precision_score` | Như trên nhưng nhạy với lớp hiếm |
| Reliability diagram | 10 bin đều trên `[0, 1]`, giữ cả bin rỗng | Xác suất dự báo so với tần suất quan sát |

Phương án đối chiếu:

- **Climatology:** luôn dự báo tỷ lệ mưa của tập train.
- **Persistence:** dự báo 1 nếu đang mưa tại `t`, ngược lại 0.
- **Climatology khi đang khô:** chỉ xét các mốc chưa mưa, để kiểm tra mô hình có báo được **lúc bắt đầu mưa** hay chỉ lặp lại "đang mưa thì còn mưa".

ROC-AUC và PR-AUC chỉ được tính khi tập đánh giá có đủ hai lớp. Nếu chỉ có một lớp, báo cáo ghi rõ lý do thay vì trả số.

## 5.7. Mô hình đang triển khai

Trạm thật mới chạy từ đầu tháng 11/2026 và chưa đủ số trận mưa để huấn luyện tại chỗ. Vì vậy mô hình triển khai được huấn luyện trên **dữ liệu quan trắc công khai**, dùng lại các module `features.make_future_rain_labels`, `evaluation.assign_split`, `evaluation.probabilistic_metrics` và `calibration.SigmoidCalibrator` của mục 5.2–5.6. Phần huấn luyện trên dữ liệu công khai do TV1 thực hiện (PR #27, commit `aefde88`).

| Horizon | Artifact | Dữ liệu huấn luyện | Đầu vào lúc chạy | Tách tập | Điều kiện lưu mô hình |
|---|---|---|---|---|---|
| +10 phút | `station_short_forecast.joblib` | NEA Singapore: mưa mỗi 5 phút, nhiệt độ và độ ẩm mỗi phút, ngày 15 hằng tháng 2022–2023 | Nhiệt độ, độ ẩm và thay đổi trong 5/10/30 phút | Train 2022; calibration 01–06/2023; test 07–12/2023 trên 3 trạm giữ riêng (S24, S104, S107) | Brier thấp hơn climatology, và thấp hơn climatology khi đang khô |
| +30, +60 phút | `station_input_forecast.joblib` | METAR Tân Sơn Nhất (VVTS) từ IEM: 2025 để train/calibration, 01–10/2026 để test | Nhiệt độ, độ ẩm, áp suất của trạm, thay đổi 30/60 phút, giờ địa phương (sin/cos) | Theo thời gian, có loại mẫu biên | Brier thấp hơn climatology |

Cả ba mô hình mưa đều là `RandomForestClassifier` kèm Platt scaling. Nhãn mưa của VVTS là "có mưa trong một hoặc hai bản tin tiếp theo" (bản tin 30 phút/lần).

Khi chạy ở chế độ `FORECAST_ENGINE_MODE=station_inputs`, mỗi lần gọi `/forecast` đi theo luồng sau:

```mermaid
flowchart TD
    A["Số đo PostgreSQL của trạm được yêu cầu"] --> B{"Mẫu mới nhất còn mới?"}
    B -->|không| Z["Bỏ qua dự báo"]
    B -->|có| C["Trung vị 5 phút tại từng mốc đầu vào"]
    C --> D{"Đủ lịch sử cho horizon?"}
    D -->|"+10 phút: cần 30 phút"| E["station_short_forecast<br/>RF + Platt"]
    D -->|"+30, +60 phút: cần 60 phút"| F["station_input_forecast<br/>RF + Platt"]
    D -->|thiếu| G["Nhiệt độ giữ số đo mới nhất,<br/>xác suất mưa = chưa có"]
    E --> H["Xác suất mưa đã hiệu chuẩn"]
    F --> H
    H --> I{"max xác suất ≥ ngưỡng?"}
    I -->|có, hết cooldown| J["MQTT cảnh báo: còi, LED"]
    I -->|không| K["Chỉ cập nhật màu LED, OLED"]
```

*Sơ đồ 5.3: Luồng suy luận dự báo mưa tại backend.*

Kết quả kiểm định:

| Horizon | Số mẫu test | Số mẫu mưa | Brier mô hình | Brier climatology | BSS | ROC-AUC | PR-AUC |
|---|---|---|---|---|---|---|---|
| +10 phút (NEA, trạm giữ riêng) | 5.022 | 158 | 0,0286 | 0,0306 | 0,065 | 0,743 | 0,192 |
| +30 phút (VVTS) | 14.337 | 1.102 | 0,0533 | 0,0710 | 0,249 | 0,862 | 0,472 |
| +60 phút (VVTS) | 14.309 | 1.477 | 0,0709 | 0,0926 | 0,235 | 0,850 | 0,485 |

*Bảng 5.1: Kết quả kiểm định các mô hình mưa đang triển khai. BSS tính so với climatology.*

So sánh với các phương án đối chiếu khác:

| Horizon | Brier persistence | Brier mô hình khi đang khô | Brier climatology khi đang khô | MAE nhiệt độ mô hình (°C) | MAE nhiệt độ giữ nguyên (°C) |
|---|---|---|---|---|---|
| +10 phút (NEA) | không tính | 0,0278 (4.939 mẫu) | 0,0293 | 0,156 | 0,160 |
| +30 phút (VVTS) | 0,0503 | 0,0301 (13.236 mẫu) | 0,0265 | 0,428 | 0,434 |
| +60 phút (VVTS) | 0,0678 | 0,0499 (13.198 mẫu) | 0,0481 | 0,568 | 0,731 |

*Bảng 5.2: So sánh với persistence, với climatology khi đang khô, và sai số nhiệt độ.*

Nhận xét:

- Cả ba mô hình đều có Brier thấp hơn climatology (BSS > 0) nên đạt điều kiện lưu. Mô hình +10 phút chỉ hơn climatology một chút (BSS 0,065), vì mưa chỉ chiếm khoảng 3% số mẫu test.
- Mô hình +10 phút vẫn hơn climatology khi chỉ xét các mốc đang khô, tức là có báo được một phần lúc bắt đầu mưa.
- Mô hình +30/+60 phút có ROC-AUC cao hơn persistence (0,862 so với 0,823 và 0,850 so với 0,762), nhưng Brier cao hơn persistence. Persistence ở đây dùng mã mưa hiện tại trong bản tin METAR, là thông tin trạm IoT không gửi lên. Khi chỉ xét các mốc đang khô, mô hình lại kém climatology. Phần lớn kỹ năng của mô hình đến từ việc nhận ra trời **đang** mưa qua độ ẩm, chưa báo trước được lúc bắt đầu mưa.
- Để so sánh, biến thể dùng toàn bộ bản tin METAR (`vvts_forecast.joblib`, có mã mưa hiện tại và QNH) đạt Brier 0,0400 ở +30 phút và 0,0568 ở +60 phút, tốt hơn cả persistence lẫn climatology khi đang khô. Biến thể này không chạy được tại trạm vì trạm không có các đầu vào đó.

Số liệu được chạy lại ngày 08/12/2026 theo lệnh trong [`ai_engine/README.md`](../../ai_engine/README.md), không ghi đè artifact. Mô hình huấn luyện lại cho xác suất trùng khớp với artifact đang triển khai (sai khác 0 trên 200 mẫu thử), nên số liệu trên đúng là của mô hình đang chạy. Dữ liệu là quan trắc công khai, tải về `ai_engine/data/raw/` (gitignore).

Cần nêu rõ trong báo cáo: số liệu trên đo trên NEA và VVTS. Chất lượng tại trạm IoT được đo **tiến cứu** (prospective): backend lưu mỗi dự báo theo ô 5 phút, khi tới mốc thì so với số đo thật của trạm (`GET /api/weather/forecast/evaluation`), có thể loại các khoảng người vận hành thử cảm biến (thổi hơi, làm ướt tấm dò). Kết quả tiến cứu tại trạm: **[cần bổ sung khi trạm chạy lại đủ ngày]**.

## 5.8. Phát hiện dị thường và trôi cảm biến

`SensorAnomalyDetector` kiểm tra ba nhóm lỗi. Mọi cửa sổ đều tính theo **thời gian** (cột `timestamp`), không theo số dòng, vì chu kỳ gửi thay đổi và có thể mất mẫu. Cửa sổ chỉ hợp lệ khi dữ liệu phủ ít nhất 90% chiều dài.

| Loại lỗi | Mã | Quy tắc | Ngưỡng mặc định |
|---|---|---|---|
| Thiếu giá trị | `MISSING_VALUE` | Trường rỗng, không phải số hoặc `NaN` | |
| Ngoài dải vật lý | `OUT_OF_RANGE` | Vượt giới hạn hợp lý tại Việt Nam | T: 5–55 °C; RH: 10–100 %; P: 950–1050 hPa |
| Đột biến | `SPIKE` | Tốc độ thay đổi so với bản ghi trước vượt ngưỡng. Mẫu số tối thiểu 1 phút để nhiễu ở chu kỳ 5–10 s không thành spike giả. Khoảng cách > 10 phút được coi là mất dữ liệu, không xét spike | 3 °C/phút; 10 %/phút; 4 hPa/phút |
| Giá trị kẹt | `FROZEN_VALUE` | `max − min ≤ 0` trong 30 phút, ít nhất 10 mẫu (treo I2C, đọc lại buffer cũ). Bỏ qua độ ẩm ≥ 99% vì bão hòa khi mưa/sương có thể đứng yên hợp lệ | 30 phút |
| Tấm dò mưa đọng nước | `WATER_STAGNATION_DRIFT` | Báo ướt liên tục 6 giờ trong khi độ ẩm trung bình ≤ 65% và áp suất không giảm quá 0,5 hPa | 360 phút |

Trạng thái tổng hợp:

- `FAULT`: bản ghi mới nhất có lỗi (thiếu, ngoài dải, hoặc đột biến so với bản ghi liền trước). Bản ghi này không nên đưa vào mô hình.
- `WARNING`: bản ghi mới nhất hợp lệ nhưng cửa sổ có giá trị kẹt hoặc tấm dò đọng nước. Dữ liệu đáng ngờ nhưng vẫn đọc được.
- `OK`: không có dị thường.
- `UNKNOWN`: không có dữ liệu.

**Tích hợp vào backend.** `GET /api/weather/sensor-health` lấy lịch sử của trạm trong cửa sổ (mặc định 360 phút) và gọi `SensorAnomalyDetector.analyze`. Trước khi phân tích, backend kiểm tra bản ghi mới nhất: nếu cũ hơn `ALERT_MAX_DATA_AGE_SECONDS` (mặc định 120 s) thì trả `UNKNOWN` với `reason = "stale_data"`. Việc này xử lý trường hợp trạm mất nguồn hoàn toàn mà vẫn hiển thị trạng thái của bản ghi cũ. Bộ phân tích bật bằng `ANALYTICS_ENGINE_MODE=auto` (mặc định `disabled`). Nếu module lỗi hoặc không import được, API trả `analytics_unavailable` / `analytics_failed` thay vì làm sập endpoint.

```mermaid
flowchart TD
    A["GET /sensor-health?device_id=…"] --> B{"Có bản ghi trong cửa sổ?"}
    B -->|không| U1["UNKNOWN · no_data"]
    B -->|có| C{"Bản ghi mới nhất cũ hơn 120 s?"}
    C -->|có| U2["UNKNOWN · stale_data"]
    C -->|không| D{"ANALYTICS_ENGINE_MODE"}
    D -->|disabled| U3["UNKNOWN · analytics_not_integrated"]
    D -->|auto| E["SensorAnomalyDetector.analyze"]
    E --> F{"Bản ghi mới nhất hợp lệ?<br/>(không thiếu, không ngoài dải, không spike)"}
    F -->|không| FA["FAULT"]
    F -->|có| G{"Giá trị kẹt 30 phút<br/>hoặc đọng nước 6 giờ?"}
    G -->|có| WA["WARNING"]
    G -->|không| OK["OK"]
```

*Sơ đồ 5.4: Cách backend và bộ phát hiện quyết định trạng thái sức khỏe cảm biến.*

![Hình 5.3](figures/tv3_fig5_3_anomaly_scenarios.png)

*Hình 5.3: Kết quả `SensorAnomalyDetector.analyze` trên 4 chuỗi tổng hợp. Trường hợp mưa thật (dưới phải) không bị báo nhầm là đọng nước vì độ ẩm cao và áp suất giảm.*

## 5.9. Kiểm thử chịu lỗi cảm biến (phần TV3 của SYS-02)

Bộ giả lập `integration_tests/simulate_iot_device.py` được mở rộng thêm `--scenario`, `--device-id`, `--backfill-minutes`, `--count`. Script `integration_tests/test_fault_tolerance.py` chạy 6 kịch bản qua toàn chuỗi MQTT → Ingestion Worker → PostgreSQL → `/sensor-health`, mỗi kịch bản dùng một mã trạm riêng.

Kết quả chạy ngày 02/11/2026 (dữ liệu tổng hợp từ simulator, không phải đo phần cứng thật):

| Kịch bản | Dữ liệu đưa vào | Kỳ vọng | Kết quả | Đạt | Thời gian phát hiện |
|---|---|---|---|---|---|
| normal | 40 phút bình thường | OK | OK, không dị thường | Đạt | 3,61 s |
| spike | 10 phút bình thường, rồi 62 °C / 880 hPa | FAULT, OUT_OF_RANGE | FAULT: OUT_OF_RANGE, SPIKE | Đạt | 0,41 s |
| frozen | 35 phút cảm biến giữ nguyên giá trị | WARNING, FROZEN_VALUE | WARNING: kẹt nhiệt độ, độ ẩm, áp suất | Đạt | 1,31 s |
| stuck-wet | 370 phút báo mưa, độ ẩm khô | WARNING, đọng nước | WARNING: WATER_STAGNATION_DRIFT | Đạt | 15,62 s |
| unplugged | 5 phút bình thường, rồi cảm biến trả `null` | FAULT | FAULT: OUT_OF_RANGE, SPIKE | Đạt | 0,23 s |
| offline | 30 phút bình thường, ngừng gửi từ 20 phút trước | Không báo OK | FAULT: STALE_DATA | Đạt | 1,12 s |

Ghi chú: PR #22 chứa bộ kiểm thử này đã được đóng mà không merge. Trên `develop` hiện tại, kịch bản offline được backend xử lý theo cách riêng (`UNKNOWN` / `stale_data`, mục 5.8). Khi đưa bộ kiểm thử vào `develop`, cần đổi kỳ vọng của kịch bản offline cho khớp.

## 5.10. Đối chuẩn với nguồn khí tượng tham chiếu

**Thu thập.** `openweather_benchmark/crawler.py` lấy dữ liệu tại cùng tọa độ trạm từ:

- Open-Meteo lịch sử theo giờ (`open-meteo`),
- Open-Meteo 15 phút gần nhất (`open-meteo-15min`, chế độ `--loop-recent-15min`, dùng cho biểu đồ trực tiếp),
- OpenWeatherMap hiện tại (`openweather`, cần API key).

Dữ liệu ghi vào bảng `reference_weather` (migration `002`).

```mermaid
flowchart LR
    OM["Open-Meteo API"] --> CR["crawler.py<br/>--loop-recent-15min"]
    OW["OpenWeatherMap API"] --> CR
    CR --> REF[("reference_weather")]
    DB[("weather_measurements")] --> AL["align_series<br/>±5 phút, ≥ 3 mẫu IoT"]
    REF --> AL
    AL --> BA["bias_analysis.build_report<br/>MBE, MAE, RMSE, r, theo giờ"]
    BA --> API["GET /benchmark"]
    API --> DASH["Dashboard: biểu đồ Quan trắc,<br/>thẻ Đối chuẩn nhiệt độ"]
```

*Sơ đồ 5.5: Luồng đối chuẩn với nguồn tham chiếu.*

**Ghép chuỗi.** `alignment.align_series` lấy từng mốc tham chiếu, gom các mẫu IoT trong `±5` phút, cần ít nhất 3 mẫu IoT. Phần này chỉ là tính toán thuần (không cần `requests`) nên backend import được mà không kéo theo crawler.

**Chỉ số.** Sai số tính là IoT − tham chiếu:

| Chỉ số | Ý nghĩa |
|---|---|
| MBE | Lệch hệ thống (dương là trạm đo cao hơn) |
| MAE, RMSE | Độ lớn sai số |
| Độ lệch chuẩn sai số | Phần sai số ngẫu nhiên sau khi bỏ lệch hệ thống |
| Pearson r, hồi quy tuyến tính | Mức độ trạm theo kịp biến động của tham chiếu |
| MBE theo giờ trong ngày | Lệch do bức xạ mặt trời (hộp trạm nóng lên ban ngày) |

`GET /api/weather/benchmark` trả bảng này cho Dashboard.

**Lưu ý khi diễn giải.**

- Open-Meteo là dữ liệu mô hình độ phân giải vài km, không phải phép đo tại chỗ. Sai lệch gồm cả sai số của trạm lẫn của mô hình.
- Áp suất trạm là áp suất tại chỗ (BMP280), được so với `surface_pressure`. Độ lệch cố định có thể do chênh độ cao.
- Lần chạy thử ngày 16/10/2026 dùng chuỗi IoT mẫu (`ai_engine/data/sample/sample_weather_data.csv`, dữ liệu tổng hợp) nên chỉ xác nhận pipeline chạy được, **không** phản ánh chất lượng cảm biến.

Kết quả đối chuẩn trạm thật: **[cần bổ sung]** (chạy `bias_analysis.py` trên khoảng thời gian trạm hoạt động liên tục, tối thiểu 3 ngày; hình lưu tại `docs/reports/figures/`).

## 5.11. Hạn chế

1. Chưa có kết quả kiểm định mô hình mưa trên chính trạm IoT. Mô hình huấn luyện trên dữ liệu Singapore và sân bay Tân Sơn Nhất, nên có độ lệch miền dữ liệu (DHT11 có độ phân giải 1 %RH và 1 °C, khác thiết bị chuẩn).
2. Với mô hình +30/+60 phút dùng đầu vào trạm, điều kiện lưu chỉ so với climatology. Mục 5.7 cho thấy mô hình này kém persistence về Brier và kém climatology khi trời đang khô, tức là chưa báo trước được lúc bắt đầu mưa. Hướng cải thiện là thêm tín hiệu mưa hiện tại từ tấm dò mưa của trạm làm đầu vào.
3. Bộ phát hiện giá trị kẹt dùng dung sai 0. DHT11 trả số nguyên và firmware có lọc trung bình trượt, nên độ ẩm hoặc nhiệt độ có thể đứng yên hợp lệ 30 phút vào ban đêm. Cần kiểm tra tỷ lệ cảnh báo giả trên dữ liệu trạm thật và tăng `frozen_window_minutes` nếu cần.
4. Firmware hiện dùng ngõ ra DO của tấm dò mưa (`rain_raw = null`), nên các đặc trưng `rain_raw*` không dùng được.
5. Các ngưỡng anomaly được chọn theo hiểu biết vật lý, chưa được tinh chỉnh trên dữ liệu thật.

---

# CHƯƠNG 6. GIAO DIỆN GIÁM SÁT SCADA

## 6.1. Mục tiêu

Dashboard (`dashboard/`) là trang web tĩnh, chạy được bằng `python -m http.server`. Yêu cầu:

1. Hiển thị số đo thời gian thực qua WebSocket, không cần tải lại trang.
2. Vẽ chuỗi IoT cùng chuỗi tham chiếu Open-Meteo.
3. Hiển thị dự báo +10/+30/+60 phút kèm xác suất mưa và trạng thái sẵn sàng của từng mốc.
4. Hiển thị sức khỏe cảm biến từ mục 5.8.
5. Điều khiển 2 chiều: chỉnh ngưỡng cảnh báo mưa và gửi về backend.

## 6.2. Kiến trúc

| Thành phần | Công nghệ |
|---|---|
| Giao diện | HTML5, Tailwind CSS (CDN), `css/style.css` |
| Biểu đồ | ApexCharts 3.54 (CDN) |
| Logic | JavaScript thuần (`js/app.js`), không framework, không bước build |
| Kiểm thử | `js/app.test.cjs` chạy bằng Node, không cần thư viện thêm |

Trang có ba màn hình, mỗi màn hình có đường dẫn riêng. Tham số `api` và `device` được giữ khi chuyển màn hình:

| Màn hình | Đường dẫn | Nội dung |
|---|---|---|
| Dự báo | `/?view=forecast` | Thời tiết hiện tại, dự báo 3 mốc, xác suất mưa, cảnh báo, form ngưỡng, đánh giá dự báo 7 ngày |
| Quan trắc | `/?view=observations` | Biểu đồ 2 giờ gần nhất: IoT so với Open-Meteo 15 phút |
| Trạm | `/?view=station` | Sức khỏe từng linh kiện, đối chuẩn, lịch sử mưa 7 ngày |

`app.js` chia ba tầng theo `CONTRIBUTING.md` mục 3.3: tầng mạng (`apiGet`, `connectWebSocket`), tầng trạng thái (đối tượng `state`, `CONFIG`) và tầng hiển thị (các hàm `render*`). Mỗi màn hình chỉ khởi tạo phần nó cần.

```mermaid
flowchart LR
    subgraph BE["Backend FastAPI"]
        WS["/ws/weather/live"]
        R1["/current · /history"]
        R2["/forecast · /forecast/evaluation"]
        R3["/sensor-health · /benchmark · /rain-history"]
        R4["/alerts/threshold"]
    end
    subgraph NET["Tầng mạng"]
        C1["connectWebSocket<br/>backoff 1 → 30 s"]
        C2["apiGet / fetch"]
    end
    subgraph ST["Tầng trạng thái"]
        S1["state: số đo, dự báo,<br/>ngưỡng, wsStatus"]
    end
    subgraph UI["Tầng hiển thị"]
        V1["Dự báo"]
        V2["Quan trắc"]
        V3["Trạm"]
    end
    WS --> C1
    R1 --> C2
    R2 --> C2
    R3 --> C2
    C2 <--> R4
    C1 --> S1
    C2 --> S1
    S1 --> V1
    S1 --> V2
    S1 --> V3
```

*Sơ đồ 6.1: Ba tầng của `app.js` và các endpoint backend mà Dashboard dùng.*

## 6.3. Luồng dữ liệu thời gian thực

```text
Backend  ──WebSocket /ws/weather/live──►  addPoint()  ──► gom điểm, vẽ lại tối đa 1 lần/giây
         ──REST (định kỳ)────────────────►  fetchForecast()      15 s
                                            fetchSensorHealth()  30 s
                                            fetchRainHistory()   15 s
                                            fetchBenchmark()     10 phút
```

- **Tự kết nối lại:** khi WebSocket đóng, client thử lại với thời gian chờ tăng gấp đôi, tối đa 30 s. `onerror` luôn kèm `onclose` nên chỉ đặt lịch kết nối lại trong `onclose`, tránh mở hai kết nối. Kết nối treo quá 8 s bị hủy.
- **Phát hiện dữ liệu cũ:** nếu 30 s không có bản tin mới, giao diện báo "mất dữ liệu trực tiếp" thay vì giữ số cũ như đang cập nhật.

```mermaid
stateDiagram-v2
    [*] --> connecting
    connecting --> live: onopen
    connecting --> reconnecting: quá 8 s / onclose
    live --> silent: 30 s không có bản tin
    silent --> live: có bản tin mới
    live --> reconnecting: onclose
    reconnecting --> connecting: chờ 1, 2, 4 … tối đa 30 s
```

*Sơ đồ 6.2: Trạng thái kết nối WebSocket của Dashboard.*
- **Không dùng dữ liệu giả** khi chạy thật. Khi chưa có điểm tham chiếu hoặc endpoint chưa có, giao diện ghi rõ trạng thái.

## 6.4. Màn hình Dự báo

- Mỗi mốc +10/+30/+60 phút hiển thị nhiệt độ dự báo, xác suất mưa và nguồn (`station`, `persistence`, ...). Khi mốc chưa có kết quả, giao diện nêu lý do thay vì hiện số 0: đã có bao nhiêu/cần bao nhiêu phút số đo liên tục, đang chờ số đo mới, hoặc mô hình chưa sẵn sàng.
- Thanh xác suất mưa đổi màu theo ngưỡng đang áp dụng. Mốc không có xác suất từ mô hình không kích cảnh báo.
- Mục **Đánh giá dự báo tại trạm** gọi `GET /forecast/evaluation`: với mỗi mốc, MAE nhiệt độ so với phương án giữ nguyên số đo; với mưa, số lần báo đúng, báo nhầm, bỏ sót; số dự báo đã lưu, đang chờ tới mốc và bị loại vì trùng khoảng thử. Người vận hành nhập khoảng giờ Việt Nam đã thử cảm biến, gửi `POST /forecast/evaluation/test-periods` để loại khỏi thống kê.

![Hình 6.1](figures/tv3_dashboard_forecast.png)

*Hình 6.1: Màn hình Dự báo. Ba mốc có nguồn "Mô hình", xác suất mưa lớn nhất 18% dưới ngưỡng 70% nên không cảnh báo. Ảnh chụp 07/12/2026 với trạm giả lập `demo-tv3` (backend chế độ `station_inputs`), không phải dữ liệu trạm thật.*

## 6.5. Màn hình Quan trắc

Biểu đồ ApexCharts vẽ nhiệt độ, độ ẩm, áp suất của trạm trong 2 giờ gần nhất cùng đường Open-Meteo 15 phút. Có thể kéo, thu phóng trong khoảng tối thiểu 30 s. Lịch sử được tải một lần qua `GET /history` (tối đa 1000 bản ghi), sau đó nối thêm điểm từ WebSocket.

![Hình 6.2](figures/tv3_dashboard_observations.png)

*Hình 6.2: Màn hình Quan trắc. Đường xanh là trạm giả lập `demo-tv3`, đường cam là điểm Open-Meteo 15 phút thật tại tọa độ trạm, lấy ngày 07/12/2026.*

## 6.6. Màn hình Trạm

- **Sức khỏe linh kiện:** chỉ liệt kê linh kiện có dữ liệu để kiểm chứng (ESP8266, BMP280, DHT11, tấm dò mưa). Mã dị thường (`SPIKE`, `FROZEN_VALUE`, ...) được dịch sang tiếng Việt. OLED, relay, còi, LED không có kênh phản hồi nên không xuất hiện.
- **Đối chuẩn:** độ lệch nhiệt độ IoT − Open-Meteo tại mốc tham chiếu mới nhất (`latest_bias` từ `/benchmark`). Bảng đầy đủ MBE/MAE/RMSE có trong JSON trả về nhưng chưa được hiển thị.
- **Lịch sử mưa:** các trận mưa trong 7 ngày.

![Hình 6.3](figures/tv3_dashboard_station.png)

*Hình 6.3: Màn hình Trạm khi dữ liệu bình thường (trạm giả lập `demo-tv3`).*

![Hình 6.4](figures/tv3_dashboard_station_fault.png)

*Hình 6.4: Màn hình Trạm khi trạm giả lập `demo-fault` gửi 62 °C / 880 hPa. `/sensor-health` trả `FAULT` với `OUT_OF_RANGE` và `SPIKE`, DHT11 và BMP280 chuyển sang "Lỗi số đo".*

## 6.7. Điều khiển 2 chiều

1. Khi mở trang, Dashboard gọi `GET /alerts/threshold` để lấy ngưỡng đang áp dụng.
2. Người dùng chỉnh ngưỡng trong khoảng 40–95% và bấm lưu. Dashboard gửi `POST /alerts/threshold` với `{"threshold": 0.6}`.
3. Backend lưu vào bảng `system_config`. Endpoint `/forecast` và `GET /alerts/threshold` cùng đọc ngưỡng qua `resolve_rain_threshold(db)`: lấy từ DB, nếu không có hoặc không hợp lệ thì dùng `RAIN_ALERT_THRESHOLD` trong cấu hình.
4. Khi xác suất mưa lớn nhất trong các mốc có mô hình đạt ngưỡng, backend gửi lệnh MQTT xuống trạm (còi, LED) với thời gian chờ giữa hai lần cảnh báo.

```mermaid
sequenceDiagram
    actor U as Người dùng
    participant D as Dashboard
    participant A as FastAPI
    participant DB as system_config
    participant E as ESP8266
    D->>A: GET /alerts/threshold
    A->>DB: resolve_rain_threshold
    A-->>D: 0.70
    U->>D: Kéo thanh ngưỡng về 60%, bấm Lưu
    D->>A: POST /alerts/threshold {"threshold": 0.6}
    A->>DB: UPDATE rain_alert_threshold
    A-->>D: 200 OK
    loop Mỗi lần tính dự báo
        A->>DB: resolve_rain_threshold
        alt max P(mưa) ≥ 0.6 và hết cooldown
            A->>E: MQTT lệnh cảnh báo (còi, LED)
        end
    end
```

*Sơ đồ 6.3: Điều khiển 2 chiều từ Dashboard xuống trạm.*

## 6.8. Kiểm thử

| Hạng mục | Cách kiểm tra | Kết quả |
|---|---|---|
| Logic trạng thái giao diện | `node dashboard/js/app.test.cjs` | Đạt (chạy lại 07/12/2026) |
| Desktop / mobile, chuyển màn hình, WebSocket tự kết nối lại | Kiểm tra trình duyệt trong PR #29 | Đạt (theo mô tả PR #29) |
| Thời gian từ khi trạm gửi tới khi Dashboard hiển thị | | [cần bổ sung] |
| Hình chụp 3 màn hình | Chrome headless, trạm giả lập | Hình 6.1–6.4 (07/12/2026). Cần chụp lại với trạm thật trước khi nộp |

## 6.9. Hạn chế

1. Tailwind và ApexCharts tải qua CDN, nên Dashboard cần Internet. Muốn demo offline phải tải về thư mục `dashboard/`.
2. `cdn.tailwindcss.com` là bản dành cho phát triển, không khuyến nghị dùng cho môi trường production.
3. Form ngưỡng giới hạn 40–95% ở giao diện, còn API chấp nhận 0–1. Gọi API trực tiếp có thể đặt ngưỡng ngoài khoảng giao diện cho phép.

---

## Phụ lục: Kiểm tra lại số liệu

```bash
cd ai_engine && .venv/Scripts/python.exe -m pytest -q      # 117 passed (07/12/2026)
node dashboard/js/app.test.cjs                             # Dashboard UI state checks passed
```
