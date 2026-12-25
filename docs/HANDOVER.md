# Bàn giao & Chốt đóng băng code (`D-P01`)

Tài liệu này là hồ sơ bàn giao chính thức tại mốc **đóng băng code đầu D11** cho phần tích hợp AI (Gian lận đặt giá & Gợi ý phiên đấu giá) trên repo `online-auction-backend`. Các nhiệm vụ hoàn thiện tài liệu, diễn tập và phát hành của D11–D12 (`D-F01`, `D-R01`, `D-P02`, `D-F02`, `D-R02`, `D-P03`) cập nhật tiếp vào các mục chờ cuối tài liệu.

---

## 1. Mốc đóng băng code (Code Freeze Checkpoint — Đầu D11)

| Hạng mục | Giá trị chốt |
| --- | --- |
| **Nhánh chuẩn** | `main` |
| **Commit baseline đóng băng** | `3f6873e01868659d549c6bb11bccd06e0c29e44d` (merge PR `#107` — `[T-P03]`) |
| **Tag mốc trước đó** | `v0.1.0` (backend ổn định trước AI), `v0.1.1-pre-ai` (`a57b254`), `v0.1.2-pre-mobile` (`1a4a933`) |
| **Thời điểm chốt đầu D11** | `2026-12-25T04:46Z` (`2026-12-25 11:46 GMT+7`) |
| **Đầu vào Must D1–D10** | **35/35 Done** (đã merge vào `main` qua PR `#73` → `#107`) |
| **Blocker chặn đóng băng** | **0** *(lỗi chặn duy nhất `T-P03-001` đã xử lý ở commit `ca7f725`)* |
| **Báo cáo xác nhận nền tảng** | [platform_verification_report.md](../results/platform_verification_report.md) |

### Quy tắc áp dụng từ đầu D11 đến hết D12

- **Đóng băng:** toàn bộ code tính năng (6 service NestJS + `ai-service` + `ai-service/demo`), nguồn hợp đồng (`contracts/openapi/`, `contracts/events/`), generated artifacts (`krakend/krakend.json`, `libs/common/src/contracts/`), migration Prisma/Alembic và cấu hình Docker Compose.
- **Được phép thay đổi:** tài liệu bàn giao/hạn chế (`D-F01`, `D-R01`, `D-P02`), nội dung diễn tập demo (`D-F02`, `D-R02`), kiểm tra chạy lại & gắn tag release (`D-P03`).
- **Hotfix khẩn cấp:** chỉ mở khóa khi có lỗi chặn nghiêm trọng (crash/mất dữ liệu/sai bảo mật/vỡ smoke) và có xác nhận đồng thuận của cả 3 owner (**Thuận**, **Khoa**, **Tuấn**); mọi hotfix phải chạy lại đủ cổng kiểm tra tương ứng và cập nhật [CHANGELOG_AI.md](CHANGELOG_AI.md).

---

## 2. Bảng kiểm toàn bộ 35/35 mục `Must` (D1–D10)

> Đối chiếu trực tiếp với `Task_Plan_AI.xlsx` (`Task_Board`) và lịch sử merge trên `main` (`v0.1.0..3f6873e`). Ngoài 35 mục `Must` dưới đây, `PR #81` (`7d80e7e`, `refactor/auth-service-contract-handlers`) đã căn chỉnh handler của `auth-service` theo hợp đồng.

### 2.1. Platform & Tích hợp — Tuấn (12/12 Done)

| ID | Ngày | Nội dung | PR / Merge commit | Trạng thái | File / Bằng chứng chính |
| --- | :---: | --- | --- | :---: | --- |
| `P01` | D1 | Chốt contract AI và am hiểu nền tảng | PR `#73` (`415a6a8`) | Done | [D01_CONTRACT_DECISIONS.md](D01_CONTRACT_DECISIONS.md) |
| `P02` | D1 | Khung FastAPI và migration runner | PR `#75` (`d95a2e6`) | Done | [ai-service/app/main.py](../ai-service/app/main.py), [ai-service/app/migrate.py](../ai-service/app/migrate.py) |
| `P03` | D2 | Consumer RabbitMQ và Inbox | PR `#79` (`7fc39aa`) | Done | [ai-service/app/messaging/](../ai-service/app/messaging/) |
| `P04` | D3 | Projection và truy xuất REST | PR `#82` (`d748fab`) | Done | [ai-service/app/projections/](../ai-service/app/projections/) |
| `P05` | D4 | Outbox và nguồn hợp đồng `fraud.flagged` | PR `#86` (`4fc9b00`) | Done | [fraud.flagged.v1.json](../contracts/events/fraud.flagged.v1.json), [ai-service/app/messaging/outbox.py](../ai-service/app/messaging/outbox.py) |
| `P06` | D5 | Docker Compose, `ai_db` và KrakenD | PR `#90` (`9b5e5fe`) | Done | [docker-compose.yml](../docker-compose.yml), [ai.json](../contracts/openapi/ai.json), [Dockerfile](../ai-service/Dockerfile) |
| `P07` | D6 | Nhận `FRAUD_ALERT` trong Notification & route Auth nội bộ | PR `#93` (`055c6b5`) | Done | [notification.consumer.ts](../apps/notification-service/src/notification/consumers/notification.consumer.ts), [auth.json](../contracts/openapi/auth.json), [notification.json](../contracts/openapi/notification.json) |
| `P08` | D7 | Trang demo gợi ý và admin (fallback 800 ms) | PR `#98` (`806f798`) | Done | [ai-service/demo/](../ai-service/demo/) |
| `P09` | D8 | Dựng stack tích hợp và chuẩn bị fixtures | PR `#102` (`7c662e1`) | Done | [load_config.json](../ai-service/tests/fixtures/load_config.json), [integration_fixtures.py](../ai-service/tests/integration_fixtures.py), [demo-runbook.md](demo-runbook.md) |
| `T-P01` | D8 | Test duplicate, rollback và DLQ | PR `#104` (`e325841`) | Done | [test_tp01_reliability.py](../ai-service/tests/test_tp01_reliability.py), [test_tp01_reliability_integration.py](../ai-service/tests/test_tp01_reliability_integration.py), [fraud-alert-reliability.spec.ts](../apps/notification-service/src/notification/consumers/fraud-alert-reliability.spec.ts) |
| `T-P02` | D9 | E2E, chịu lỗi và đo p95 | PR `#105` (`e14c93a`, gồm `66c0295`) | Done | [latency.csv](../results/latency.csv), [test_tp02_e2e_integration.py](../ai-service/tests/test_tp02_e2e_integration.py) |
| `T-P03` | D10 | Sửa lỗi và chạy xác nhận nền tảng | PR `#107` (`3f6873e`, sửa `ca7f725`) | Done | [platform_verification_report.md](../results/platform_verification_report.md), [CHANGELOG_AI.md](CHANGELOG_AI.md) |

### 2.2. Gian lận đặt giá (Fraud) — Thuận (13/13 Done)

| ID | Ngày | Nội dung | PR / Merge commit | Trạng thái | File / Bằng chứng chính |
| --- | :---: | --- | --- | :---: | --- |
| `F10` | D1 | Chốt đầu vào gian lận | PR `#73` (`415a6a8`) | Done | [D01_CONTRACT_DECISIONS.md](D01_CONTRACT_DECISIONS.md) |
| `F11` | D1 | Nhận CSV UCI và làm EDA | PR `#77` (`2b3012f`) | Done | [uci_shill_bidding.csv](../data/uci_shill_bidding.csv), [uci_eda.csv](../results/uci_eda.csv) |
| `F12` | D2 | Viết hàm đặc trưng dùng chung | PR `#78` (`28adc66`) | Done | [features.py](../ai-service/app/fraud/features.py) |
| `F13` | D3 | Huấn luyện baseline LR (`E1`) | PR `#83` (`cbcb229`) | Done | [train.py](../ai-service/app/fraud/train.py), [fraud_e1.csv](../results/fraud_e1.csv) |
| `F14` | D3 | Tạo simulator gian lận | PR `#84` (`c83d409`) | Done | [fraud.py](../ai-service/app/simulate/fraud.py) |
| `F15` | D4 | Chấm khi nhận `bid.placed` | PR `#87` (`f4bf3b4`) | Done | [realtime.py](../ai-service/app/fraud/realtime.py) |
| `F16` | D5 | Huấn luyện Random Forest và LightGBM (`E2`, `E3`) | PR `#89` (`a57b254`) | Done | [fraud_e2.csv](../results/fraud_e2.csv), [fraud_e3.csv](../results/fraud_e3.csv), [ai-service/models/](../ai-service/models/) |
| `F17` | D6 | Chấm sau phiên và ghi cảnh báo | PR `#92` (`9e76882`) | Done | [post_auction.py](../ai-service/app/fraud/post_auction.py) |
| `F18` | D7 | API admin duyệt case | PR `#94` (`a4cfd25`) | Done | [routes.py](../ai-service/app/fraud/routes.py) |
| `T-F01` | D8 | Unit test đặc trưng | PR `#96` (`939f7db`) | Done | [test_fraud_features.py](../ai-service/tests/test_fraud_features.py) |
| `T-F02` | D8 | Kiểm tra luật và nhãn admin | PR `#97` (`3635e79`) | Done | [test_fraud.py](../ai-service/tests/test_fraud.py) |
| `T-F03` | D9 | Đối chiếu `E1–E4` trên UCI | PR `#99` (`5501c25`) | Done | [results/tf03/](../results/tf03/), [compare.py](../ai-service/app/fraud/compare.py) |
| `T-F04` | D10 | Chạy `E5` và sửa lỗi gian lận | PR `#100` (`6c99637`) | Done | [fraud_e5.csv](../results/fraud_e5.csv), [fraud_e5_summary.md](../results/fraud_e5_summary.md), [Bug_Log.md](../results/Bug_Log.md) |

### 2.3. Gợi ý phiên đấu giá (Recommendation) — Khoa (10/10 Done)

| ID | Ngày | Nội dung | PR / Merge commit | Trạng thái | File / Bằng chứng chính |
| --- | :---: | --- | --- | :---: | --- |
| `R10` | D1 | Chốt dữ liệu và hợp đồng gợi ý | PR `#73` (`415a6a8`) | Done | [D01_CONTRACT_DECISIONS.md](D01_CONTRACT_DECISIONS.md) |
| `R11` | D2 | Simulator hành vi | PR `#76` (`4c245e6`) | Done | [recommendation.py](../ai-service/app/simulate/recommendation.py) |
| `R12` | D3 | Vector sản phẩm và phiên tương tự | PR `#80` (`6c90dba`) | Done | [content.py](../ai-service/app/recommend/content.py) |
| `R13` | D4 | Thu tương tác và dựng `UserProfile` | PR `#85` (`a0fadd7`) | Done | [interactions.py](../ai-service/app/recommend/interactions.py) |
| `R14` | D5 | Xếp hạng lai và lọc ứng viên | PR `#88` (`3e24ffb`) | Done | [rank.py](../ai-service/app/recommend/rank.py) |
| `R15` | D6 | Cold-start và cache | PR `#91` (`efa460c`) | Done | [fallback.py](../ai-service/app/recommend/fallback.py), [cache.py](../ai-service/app/recommend/cache.py) |
| `R16` | D7 | API gợi ý và nhật ký | PR `#95` (`4b9fd91`) | Done | [routes.py](../ai-service/app/recommend/routes.py) |
| `T-R01` | D8 | Test hồ sơ, lọc và cache | PR `#101` (`4f78afa`) | Done | [test_recommend.py](../ai-service/tests/test_recommend.py) |
| `T-R02` | D9 | Grid search và so baseline với hybrid | PR `#103` (`b01e210`) | Done | [evaluate.py](../ai-service/app/recommend/evaluate.py), [recommendation_metrics.csv](../results/recommendation_metrics.csv) |
| `T-R03` | D10 | Test fallback và sửa lỗi gợi ý | PR `#106` (`1a4a933`) | Done | [test_fallback.py](../ai-service/tests/test_fallback.py), [recommendation_fallback_runs.csv](../results/recommendation_fallback_runs.csv) |

---

## 3. Đối chiếu Test Cases (`TC01–TC14`)

| Test Case | Task | Bằng chứng xác nhận |
| --- | --- | --- |
| `TC01` · Đặc trưng gian lận | `T-F01` | [test_fraud_features.py](../ai-service/tests/test_fraud_features.py) |
| `TC02` · LR, RF, LightGBM và ngưỡng | `T-F03` | [results/tf03/fraud_e1_e2_e3_comparison.csv](../results/tf03/fraud_e1_e2_e3_comparison.csv), [fraud_e4.csv](../results/tf03/fraud_e4.csv), [fraud_e4_shap.csv](../results/tf03/fraud_e4_shap.csv) |
| `TC03` · Simulator gian lận (`E5`) | `T-F04` | [fraud_e5.csv](../results/fraud_e5.csv), [fraud_e5_summary.md](../results/fraud_e5_summary.md), [test_fraud_e5.py](../ai-service/tests/test_fraud_e5.py) |
| `TC04` · Trùng bản tin | `T-P01` | [test_tp01_reliability_integration.py](../ai-service/tests/test_tp01_reliability_integration.py), [fraud-alert-reliability.integration.spec.ts](../apps/notification-service/src/notification/consumers/fraud-alert-reliability.integration.spec.ts) |
| `TC05` · Rollback, retry và DLQ | `T-P01` | [test_tp01_reliability.py](../ai-service/tests/test_tp01_reliability.py), [test_tp01_reliability_integration.py](../ai-service/tests/test_tp01_reliability_integration.py), [fraud-alert-reliability.spec.ts](../apps/notification-service/src/notification/consumers/fraud-alert-reliability.spec.ts) |
| `TC06` · Admin duyệt cảnh báo | `T-P02` | [test_tp02_e2e_integration.py](../ai-service/tests/test_tp02_e2e_integration.py) (`test_e2e_bid_to_fraud_alert_and_admin_review`) |
| `TC07` · Lọc và cache gợi ý | `T-R01` | [test_recommend.py](../ai-service/tests/test_recommend.py), [test_recommend_cache.py](../ai-service/tests/test_recommend_cache.py) |
| `TC08` · Dữ liệu có thời gian và hồ sơ | `T-R01` | [test_recommend.py](../ai-service/tests/test_recommend.py) |
| `TC09` · Baseline và hybrid | `T-R02` | [recommendation_metrics.csv](../results/recommendation_metrics.csv), [test_recommend_evaluate.py](../ai-service/tests/test_recommend_evaluate.py) |
| `TC10` · Fallback cho danh sách | `T-R03` | [test_fallback.py](../ai-service/tests/test_fallback.py), [recommendation_fallback_runs.csv](../results/recommendation_fallback_runs.csv) |
| `TC11` · AI dừng, bid vẫn hoạt động | `T-P02` | [test_tp02_e2e_integration.py](../ai-service/tests/test_tp02_e2e_integration.py) (`test_ai_outage_bidding_fallback_and_recovery`) |
| `TC12` · Độ trễ p95 | `T-P02` | [latency.csv](../results/latency.csv) |
| `TC13` · Hợp đồng và nền tảng | `T-P03` | [platform_verification_report.md](../results/platform_verification_report.md) (`platform:smoke` `12/12`, `platform:e2e` `11/11`, `build:all`, `typecheck`, `lint`, `contracts:check`, `migration-check`) |
| `TC14` · Hai API và demo gợi ý | `T-P02` | [test_tp02_e2e_integration.py](../ai-service/tests/test_tp02_e2e_integration.py) (`test_recommendations_for_me_and_similar_via_gateway`), [ai-service/demo/tests/fallback.test.js](../ai-service/demo/tests/fallback.test.js) |

---

## 4. Hạng mục `Could` đã cắt/hoãn ngoài phạm vi đóng băng

Theo sheet `Rủi ro và cắt giảm` trong `Task_Plan_AI.xlsx`, 6 mục tùy chọn sau được giữ ngoài phạm vi v1 đóng băng:

1. **`F7` · Đồ thị đồng lõa** — giữ đặc trưng lịch sử và simulator cặp đồng lõa.
2. **`R7` · K-Means / Matrix Factorization** — giữ CF cơ bản và xếp hạng lai.
3. **`R8` · Dashboard CTR** — giữ `RecommendationLog` tối thiểu trong `ai_db`.
4. **`F6` · Huấn luyện lại tự động** — chỉ xem xét sau khi có nhãn `ADMIN` và giao dịch xác minh từ Order.
5. **Autoencoder / LSTM** — giữ baseline LR và các mô hình cây (`RF`, `LightGBM`).
6. **Thí nghiệm `E6`** — ưu tiên `E1–E5` và benchmark gợi ý baseline/hybrid.

---

## 5. Blocker & Giới hạn mở tại thời điểm đóng băng

### 5.1. Blocker chặn đóng băng: **0**

- Lỗi chặn duy nhất phát hiện trong `T-P03` là `T-P03-001` (lệch format Ruff ở `ai-service/app/recommend/fallback.py` và `ai-service/tests/test_fraud_e5.py`), đã xử lý ở commit `ca7f725` và merge trong PR `#107`.
- Toàn bộ 6 service NestJS, `contracts:check`, `boundaries`, `db:validate`, `typecheck`, `build:all`, `lint`, `platform:smoke` (`12/12`), `platform:e2e` (`11/11`) và `migration-check` đều đạt theo [platform_verification_report.md](../results/platform_verification_report.md).

### 5.2. Giới hạn mở không chặn (Known Limitations)

1. **Độ trễ `recommendations_for_me` sát ngưỡng D01** ([latency.csv](../results/latency.csv), sau tối ưu `66c0295`):
   - `1,200/1,200` request thành công (`error_rate = 0.000000`) trên stack cô lập `auction-tp02-profile-verify-c60c0c22`.
   - `recommendations_for_me`: `p95 = 504.154 ms` (vượt `4.154 ms` so với mục tiêu `500 ms` trong D01; `passed = false`).
   - `recommendations_similar`: `p95 = 439.704 ms ≤ 500 ms` (`passed = true`).
   - `bid_with_ai_enabled` vs `bid_baseline_ai_disabled`: `p95 = 69.572 ms` vs `66.059 ms` (`+5.3% ≤ 10%`, `passed = true`).
   - Hướng xử lý hậu đóng băng: giữ nguyên số liệu trung thực, có thể tiếp tục tối ưu bước tái xác minh ứng viên REST khi triển khai thực tế (`D-P02`/`D-R01` ghi nhận rõ).
2. **Artifact mô hình RF/LGBM chưa tương thích runtime (`runtime_compatible = false`):**
   - [rf-3e24ffb-f23a8d4e33c2.metadata.json](../ai-service/models/rf-3e24ffb-f23a8d4e33c2.metadata.json) và [lgbm-3e24ffb-fa619d1d6b9f.metadata.json](../ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.metadata.json) khác đơn vị/tính khả dụng ở 5/9 đặc trưng so với runtime v1 (`successive_outbidding = null`).
   - Hệ thống fail-closed và chạy chế độ luật `rules-v1` (tạo `FraudCase` ở tầng `post_auction`). Theo [fraud_e5_summary.md](../results/fraud_e5_summary.md), luật tĩnh bắt tốt `solo_shill` & `colluding_pair` (`recall = 1.0`) nhưng bỏ sót `adaptive_shill` (`recall = 0.0`) và gắn cờ `suspicious_legit` (`FPR = 1.0`). Chi tiết thêm xem [Bug_Log.md](../results/Bug_Log.md).
3. **Tài liệu nguồn bên ngoài chưa bổ sung vào repo:**
   - Hai tài liệu được dẫn tên `DO_AN_THONG_MINH.md` và `BAO_CAO_DO_AN_ONLINE_AUCTION.md` chưa có trong repo theo [ASSUMPTIONS.md](ASSUMPTIONS.md). Bản chốt hợp đồng hiện neo theo [D01_CONTRACT_DECISIONS.md](D01_CONTRACT_DECISIONS.md).
4. **Điều kiện môi trường khi chạy kiểm thử tích hợp:**
   - Trong lượt xác nhận [platform_verification_report.md](../results/platform_verification_report.md), 3 test DB của `ai-service` (`test_fraud_routes_integration.py`, `test_projections_integration.py`, `test_rank_integration.py`) giả định `ai_db` rỗng khi chạy trên volume tái sử dụng; `auction-lifecycle.integration.spec.ts` cần tạm dừng scheduler nền của `auction-service` khi chạy cùng stack; và 1 test `platform:e2e` nhạy cảm với DLQ nếu chạy ngay sau `vnpay.integration.spec.ts` mà chưa dọn message giả lập.
   - Theo [recommendation_fallback_runs.csv](../results/recommendation_fallback_runs.csv), full suite `ai-service` gặp vấn đề tắt `TestClient` ở `tests/test_framework_errors.py` trên Windows nhưng chạy xanh trên Linux Docker (`T-R03` & `T-P03`).
   - 2 test UCI (`test_fraud_eda.py`, `test_fraud_train.py`) được skip khi chạy container không mount `data/uci_shill_bidding.csv`.
5. **Đồng bộ trạng thái trên workbook `Task_Plan_AI.xlsx`:**
   - Một số dòng đã merge trên `main` chưa được cập nhật tay cột `Trạng thái` trong file nhị phân `Task_Plan_AI.xlsx`; tại mốc đóng băng này, lịch sử merge trên `main` (`36369a4` cùng PR `D-P03`) là nguồn chuẩn đối chiếu.
6. **Giới hạn fallback trên UI tĩnh P08 (`D-R02`):**
   - Trong `ai-service/demo/js/app.js`, nhánh fallback đọc `principal.sub`, trong khi `GET /api/auth/me` trả UUID người dùng ở trường `id`. Khi bật checkbox *Mô phỏng AI lỗi / timeout* ngay trên UI, giao diện hiện `fallback (REST)` kèm lý do `missing_user_id` (`0` phiên). Gọi trực tiếp module `ai-service/demo/js/fallback.js` với `principal.id` hoạt động đầy đủ (`for-me` trả 5 phiên, `similar` trả 4 phiên và loại phiên đã bid/nguồn). Giữ nguyên code trong giai đoạn đóng băng và ghi nhận để chỉnh sửa ở bản cập nhật sau `v0.2.0`.

---

## 6. Lộ trình D11–D12 & Khung chờ tổng hợp

| ID | Ngày | Owner | Nhiệm vụ | Trạng thái | Đầu ra chính |
| --- | :---: | --- | --- | :---: | --- |
| `D-F01` | D11 | Thuận | Chốt model card và hạn chế gian lận | Done (`#110`, `e626f0c`) | [LIMITATIONS.md](LIMITATIONS.md); [ai-service/models/](../ai-service/models/) |
| `D-R01` | D11 | Khoa | Ghi phương pháp và giới hạn gợi ý | Done (`#108`, `6affa2e`) | [LIMITATIONS.md](LIMITATIONS.md); mục 6.1 dưới đây |
| `D-P02` | D11 | Tuấn | Bàn giao stack và hướng dẫn chạy tổng hợp | Done (`#111`, `8abb818`) | [README.md](../README.md); [.env.example](../.env.example); mục 6.2 dưới đây |
| `D-F02` | D12 | Thuận | Diễn tập duyệt cảnh báo (`bid → case → duyệt/loại`) | Done (`#113`, `36369a4`) | Mục 6.3 dưới đây |
| `D-R02` | D12 | Khoa | Diễn tập hai khối gợi ý & fallback | Done (`#112`, `93bcb56`) | Mục 6.3 dưới đây |
| `D-P03` | D12 | Tuấn | Chạy lại bản bàn giao trên stack riêng và gắn tag | Done *(PR `D-P03`)* | Mục 6.4 dưới đây; tag `v0.2.0` |

### 6.1. Phương pháp & giới hạn đề xuất (`D-R01` — Khoa)

D-R01 ghi lại hành vi của API gợi ý, cách đánh giá offline và cách kiểm tra lại các kết quả đã công bố. Xem [giới hạn và số đo](LIMITATIONS.md) khi sử dụng các kết quả này.

#### 6.1.1. Luồng gợi ý khi chạy hệ thống

`ai-service` đọc phiên và bid từ projection trong `ai_db`. Tương tác `view` và `watch` đi qua `POST /api/events` với USER access token và `Idempotency-Key`. Tín hiệu `bid` và `won` đến từ sự kiện RabbitMQ. Cả hai API gợi ý qua KrakenD lấy UUID người dùng từ `sub` của JWT.

| Route | Cách xếp hạng và giá trị `source` |
| --- | --- |
| `GET /api/recommendations/for-me?limit=10` | `hybrid` kết hợp nội dung, lọc cộng tác, độ phổ biến, mức cấp bách và độ phù hợp về giá. Khi người dùng chưa có tương tác, `cold_start` dùng độ phổ biến giảm theo thời gian. Người dùng đã có tương tác nhưng thiếu tín hiệu cá nhân hóa hoặc điểm hợp lệ cao nhất dưới `0.15` sẽ nhận `fallback`. |
| `GET /api/auctions/{id}/similar?limit=10` | `content` xếp theo cosine giữa các vector TF-IDF từ tên, mô tả, danh mục và tình trạng sản phẩm. Dùng `fallback` khi không có điểm nội dung đủ ngưỡng `0.15` sau khi xác minh ứng viên. Phiên nguồn được loại khỏi danh sách. |

Fallback phía AI ưu tiên danh mục phù hợp, thời điểm kết thúc sớm và UUID để phân xử hòa điểm. Phiên đủ điều kiện là `ACTIVE` còn hiệu lực hoặc `PENDING` mở trong vòng 24 giờ. AI loại phiên do chính người dùng bán, phiên người dùng đã bid và phiên có lịch sử bid không xác minh được. Trước khi trả kết quả mới hoặc lấy từ cache, AI kiểm tra lại dữ liệu phiên và lịch sử bid qua Auction Service. Cache kết quả tồn tại 60 giây trong từng tiến trình và được tách theo người dùng, route, phiên nguồn và số lượng yêu cầu.

Demo P08 còn có fallback phía client qua REST Auction/Product khi lời gọi AI quá 800 ms, gặp lỗi mạng hoặc lỗi phù hợp để thử lại bằng REST. Phản hồi AI thành công với `items: []` là hợp lệ. Xem [hợp đồng D01](D01_CONTRACT_DECISIONS.md), [README của AI service](../ai-service/README.md) và [hướng dẫn chạy demo](demo-runbook.md).

#### 6.1.2. Phương pháp đánh giá offline

Lượt chạy R11 dùng seed `42`, 28 ngày, 60 người dùng, 12 phiên mỗi ngày và tỷ lệ nhiễu `0.15`. Chia theo thời gian UTC, tính từ đầu ngày trên các khoảng có mốc bắt đầu và loại trừ mốc kết thúc.

| Tập | Từ mốc UTC | Đến trước mốc UTC | Dùng để |
| --- | --- | --- | --- |
| Train | 2026-01-01 | 2026-01-20 | Cung cấp lịch sử ban đầu cho hồ sơ và tín hiệu xếp hạng |
| Validation | 2026-01-20 | 2026-01-24 | Chọn trọng số hybrid |
| Test | 2026-01-24 | 2026-01-29 | Báo cáo sau khi đã chốt trọng số |

Mỗi ngày đánh giá, hệ thống tạo một truy vấn cho mỗi người dùng thuộc tập tương ứng. Tại mốc xếp hạng, chỉ dùng tương tác sớm hơn mốc đó và sản phẩm đã công bố đến mốc đó để fit TF-IDF. Một phiên hợp lệ được tính là liên quan nếu người dùng bid hoặc thắng trong 24 giờ tiếp theo, giới hạn ở cuối tập đang đánh giá. Tương tác của ngày đã qua có thể dùng làm lịch sử cho ngày sau. Báo cáo lấy trung bình theo truy vấn có ít nhất một phiên liên quan hợp lệ, đồng thời ghi số truy vấn không được tính điểm.

| Phương pháp | Cách xếp hạng |
| --- | --- |
| `popularity` | Độ phổ biến từ tương tác, giảm trọng số theo thời gian |
| `content_only` | Cosine giữa vector sản phẩm và vector hồ sơ TF-IDF có giảm trọng số theo thời gian |
| `hybrid` | Tổng có trọng số của năm tín hiệu đã chuẩn hóa |

Ba phương pháp dùng cùng tập ứng viên và dùng UUID khi hòa điểm. Với truy vấn cold-start chưa có lịch sử nhìn thấy được, cả ba dùng độ phổ biến. Đo NDCG và Recall tại `K=5` và `K=10`, theo toàn tập, warm-start và cold-start.

Grid search thử trọng số không âm có tổng bằng 1 theo bước `0.1`, cộng thêm cấu hình runtime mặc định. Chọn theo NDCG@10 trên warm-start validation, sau đó Recall@10 và thứ tự grid cố định nếu hòa. Định nghĩa và kết quả nằm trong [mã evaluator](../ai-service/app/recommend/evaluate.py) và [CSV offline](../results/recommendation_metrics.csv).

| Bộ trọng số | Nội dung | Cộng tác | Phổ biến | Cấp bách | Hợp giá |
| --- | ---: | ---: | ---: | ---: | ---: |
| R16 mặc định khi chạy API | 0.35 | 0.25 | 0.15 | 0.15 | 0.10 |
| Grid search trên validation, seed 42 | 0.10 | 0.00 | 0.00 | 0.90 | 0.00 |

#### 6.1.3. Chạy lại và đối chiếu kết quả

Từ thư mục `ai-service/` trên Windows PowerShell, dùng Python 3.13 với các phụ thuộc trong `requirements.txt`. Dùng thư mục đầu ra mới để lưu riêng lần đo.

```powershell
$runDir = Join-Path $env:TEMP ("auction-dr01-" + [guid]::NewGuid().ToString("N"))
$dataDir = Join-Path $runDir "r11"
$metrics = Join-Path $runDir "recommendation_metrics.csv"
python -m app.simulate.recommendation --seed 42 --start-at 2026-01-01T00:00:00Z --days 28 --users 60 --auctions-per-day 12 --noise-rate 0.15 --output-dir $dataDir
python -m app.recommend.evaluate --data $dataDir --out $metrics
python -m pytest -q -m "not integration" tests/test_recommendation_simulator.py tests/test_recommend_evaluate.py tests/test_fallback.py tests/test_recommend.py
```

Đối chiếu `data_sha256`, trọng số, số truy vấn và các số đo với CSV offline. CSV đã công bố ghi commit `f5f9658`; lượt tái lập ghi commit đang checkout. Với kiểm thử qua gateway, dùng stack Compose và `ai_db` riêng theo [runbook](demo-runbook.md). Hai ca AI từng fail khi dùng chung dữ liệu đã chạy qua trên PostgreSQL mới, nên dùng database kiểm thử riêng cho các ca kiểm tra số bản ghi cố định. Đọc [bằng chứng fallback T-R03](../results/recommendation_fallback_runs.csv), [độ trễ T-P02](../results/latency.csv) và [báo cáo nền tảng T-P03](../results/platform_verification_report.md).

### 6.2. Bàn giao stack, hướng dẫn chạy & tổng hợp phần Thuận và Khoa (`D-P02` — Tuấn)

Mục này hợp nhất hướng dẫn khởi động stack khớp bản khóa (`main` sau PR `#108`/`#109`/`#110`), biến mẫu `.env.example`, danh mục route/event AI, script demo `P08`, và phần bàn giao của **Thuận** (`D-F01`) cùng **Khoa** (`D-R01`).

#### 6.2.1. Tổng hợp phần Gian lận (`D-F01` — Thuận)

Chi tiết đầy đủ nằm tại [LIMITATIONS.md](LIMITATIONS.md) và [ai-service/models/README.md](../ai-service/models/README.md). Các điểm chốt bàn giao:

- **Dữ liệu & split:** UCI Shill Bidding Dataset (`6,321` dòng, `807` phiên, `1,054` bidder, `675` lớp dương = `10.6787%`), dùng 5-fold `GroupKFold` theo `Auction_ID` (`seed=42`), loại bỏ 3 cột ID và nhãn khỏi `X`. Simulator `F14` tách riêng cho `E5` (`5` seed `42..46`, `historyDays=14`, `evalDays=7`).
- **Kết quả chính đã xác minh:**
  - `E1` (LR, UCI): OOF PR-AUC `0.947755`, F1 `0.913547`, threshold `0.5` ([fraud_e1.csv](../results/fraud_e1.csv)).
  - `E2` (RF, UCI): OOF PR-AUC `0.996924`, F1 `0.986567`, threshold artifact `0.58` / T-F03 validation `0.548` ([fraud_e2.csv](../results/fraud_e2.csv), [model card RF](../ai-service/models/rf-3e24ffb-f23a8d4e33c2.model_card.md)).
  - `E3` (LightGBM, UCI): OOF PR-AUC `0.995555`, F1 `0.990335`, threshold artifact `0.964126` / T-F03 validation `0.908021` ([fraud_e3.csv](../results/fraud_e3.csv), [model card LGBM](../ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.model_card.md)).
  - `E4` (`T-F03`): SHAP `RF`/`LGBM` khớp dự đoán mô hình fold, tối đa 3 lý do ([fraud_e4.csv](../results/tf03/fraud_e4.csv), [fraud_e4_shap.csv](../results/tf03/fraud_e4_shap.csv)).
  - `E5` (Simulator, `rules-v1` sau sửa `T-F04-E5-001`): aggregate recall `0.75`, FPR `0.059322`, precision/F1 `0.75`, PR-AUC `0.672945`; bắt `solo_shill` & `colluding_pair` (`recall=1.0`), bỏ sót `adaptive_shill` (`recall=0.0`) và báo nhầm `suspicious_legit` (`FPR=1.0`) ([fraud_e5.csv](../results/fraud_e5.csv), [fraud_e5_summary.md](../results/fraud_e5_summary.md)).
- **Trạng thái runtime & an toàn:** Cả hai artifact `.joblib` (`rf-3e24ffb-f23a8d4e33c2` SHA-256 `5A8A0C18...57AE37`, `lgbm-3e24ffb-fa619d1d6b9f` SHA-256 `F36238E8...465D`) đều **`runtime_compatible=false`** do khác đơn vị/tính khả dụng ở 5/9 đặc trưng (`successive_outbidding=null`). Do đó `ai-service` **fail-closed sang `rules-v1`** (threshold `2/3`, mỗi trọng số `1/3`), tạo `FraudCase` sau `auction.ended`, chỉ hỗ trợ ADMIN duyệt và **không tự khóa tài khoản**.
- **Điều kiện mở model mode:** Cần artifact mới kèm metadata/card có `runtime_compatible=true`, khớp thứ tự 9 đặc trưng runtime, kiểm tra reload sạch từ đường dẫn tin cậy và chạy lại `E5` ở chế độ model (xem [Bug_Log.md](../results/Bug_Log.md)).

#### 6.2.2. Tổng hợp phần Gợi ý (`D-R01` — Khoa)

Đối chiếu với mục `6.1` và [LIMITATIONS.md](LIMITATIONS.md):

- **Đánh giá offline (seed `42`, tập test UTC `24–28/01/2026`, `99/300` truy vấn có phiên liên quan hợp lệ):**
  - `popularity`: NDCG@5 `0.2879`, Recall@5 `0.4495`, NDCG@10 `0.4368`, Recall@10 `0.9141`.
  - `content_only`: NDCG@5 `0.5867`, Recall@5 `0.8990`, NDCG@10 `0.6208`, Recall@10 `1.0000`.
  - `hybrid` (trọng số chọn trên validation: content `0.10`, urgency `0.90`): NDCG@5 `0.5867`, Recall@5 `0.8990`, NDCG@10 `0.6208`, Recall@10 `1.0000` (ngang `content_only` trên lượt chạy này).
  - `cold-start` (`4/6` truy vấn có nhãn): NDCG@10 `0.3546`, Recall@10 `1.0000` (mẫu nhỏ, cả 3 phương pháp đều dùng `popularity`).
- **Fallback biên độ tin cậy (`T-R03`):** Đã kiểm chứng `similar` chuyển sang `fallback` ở `0.149` và giữ `content` ở `0.15` kể cả khi truy vấn lịch sử bid lỗi timeout/503 ([recommendation_fallback_runs.csv](../results/recommendation_fallback_runs.csv)).
- **Độ trễ thực đo qua KrakenD ([latency.csv](../results/latency.csv), sau tối ưu `66c0295`):** `1,200/1,200` request thành công (`error_rate=0.0`); `recommendations_similar` đạt (`p95=439.704 ms ≤ 500 ms`), `bid_with_ai_enabled` đạt (`69.572 ms` vs `66.059 ms`, `+5.3% ≤ 10%`), riêng `recommendations_for_me` ở `504.154 ms` (vượt nhẹ `4.154 ms` so với mục tiêu D01).

#### 6.2.3. Hướng dẫn chạy stack & danh mục route AI khớp bản khóa

1. **Chế độ dev đầy đủ (6 service NestJS + `ai-service` + KrakenD + Postgres/Redis/RabbitMQ):**
   ```bash
   npm ci
   npm run setup:dev
   npm run db:generate -- all
   docker compose up -d --build
   npm run db:seed
   npm run platform:check
   curl -fsS http://localhost:8080/api/ai/health
   curl -fsS http://localhost:8000/readyz
   ```
2. **Chế độ đóng gói runtime-only (không watcher, không source mount, không cổng DB/Redis, không adapter demo):**
   ```bash
   docker compose -f docker-compose.yml up -d --build
   ```
3. **Stack tích hợp cô lập (kiểm thử E2E/smoke/benchmark, tuyệt đối không đụng `.env` hoặc volume dev):**
   - Xem đầy đủ hướng dẫn tại mục 6 của [demo-runbook.md](demo-runbook.md) (`PLATFORM_ENV_FILE=.local/.env.ai-integration`, project `auction-ai-verify`, cổng cô lập `15432/16379/15673/18080/18000`, tắt demo `PLATFORM_DEMO_ENABLED=false` và `AI_CONSUMER_ALLOW_DEMO=false`).
   - Dừng stack bằng `docker compose ... down` (**không dùng `-v`** hay `prisma migrate reset`).
4. **Mẫu môi trường [.env.example](../.env.example):** Không chứa khóa/mật khẩu thật; các biến override luật gian lận (`AI_FRAUD_RULE_*`, `AI_FRAUD_MODEL_THRESHOLD_OVERRIDE`) được comment sẵn để mặc định dùng chính xác `2/3` và `1/3` (tránh lỗi làm tròn `T-F04-E5-001` và lỗi parse `float` từ chuỗi rỗng).
5. **Danh mục route & event AI đã khóa (`contracts/openapi/ai.json`, `auth.json`, `notification.json`, `contracts/events/fraud.flagged.v1.json`):**

| Giao thức / Đường dẫn | Quyền | Ghi chú |
| --- | --- | --- |
| `GET /api/ai/health` | Public | Readiness AI qua KrakenD |
| `POST /api/events` | `USER` | Nhận `view`/`watch` kèm `Idempotency-Key` (`202`, `409`) |
| `GET /api/recommendations/for-me?limit=10` | `USER` | Trả `hybrid \| cold_start \| fallback` |
| `GET /api/auctions/{id}/similar?limit=10` | `USER` | Trả `content \| fallback`; `404`/`503` theo nguồn |
| `GET /api/admin/fraud/cases` | `ADMIN` | Lọc `status`, phân trang `page`/`pageSize` |
| `GET /api/admin/fraud/cases/stats` | `ADMIN` | Đếm `pending`/`confirmed`/`dismissed` |
| `GET /api/admin/fraud/cases/{id}` | `ADMIN` | Chi tiết điểm, đặc trưng, lý do & trạng thái duyệt |
| `PATCH /api/admin/fraud/cases/{id}` | `ADMIN` | Duyệt `CONFIRMED`/`DISMISSED` kèm ghi chú 1–500 ký tự |
| `GET /internal/auth/notification/admin-recipients` | Internal (`INTERNAL_NOTIFICATION_KEY`) | Chỉ trả `{ userIds }` của `ADMIN` đang hoạt động (không qua KrakenD) |
| Event `fraud.flagged` (`v1`, `ai_exchange`) | Broker | `queue.notification.events` tiêu thụ và ghi `FRAUD_ALERT` (`metadata: { caseId }`) |

#### 6.2.4. Script & kịch bản chạy Demo (`P08`)

- **Khởi chạy trang demo tĩnh:**
  ```bash
  # Cách 1 (không cần Python venv trên host)
  python3 -m http.server 3000 --directory ai-service/demo

  # Cách 2 (qua module Python trong ai-service)
  cd ai-service && python3 -m app.demo --port 3000
  ```
- **Truy cập:** `http://localhost:3000` (mật khẩu tài khoản seed xem `SEED_PASSWORD` trong `.env`: `admin@auction.test`, `seller@auction.test`, `bidder@auction.test`, `bidder2@auction.test`).
- **4 luồng trình diễn chuẩn (tham khảo thêm [ai-service/demo/README.md](../ai-service/demo/README.md)):**
  1. **USER — Gợi ý & ghi nhận tương tác:** Đăng nhập `bidder@auction.test`, mở *Dành cho bạn* / *Phiên tương tự*, gửi `view`/`watch` và thử gửi trùng/đổi body cùng `Idempotency-Key` (`202` / `409`).
  2. **USER — Chịu lỗi & fallback 800 ms:** Bật checkbox *Giả lập AI lỗi* (hoặc dừng `ai-service`), xác nhận client vẫn lấy ứng viên hợp lệ từ Auction/Product REST và đặt bid vẫn trả `201`.
  3. **ADMIN — Cảnh báo `FRAUD_ALERT` & duyệt case:** Đăng nhập `admin@auction.test`, xem bảng thống kê, panel thông báo `FRAUD_ALERT`, mở chi tiết case và duyệt `CONFIRMED`/`DISMISSED` (xác nhận không tự khóa tài khoản).
  4. **Lệnh kiểm thử tái lập nhanh:**
     ```bash
     npm run contracts:check && node scripts/platform/boundaries.mjs && npm run typecheck && npm run build:all && npm run lint && npm test
     node --test ai-service/demo/tests/fallback.test.js
     ```

#### 6.2.5. Chỉ mục CSV, model artifacts & báo cáo đã khóa

| Nhóm | File / Đường dẫn | Nội dung |
| --- | --- | --- |
| Xác nhận nền tảng | [platform_verification_report.md](../results/platform_verification_report.md) | Báo cáo `T-P03` (6 service, smoke `12/12`, E2E `11/11`, `migration-check`, AI checks) |
| Hiệu năng p95 | [latency.csv](../results/latency.csv) | 4 kịch bản `seed=42`, `30` warmup + `300` measured @ concurrency `5` |
| Gian lận `E1–E4` (UCI) | [uci_eda.csv](../results/uci_eda.csv), [fraud_e1.csv](../results/fraud_e1.csv), [fraud_e2.csv](../results/fraud_e2.csv), [fraud_e3.csv](../results/fraud_e3.csv), [results/tf03/](../results/tf03/) | EDA, baseline LR, RF, LightGBM, so sánh cùng fold & SHAP |
| Gian lận `E5` (Simulator) | [fraud_e5.csv](../results/fraud_e5.csv), [fraud_e5_before_fix.csv](../results/fraud_e5_before_fix.csv), [fraud_e5_summary.md](../results/fraud_e5_summary.md), [Bug_Log.md](../results/Bug_Log.md) | 4 kịch bản simulator trước/sau sửa `T-F04-E5-001` và giới hạn mở |
| Model artifacts offline | [ai-service/models/README.md](../ai-service/models/README.md), [RF card](../ai-service/models/rf-3e24ffb-f23a8d4e33c2.model_card.md), [LGBM card](../ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.model_card.md) | Artifact `.joblib`, SHA-256, metadata và quy tắc `runtime_compatible` |
| Gợi ý offline & fallback | [recommendation_metrics.csv](../results/recommendation_metrics.csv), [recommendation_fallback_runs.csv](../results/recommendation_fallback_runs.csv) | Benchmark `seed=42` (`popularity`/`content_only`/`hybrid`) và biên fallback `T-R03` |
| Tài liệu bàn giao & thay đổi | [LIMITATIONS.md](LIMITATIONS.md), [CHANGELOG_AI.md](CHANGELOG_AI.md), [demo-runbook.md](demo-runbook.md), [D01_CONTRACT_DECISIONS.md](D01_CONTRACT_DECISIONS.md) | Hạn chế tổng hợp, lịch sử thay đổi, hướng dẫn demo và hợp đồng gốc |

### 6.3. Kịch bản diễn tập Demo D12 (`D-F02` — Thuận & `D-R02` — Khoa)

#### D-F02 — Diễn tập `bid → case → FRAUD_ALERT → Admin duyệt hoặc loại`

**Chuẩn bị và phạm vi.** Lượt diễn tập ngày 25/12/2026 chạy trên Compose project riêng `auction-ai-verify`, env `.local/.env.ai-integration`, commit `93bcb565939583a2a1d90ce9e271466029036c5d`, gateway `http://127.0.0.1:18080`, AI `http://127.0.0.1:18000`. Stack tắt demo (`PLATFORM_DEMO_ENABLED=false`, `AI_CONSUMER_ALLOW_DEMO=false`) và không dùng model artifact; `AI_FRAUD_MODEL_PATH`/`AI_FRAUD_MODEL_CARD_PATH` để trống. Kết quả case ghi `modelVersion=rules-v1`.

`docker compose ... up -d --build` hoàn tất; tất cả migration one-shot thoát mã `0`; `ai-service`, Auth, Product, Auction, Order, Payment, Notification và KrakenD ở trạng thái healthy/ready. `check-stack` xác nhận gateway 7 service ở trạng thái `ready`, `ai_readyz` có `database=ready`, `broker=ready`, `relay=ready`, `bootstrap=ready`, và `demoProbeDisabled=true`.

**Thao tác và kết quả thực tế.** Từ thư mục gốc của repo, kích hoạt môi trường Python 3.13 có các phụ thuộc của `ai-service` rồi chạy ca E2E sau để tái lập nhánh xác nhận.

```powershell
$env:AI_INTEGRATION_STACK_READY='true'
$env:PLATFORM_TEST_PROJECT='auction-ai-verify'
$env:PLATFORM_ENV_FILE='../.local/.env.ai-integration'
Push-Location ai-service
try {
    python -m pytest -m integration `
      tests/test_tp02_e2e_integration.py::test_e2e_bid_to_fraud_alert_and_admin_review -vv
} finally {
    Pop-Location
}
```

Test chạy thật trên stack cô lập và đạt `PASSED` sau **54,47 giây**. Luồng tạo một bidder mới, 5 phiên lịch sử ngắn để đạt đủ hỗ trợ `bidder_tendency`, rồi tạo phiên mục tiêu và đặt 7 bid xen kẽ giữa bidder đáng ngờ và `bidder2@auction.test`. Sau khi phiên mục tiêu kết thúc, test xác nhận case và notification qua REST/RabbitMQ, duyệt case bằng Admin, gọi duyệt lại và thử quyết định xung đột.

| Bước | Mục tiêu / thao tác | Kết quả thực tế quan sát |
| --- | --- | --- |
| 1. Tạo dữ liệu nền | Tạo category, product `READY`, 5 phiên lịch sử và phiên mục tiêu ngắn; bidder đáng ngờ đặt bid trong 5 phiên lịch sử. | 5 phiên lịch sử chuyển `ENDED`; phiên mục tiêu chuyển `ACTIVE` rồi `ENDED`. |
| 2. Đặt bid đáng ngờ | Phiên mục tiêu nhận 7 bid: 4 bid của bidder đáng ngờ, 3 bid của `bidder2@auction.test`; các bid dùng `Idempotency-Key` riêng. | Tất cả 7 request trả `201`; tổng tỷ lệ bid của bidder đáng ngờ là `4/7`. |
| 3. Tạo case | Chờ `auction.ended`, AI chấm hậu phiên bằng `rules-v1`, rồi đọc danh sách case của Admin. | Tạo case `PENDING` cho `auctionId=8562f556-081f-47c9-a62f-a41d7680a911`, `bidderId=6fc710b4-857e-4a7d-a21d-030a3bedac8b`, `caseId=2ec5e156-0295-422d-af29-ac38bd7443cf`. |
| 4. Xem case | Admin gọi detail và stats. | Detail trả `stage=post_auction`, `score=0.666667`, `modelVersion=rules-v1`, `reasons=["high_seller_concentration","high_bidding_ratio"]`; `reviewedBy`, `reviewedAt`, `note` ban đầu là `null`. |
| 5. Admin nhận cảnh báo | Admin gọi `GET /api/notifications` và tìm `FRAUD_ALERT` theo `metadata.caseId`. | Notification `040f4fde-09f3-427b-b837-3bb321be91c5` xuất hiện cho Admin seed, metadata chỉ có `{"caseId":"2ec5e156-0295-422d-af29-ac38bd7443cf"}`. |
| 6. Duyệt case | Admin `PATCH` case sang `CONFIRMED` với ghi chú `T-P02 E2E verified shill bidding`. | Trả `200`, `status=CONFIRMED`, `reviewedBy=10000000-0000-4000-8000-000000000001`, `reviewedAt=2026-12-25T13:36:43.288709Z`, note đúng như đã gửi. |
| 7. Kiểm tra stats | So stats trước/sau duyệt. | Sau duyệt: `pending=0`, `confirmed=1`, `dismissed=0`; test xác nhận pending giảm 1 và confirmed tăng 1. |
| 8. Duyệt lặp / xung đột | Gửi lại chính payload duyệt, rồi đổi sang `DISMISSED` với ghi chú khác. | Duyệt lặp trả `200` và giữ bản ghi cũ; quyết định xung đột trả `409`. |

**Diễn tập loại cảnh báo.** Dùng bidder mới và lặp lại bước 1–5 để tạo một case khác đang `PENDING`. Đăng nhập Admin trên P08, tìm cảnh báo theo `metadata.caseId`, mở chi tiết case, chọn `DISMISSED` và nhập ghi chú. Khi diễn tập qua REST, gọi `PATCH /api/admin/fraud/cases/{id}` bằng Admin access token với body sau.

```json
{"status":"DISMISSED","note":"D-F02 rehearsal DISMISSED"}
```

Đọc lại chi tiết để xác nhận trạng thái và ghi chú đã lưu. Kiểm tra số lượng `pending` giảm 1, `dismissed` tăng 1. Kịch bản loại áp dụng cho case mới. Lần gửi `DISMISSED` ở bước 8 dùng case đã `CONFIRMED` để kiểm tra xung đột.

**Kết quả chạy lại hai nhánh duyệt.** Trên stack cô lập `auction-df02-verify-8c6833f7` tại `dc45a72`, chạy hai biến thể của ca E2E trên với hai bidder và hai case riêng. Cả hai biến thể đạt trong **103,22 giây**.

| Quyết định | Case mới | Kết quả qua KrakenD |
| --- | --- | --- |
| `CONFIRMED` | `e64860fe-1318-4710-b340-ca13144ed388` | Admin `PATCH` trả `200`. Đọc lại thấy `CONFIRMED` và ghi chú `D-F02 rehearsal CONFIRMED`. `pending` giảm từ 1 xuống 0, `confirmed` tăng từ 0 lên 1. |
| `DISMISSED` | `e22c0109-5e1d-4eef-b0c5-c60b773b99ff` | Admin `PATCH` trả `200`. Đọc lại thấy `DISMISSED` và ghi chú `D-F02 rehearsal DISMISSED`. `pending` giảm từ 1 xuống 0, `dismissed` tăng từ 0 lên 1. |

Cả hai case ghi `modelVersion=rules-v1`. USER gọi `PATCH` bị từ chối với `403`, gửi lại quyết định bằng Admin trả `200`, còn đổi quyết định đã lưu trả `409`. Sau khi Admin xử lý, cả hai bidder đăng nhập lại thành công và `/api/auth/me` trả `isActive=true`.

**Điều kiện mở các mục còn chờ.** UCI E1–E4 đã có dữ liệu và báo cáo. E5 hiện có kết quả ở chế độ `rules-v1`. Để mở E5 ở chế độ model, cần artifact và model card có `runtime_compatible=true`, xác minh thứ tự và đơn vị đặc trưng, cách xử lý giá trị thiếu và ngưỡng trên dữ liệu runtime, rồi chạy lại E5 ở chế độ model. D-F02 sử dụng bộ luật hiện tại để diễn tập. Xem [điều kiện mở mục Blocked](LIMITATIONS.md#điều-kiện-mở-mục-blocked).

#### D-R02 — Diễn tập hai khối gợi ý

**Chuẩn bị.** Dựng stack tích hợp riêng và seed bốn tài khoản theo [mục 6 của runbook](demo-runbook.md). Dùng stack mới để `bidder2@auction.test` chưa có tương tác. Fixture seed `42` tạo `view` và `watch` cho `bidder@auction.test`. Đặt Gateway URL trong demo là `http://127.0.0.1:18080` và đọc mật khẩu seed từ file env kiểm thử. Dùng UUID thực từ manifest vì mỗi lượt seed tạo phiên mới.

Để minh họa `similar` trả `content`, tạo vector từ sản phẩm thật của fixture. Từ `ai-service/` trong PowerShell, đặt `PLATFORM_ENV_FILE` và `PLATFORM_TEST_PROJECT` như runbook, đồng thời đặt `AI_DATABASE_URL` theo URL của **`ai_db` kiểm thử** trong cùng file env. Dùng chính `productId` do REST trả về.

```powershell
$manifestPath = Join-Path $env:TEMP ("dr02-" + [guid]::NewGuid().ToString("N") + ".json")
$catalogPath = [IO.Path]::ChangeExtension($manifestPath, "csv")
python -m tests.integration_fixtures seed-fixtures --seed 42 --manifest $manifestPath
$fixture = Get-Content $manifestPath -Raw | ConvertFrom-Json
$catalog = foreach ($id in $fixture.products.PSObject.Properties.Value) {
    $p = Invoke-RestMethod "$($fixture.gatewayUrl)/api/products/$id"
    $category = if ($p.category.name) { $p.category.name } else { $p.categoryId }
    [pscustomobject]@{
        productId = $p.id
        title = $p.title
        description = $p.description
        category = $category
        condition = $p.condition
    }
}
$catalog | Export-Csv -Path $catalogPath -NoTypeInformation -Encoding utf8
python -m app.recommend.rebuild_vectors --auctions-csv $catalogPath
```

**Thao tác và kết quả.** Mở P08 ở `http://localhost:3000` theo mục 6.2.4. Lượt diễn tập ngày 25/12/2026 chạy bằng Chromium headless với fixture `42`, 7 vector sản phẩm và stack `auction-dr02-verify-930dce8d` tại commit `daa637a`.

| Bước | Thao tác | Kết quả quan sát |
| --- | --- | --- |
| Người mới | Đăng nhập `bidder2@auction.test` rồi mở **Dành cho bạn** trước khi gửi tương tác. | `cold_start`, 7 phiên. |
| Người có lịch sử | Đăng xuất, đăng nhập `bidder@auction.test` rồi mở **Dành cho bạn**. | `hybrid`, 5 phiên. |
| Phiên tương tự | Nhập UUID đầu tiên trong `benchmarkPoolAuctionIds`, bấm **Tìm tương tự**. | `content`, 5 phiên. Phiên nguồn được loại. |
| Fallback qua UI | Đặt một bid hợp lệ qua API, rồi bật **Mô phỏng AI lỗi / timeout** và chạy lại cả hai khối. | Bid trả `201`. Cả hai khối hiện `fallback (REST)` nhưng trả 0 phiên với lý do `missing_user_id`. |
| Fallback qua module P08 | Gọi hai hàm fallback từ Console với UUID đã xác minh theo hướng dẫn bên dưới. | `for-me` trả 5 phiên, `similar` trả 4 phiên. Cả hai loại phiên đã bid. `similar` loại cả phiên nguồn. |
| Phục hồi | Tắt checkbox và bấm lại **Dành cho bạn**. | `hybrid`, 4 phiên. Phiên đã bid vẫn được loại. |

Để thử bước đặt bid, lấy `currentPrice` và `bidIncrement` của một phiên `ACTIVE` khác phiên nguồn rồi gọi `POST /api/auctions/{id}/bids` với USER JWT của `bidder@auction.test`, `Idempotency-Key` mới và `amount` là chuỗi `currentPrice + bidIncrement`. UI P08 hiện đọc `principal.sub` khi lọc fallback, còn `GET /api/auth/me` trả UUID ở `id`. Vì vậy kết quả fallback đầy đủ ở trên được xác nhận bằng module P08 với `id` từ API đã xác thực. Có thể tái lập trong Console của tab demo local sau khi đăng nhập và nhập UUID phiên nguồn.

```javascript
const { createGatewayClient } = await import('/js/api.js');
const { loadForMeRecommendations, loadSimilarRecommendations } = await import('/js/fallback.js');
const client = createGatewayClient({ baseUrl: document.getElementById('gatewayUrl').value });
const token = localStorage.getItem('auction_ai_demo_access_token');
const { data: principal } = await client.getMe(token);
const sourceAuctionId = document.getElementById('similarAuctionIdInput').value.trim();
const options = { token, currentUserId: principal.id, limit: 10, simulateAiFailure: true };
const forMe = await loadForMeRecommendations(client, options);
const similar = await loadSimilarRecommendations(client, { ...options, sourceAuctionId });
console.table([forMe, similar].map(({ source, items }) => ({ source, items: items.length })));
```

**Chốt phần benchmark.** Theo [CSV độ trễ T-P02](../results/latency.csv), có 1.200/1.200 request thành công, với 30 lượt làm nóng và 300 lượt đo mỗi kịch bản ở mức đồng thời 5. `for-me` đạt p95 **504,154 ms** và vượt mục tiêu **500 ms**. `similar` đạt **439,704 ms**. p95 bid tăng từ **66,059 ms** lên **69,572 ms** khi bật AI, tương đương **5,3%**, trong ngưỡng **10%**. Đây là số đo qua KrakenD của T-P02. Số phiên hiển thị trong bảng diễn tập dùng để xác nhận hành vi và bộ lọc.

### 6.4. Xác nhận bản bàn giao, Walkthrough cuối & Tag phát hành (`D-P03` — Tuấn)

#### 6.4.1. Trạng thái PR đã gộp & commit xác nhận

- **Baseline đã chạy lại:** nhánh `main`, commit `36369a4178cccf5b2ac672e6104e5a649795b938` (sau merge PR `#113`).
- **Chuỗi PR đã gộp trước `D-P03`:** toàn bộ **40/40** task trước `D-P03` (`P01–P09`, `F10–F18`, `R10–R16`, `T-P01–T-P03`, `T-F01–T-F04`, `T-R01–T-R03`, `D-P01` `#109`, `D-R01` `#108`, `D-F01` `#110`, `D-P02` `#111`, `D-R02` `#112`, `D-F02` `#113`). PR `D-P03` hoàn thiện **41/41** task `Must` của kế hoạch AI.
- **Tuân thủ đóng băng code:** `D-P03` chỉ cập nhật `docs/HANDOVER.md`, không sửa code ứng dụng, contract hay migration.

#### 6.4.2. Kết quả chạy lại bản bàn giao trên stack cô lập (`auction-ai-verify`)

Chạy lúc `2026-12-25T16:26Z` (`2026-12-25 23:26 GMT+7`) trên stack Compose riêng `auction-ai-verify` (không chạm `.env`, stack `online-auction` hay volume dev; không dùng `-v`/`reset`).

| Hạng mục kiểm chứng | Kết quả thực tế | Trạng thái |
| --- | --- | :---: |
| `npm run contracts:check` | `Contracts match generated artifacts.` | PASS |
| `node scripts/platform/boundaries.mjs` | `Service ownership boundaries pass.` | PASS |
| `npm run db:validate` | Cả 6 Prisma schema hợp lệ | PASS |
| `npm run typecheck` (6 service NestJS) | Exit `0` | PASS |
| `npm run build:all` (6 service NestJS) | Rspack `2.2.8` build sạch (`34–111 ms`/service) | PASS |
| `npm run lint` | `0 warnings, 0 errors` trên `152 files` (`111 rules`) | PASS |
| `npm test` | `38 passed \| 15 skipped (53)` files; `469 passed \| 50 skipped (519)` tests *(skipped: `*.integration.spec.ts`)* | PASS |
| `node --test ai-service/demo/tests/fallback.test.js` | `15 pass, 0 fail` | PASS |
| SHA-256 `rf-3e24ffb-f23a8d4e33c2.joblib` | `5a8a0c18f6b2a52a44fb5a862c2a6c2d66a3cf59fe9ff1439acfa9ecdf57ae37` (khớp [models/README.md](../ai-service/models/README.md)) | PASS |
| SHA-256 `lgbm-3e24ffb-fa619d1d6b9f.joblib` | `f36238e8570934e39ac338c0663136ebd897bc39dd305a916b29532a107e465d` (khớp [models/README.md](../ai-service/models/README.md)) | PASS |
| `ai-service` `ruff check` / `ruff format --check` / `mypy app` | `All checks passed!`, `122 files already formatted`, `Success: no issues found in 73 source files` | PASS |
| `ai-service` unit `pytest -m "not integration"` | `254 passed, 2 skipped, 33 deselected` (`27.66s`; 2 skipped cần UCI CSV ngoài container) | PASS |
| `.env.example` nạp vào `Settings(_env_file=...)` | `0` secret thật, `AI_CONSUMER_ROUTING_KEYS` hợp lệ, mặc định đúng `2/3` & `1/3` (`ENV_EXAMPLE_SETTINGS_OK`) | PASS |
| `platform:check` & `check-stack` (Pha A, `PLATFORM_DEMO_ENABLED=false`) | Cả 7 service `ready`, `aiReadyz` 4 dependency `ready`, `demoProbeDisabled: true` | PASS |
| `platform:e2e` (Pha A) | `11/11` bước Golden Flow PASS, `0` DLQ mới | PASS |
| `test_tp02_e2e_integration.py -k "not outage"` (Pha A) | `4 passed, 1 deselected` (`67.15s`: JWT/RBAC, 2 API gợi ý, `bid → FraudCase → FRAUD_ALERT → review`, timeout 800 ms fallback) | PASS |
| `platform:smoke` (Pha B, `.local/.env.tp03-smoke`, `PLATFORM_DEMO_ENABLED=true`) | `12/12` checks PASS (`.local/smoke-report.json` lúc `2026-12-25T16:26:26.449Z`; đã `down` không `-v` và xóa file tạm) | PASS |

#### 6.4.3. Walkthrough bàn giao cuối cùng (5 bước chuẩn)

1. **Khởi động từ clone sạch:** theo [README.md](../README.md) (`npm ci` → `npm run setup:dev` → `npm run db:generate -- all` → `docker compose up -d --build` → `npm run db:seed` → `npm run platform:check` + kiểm tra `/api/ai/health` và `/readyz`).
2. **Xác nhận nghiệp vụ nền tảng & hợp đồng:** chạy `npm run contracts:check`, `node scripts/platform/boundaries.mjs`, `npm run typecheck`, `npm run build:all`, `npm run lint`, `npm test` và `npm run platform:e2e` (chi tiết xem [platform_verification_report.md](../results/platform_verification_report.md)).
3. **Demo USER — Gợi ý & Fallback (`D-R02`):** phục vụ `ai-service/demo/` tại `http://localhost:3000`, đăng nhập `bidder2@auction.test` (`cold_start`) và `bidder@auction.test` (`hybrid`/`content`), gửi `view`/`watch` (`POST /api/events`), thử fallback 800 ms / tắt AI vẫn đặt bid `201` (lưu ý giới hạn UI `principal.sub` vs `id` ở mục `5.2`).
4. **Demo ADMIN — Cảnh báo `FRAUD_ALERT` & Duyệt case (`D-F02`):** đăng nhập `admin@auction.test`, kiểm tra panel `FRAUD_ALERT` (`metadata: { caseId }`), xem chi tiết `rules-v1` (`stage=post_auction`), duyệt `CONFIRMED` hoặc `DISMISSED` có ghi chú, thử duyệt lặp (`200`) / quyết định xung đột (`409`) và xác nhận tài khoản bidder vẫn `isActive=true`.
5. **Đối chiếu bằng chứng & hạn chế:** tra cứu bảng chỉ mục tại mục `6.2.5`, lịch sử thay đổi tại [CHANGELOG_AI.md](CHANGELOG_AI.md), hướng dẫn vận hành cô lập tại [demo-runbook.md](demo-runbook.md).

#### 6.4.4. Danh sách hạn chế đã lưu & quy trình gắn tag `v0.2.0`

- **Nơi lưu hạn chế chính thức:**
  - Hạn chế tổng hợp gian lận & gợi ý: [LIMITATIONS.md](LIMITATIONS.md).
  - Giới hạn mở cấp hệ thống/bàn giao (gồm `for-me` `p95=504.154 ms`, artifact RF/LGBM `runtime_compatible=false`, UI P08 `principal.sub` vs `id`, điều kiện chạy test cô lập): mục `5.2` của tài liệu này.
  - Bug & giới hạn E5: [Bug_Log.md](../results/Bug_Log.md) và [fraud_e5_summary.md](../results/fraud_e5_summary.md).
- **Tag phát hành mục tiêu:** `v0.2.0` (annotated tag, gắn trên **merge commit của PR `feat/D-P03` trên `main`** sau khi gộp PR).

```bash
git checkout main && git pull --ff-only origin main
git tag -a v0.2.0 -m "Release v0.2.0: Online Auction Backend + AI Fraud & Recommendation Handover"
git push origin v0.2.0
```
