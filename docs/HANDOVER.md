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
   - Một số dòng đã merge trên `main` chưa được cập nhật tay cột `Trạng thái` trong file nhị phân `Task_Plan_AI.xlsx`; tại mốc đóng băng này, lịch sử merge trên `main` (`3f6873e`) là nguồn chuẩn đối chiếu.

---

## 6. Lộ trình D11–D12 & Khung chờ tổng hợp

| ID | Ngày | Owner | Nhiệm vụ | Đầu ra chính |
| --- | :---: | --- | --- | --- |
| `D-F01` | D11 | Thuận | Chốt model card và hạn chế gian lận | `docs/LIMITATIONS.md`; `ai-service/models/` |
| `D-R01` | D11 | Khoa | Ghi phương pháp và giới hạn gợi ý | `docs/LIMITATIONS.md`; mục 6.1 dưới đây |
| `D-P02` | D11 | Tuấn | Bàn giao stack và hướng dẫn chạy tổng hợp | `README.md`; `.env.example`; mục 6.2 dưới đây |
| `D-F02` | D12 | Thuận | Diễn tập duyệt cảnh báo (`bid → case → duyệt/loại`) | Mục 6.3 dưới đây |
| `D-R02` | D12 | Khoa | Diễn tập hai khối gợi ý & fallback | Mục 6.3 dưới đây |
| `D-P03` | D12 | Tuấn | Chạy lại bản bàn giao trên stack riêng và gắn tag | Mục 6.4 dưới đây; PR/tag release |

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

### 6.2. Hướng dẫn chạy & bàn giao stack tổng hợp (`D-P02` — Tuấn)

- _Chờ `D-P02` hoàn thiện hướng dẫn khớp bản khóa, biến mẫu `.env.example`, lệnh Compose và tổng hợp phần Thuận/Khoa._

### 6.3. Kịch bản diễn tập Demo D12 (`D-F02` — Thuận & `D-R02` — Khoa)

- _Chờ `D-F02` bổ sung luồng diễn tập `bid → case → duyệt/loại` và điều kiện mở model runtime._
- _Chờ `D-R02` bổ sung luồng diễn tập người mới, người có lịch sử, phiên tương tự, fallback và benchmark._

### 6.4. Xác nhận bản bàn giao & gắn tag (`D-P03` — Tuấn)

- _Chờ `D-P03` ghi tag release, SHA commit khớp bản chạy lại trên stack cô lập, kết quả xác nhận cuối và walkthrough._
