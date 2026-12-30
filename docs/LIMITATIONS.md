# Hạn chế gian lận

### Mục lục ngắn

1. [Nguồn dữ liệu và provenance](#nguồn-dữ-liệu-và-provenance)
2. [Cách chia và chống rò rỉ](#cách-chia-và-chống-rò-rỉ)
3. [Chất lượng đặc trưng](#chất-lượng-đặc-trưng)
4. [Ngưỡng](#ngưỡng)
5. [Tương thích train/runtime và fallback](#tương-thích-trainruntime-và-fallback)
6. [Giới hạn UCI](#giới-hạn-uci)
7. [Giới hạn simulator](#giới-hạn-simulator)
8. [Kết quả E1–E5](#kết-quả-e1e5)
9. [Nhãn Admin](#nhãn-admin)
10. [Vận hành và an toàn](#vận-hành-và-an-toàn)
11. [Phạm vi cắt giảm](#phạm-vị-cắt-giảm)
12. [Lỗi và giới hạn còn mở](#lỗi-và-giới-hạn-còn-mở)
13. [Cách tái lập](#cách-tái-lập)
14. [Điều kiện mở mục Blocked](#điều-kiện-mở-mục-blocked)
15. [Bảng truy vết](#bảng-truy-vết)
16. [Cập nhật mô hình ML Runtime v2](#cập-nhật-mô-hình-ml-runtime-v2)

### Nguồn dữ liệu và provenance

- **UCI:** dữ liệu Shill Bidding Dataset, UCI dataset ID `562`, license
  `CC BY 4.0`, nguồn `https://archive.ics.uci.edu/dataset/562/shill+bidding+dataset`.
  Manifest ghi `6,321` dòng, `13` cột, `807` phiên, `1,054` bidder,
  `5,646` dòng lớp 0 và `675` dòng lớp 1; tỷ lệ dương `0.106787`.
- **Simulator:** F14 sinh dữ liệu tổng hợp, `synthetic=true`, nguồn
  `f14_fraud_simulator`. E5 dùng 5 seed `42,43,44,45,46`, `historyDays=14`,
  `evalDays=7`, `startAt=2026-02-01T00:00:00Z`.
- **Tách nguồn:** UCI E1–E4 và simulator E5 không được trộn. CSV E5 ghi
  `data_source=simulator`; không suy ra hiệu năng người dùng thật từ E5.

Nguồn chi tiết: [manifest UCI](../data/uci_shill_bidding.manifest.json),
[config E5](../ai-service/fraud/e5_config.json),
[CSV E5](../results/fraud_e5.csv).

### Cách chia và chống rò rỉ

- E1/E2/E3 dùng 5-fold `GroupKFold` theo `Auction_ID`, seed `42`.
- `Record_ID`, `Auction_ID`, `Bidder_ID` và `Class` không nằm trong `X`.
  `Auction_ID` chỉ là nhóm split.
- E2/E3 tái dùng chính fold assignment của E1 và kiểm tra row order,
  fold coverage, không trùng Auction ID giữa train/validation.
- Preprocessing fit trong từng fold; UCI không có missing value theo manifest.
- T-F03 dùng 3-fold inner `GroupKFold` để chọn threshold trên validation,
  không dùng test label để chọn threshold/hyperparameter.

Nguồn: [config E1](../results/fraud_e1_config.json),
[README AI](../ai-service/README.md),
[T-F03 compare](../ai-service/app/fraud/compare.py).

### Chất lượng đặc trưng

Chín đặc trưng canonical được giữ theo thứ tự trong
[`features.py`](../ai-service/app/fraud/features.py):
`bidder_tendency`, `bidding_ratio`, `successive_outbidding`, `last_bidding`,
`auction_bids`, `auction_starting_price`, `early_bidding`, `winning_ratio`,
`auction_duration`.

- Runtime dùng prefix đến mốc chấm và lịch sử phiên kết thúc trước
  `startTime`; không dùng kết quả của chính phiên đang chấm.
- `successive_outbidding` luôn `null` ở runtime v1 vì Auction từ chối bid mới
  của người đang dẫn đầu.
- `auction_bids`, `auction_starting_price`, `early_bidding`,
  `auction_duration` có khác đơn vị hoặc cách tính so với UCI.
- `auction_bids` trả `null` nếu thiếu đối chứng hoặc baseline bằng 0.
- T-F01 đã kiểm chứng các công thức, mốc thời gian, prefix/history,
  thiếu dữ liệu và cách xử lý số 0.

Nguồn: [features.py](../ai-service/app/fraud/features.py),
[test T-F01](../ai-service/tests/test_fraud_features.py),
[D01](D01_CONTRACT_DECISIONS.md).

### Ngưỡng

- **Artifact E2:** threshold lưu trong artifact `0.58`; T-F03 chọn threshold
  validation `0.548` (mean/pool).
- **Artifact E3:** threshold lưu trong artifact `0.9641263897271235`;
  T-F03 chọn threshold validation `0.908020976535` (mean/pool).
- **Runtime hiện tại:** không dùng hai artifact; dùng luật `rules-v1`,
  threshold `2/3` (`0.6666666666666666`) và ba trọng số `1/3`.
- Một threshold UCI không được coi là đã hiệu chỉnh cho runtime.

Đổi threshold làm đổi trade-off precision/recall và số ca cần duyệt. Chỉ owner
fraud được phép đổi cấu hình, phải ghi commit/config hash và chạy lại T-F03/E5
để đối chiếu. Không có quy trình thay threshold tại runtime qua Admin.

Nguồn: [metadata RF](../ai-service/models/rf-3e24ffb-f23a8d4e33c2.metadata.json),
[metadata LightGBM](../ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.metadata.json),
[T-F03 E4](../results/tf03/fraud_e4.csv),
[rules runtime](../ai-service/app/fraud/realtime.py).

### Tương thích train/runtime và fallback

Hai artifact RF/LGBM đều `runtime_compatible=false`, `shap_compatible=true`.
Lý do: 5/9 đặc trưng khác đơn vị/cách tính hoặc không có ở runtime.
Runtime hiện tại fail-closed sang `rules-v1`; không nạp model.

F15/F17 chỉ chọn artifact khi `runtime_compatible=true`, feature order khớp,
card/metadata khớp, clean-process reload thành công và artifact được tin cậy.
`.joblib` nhạy với phiên bản thư viện và thực thi serialized Python; chỉ nạp
file đã kiểm tra toàn vẹn từ đường dẫn tin cậy.

Nguồn: [model README](../ai-service/models/README.md),
[RF card](../ai-service/models/rf-3e24ffb-f23a8d4e33c2.model_card.md),
[LightGBM card](../ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.model_card.md),
[post-auction](../ai-service/app/fraud/post_auction.py).

### Giới hạn UCI

- Bộ dữ liệu công khai, quy mô `6,321` dòng, không phải dữ liệu của hệ thống.
- Nhãn do nguồn UCI gán; không phải quyết định Admin của hệ thống này.
- Mất cân bằng: `675/6,321 = 10.6787%` dương.
- 807 Auction ID tạo nhóm lớn; không chứng minh tính đại diện theo seller,
  category, giá, thời lượng hoặc hành vi người dùng thật.
- Đơn vị UCI khác runtime ở nhiều đặc trưng; không suy diễn thành hiệu năng
  thật hoặc hiệu năng production.

### Giới hạn simulator

- Simulator do nhóm thiết kế, có thể thiên về luật hiện có (`design–measure`
  loop).
- Bốn kịch bản hành vi (`solo_shill`, `colluding_pair`, `adaptive_shill`,
  `suspicious_legit`) không đại diện hành vi thật. `normal_legit` là nền
  background, không phải kịch bản hành vi thứ năm.
- `adaptive_shill` chỉ là một dạng thích nghi; không bao phủ mọi chiến lược.
- E5 dùng rules only vì artifact hiện không tương thích runtime.
- E5 ghi nhận cả điểm yếu và báo nhầm: `adaptive_shill` recall `0`,
  `suspicious_legit` FPR `1`.

Nguồn: [E5 summary](../results/fraud_e5_summary.md),
[simulator](../ai-service/app/simulate/fraud.py),
[E5 CSV](../results/fraud_e5.csv).

### Kết quả E1–E5

E1–E4 là UCI; E5 là simulator. Không trộn hai nguồn.

| Experiment | Kết quả đã kiểm chứng | Nguồn |
| --- | --- | --- |
| E1 | OOF PR-AUC `0.947755`, precision `0.845088`, recall `0.994074`, F1 `0.913547`, threshold `0.5` | [`fraud_e1.csv`](../results/fraud_e1.csv) |
| E2 | OOF PR-AUC `0.996924`, precision `0.993985`, recall `0.979259`, F1 `0.986567`, threshold `0.58` | [`fraud_e2.csv`](../results/fraud_e2.csv) |
| E3 | OOF PR-AUC `0.995555`, precision `0.994030`, recall `0.986667`, F1 `0.990335`, threshold `0.964126` | [`fraud_e3.csv`](../results/fraud_e3.csv) |
| E4 | RF validation threshold `0.548`; artifact `0.58`. LGBM validation `0.908021`; artifact `0.964126`. SHAP stable/additive/reason mapping verified | [`fraud_e4.csv`](../results/tf03/fraud_e4.csv), [`fraud_e4_shap.csv`](../results/tf03/fraud_e4_shap.csv) |
| E5 | Rules aggregate: recall `0.75`, FPR `0.059322`, precision `0.75`, F1 `0.75`, PR-AUC `0.672945`; solo/colluding recall `1`, adaptive recall `0`, suspicious FPR `1`, normal FPR `0` | [`fraud_e5.csv`](../results/fraud_e5.csv), [`fraud_e5_summary.md`](../results/fraud_e5_summary.md) |

T-F03 chỉ kết luận RF/LGBM tốt hơn E1 ở chế độ full vượt độ biến thiên;
chế độ runtime-simulated không phân biệt E1 vs RF/LGBM cho PR-AUC/F1.

### Nhãn Admin

Nhãn `CONFIRMED`/`DISMISSED` hiện là **khuyến nghị chưa kiểm chứng**, không
phải bằng chứng huấn luyện đã đạt. Điều kiện mở tương lai cần:

- Quy trình Admin duyệt có actor, timestamp, note và audit.
- Tách nhãn khỏi dữ liệu kiểm tra; không dùng chính case được hệ thống gắn cờ
  để train rồi đánh giá lại.
- Tránh thiên lệch chọn mẫu: chỉ học trên các case do chính hệ thống gắn cờ
  là không đủ; cần mẫu kiểm tra độc lập và đại diện.
- Xác minh giao dịch/kết quả qua Order trước khi dùng nhãn để huấn luyện.
- Chưa có số nhãn tối thiểu được kiểm chứng; không đặt số tùy ý.
- Huấn luyện lại tự động (F6) đã hoãn.

Nguồn: [F18 review API](../ai-service/app/fraud/routes.py),
[D-P01 scope cut](HANDOVER.md),
[D01](D01_CONTRACT_DECISIONS.md).

### Vận hành và an toàn

- Cảnh báo chỉ để người duyệt xem xét; hệ thống không tự khóa tài khoản.
- False positive có thể gây ảnh hưởng cho người dùng; false negative có thể
  bỏ sót gian lận.
- AI chỉ lưu UUID và tín hiệu nghiệp vụ; không giữ thông tin cá nhân trong
  fraud case.
- API Admin yêu cầu role `ADMIN` và JWT; không dùng giả `x-user-id`.
- Không đo độ trễ/tải fraud ngoài phạm vi T-P02; không suy ra p95 gateway
  hoặc tải production từ E5.

Nguồn: [F18 routes](../ai-service/app/fraud/routes.py),
[D01](D01_CONTRACT_DECISIONS.md),
[T-P02 results](../results/latency.csv).

### Phạm vi cắt giảm

- F7 đồ thị đồng lõa: không triển khai.
- F6 huấn luyện lại tự động: hoãn.
- Autoencoder/LSTM: không triển khai.
- Thí nghiệm E6: không triển khai.

Nguồn: [D-P01](HANDOVER.md).

### Lỗi và giới hạn còn mở

- `T-F04-E5-001`: config E5 dùng trọng số/threshold làm tròn; đã sửa,
  severity High, regression test đã thêm.
- `T-F04-E5-L01`: RF/LGBM `runtime_compatible=false`; model-mode E5 bị chặn
  đến khi có artifact tương thích.
- `T-F04-E5-L02`: lượt báo cáo E5 ban đầu bỏ qua ca đối chiếu điểm với
  handler vì thiếu `AI_TEST_DATABASE_URL`. Ca này đã đạt khi kiểm tra lại
  trên PostgreSQL cô lập. Để tái lập, trỏ `AI_TEST_DATABASE_URL` đến
  `ai_db` kiểm thử riêng và chạy
  [test_fraud_post_auction_integration.py](../ai-service/tests/test_fraud_post_auction_integration.py).
- `T-F04-E5-L03`: Notification/outbox/gateway/system latency ngoài phạm vi
  T-F04.

Nguồn: [Bug_Log](../results/Bug_Log.md),
[E5 summary](../results/fraud_e5_summary.md).

### Cách tái lập

Chạy từ `ai-service/` bằng Python 3.13:

```powershell
python -m app.fraud.train --input ../data/uci_shill_bidding.csv --output-metrics ../results/fraud_e1.csv --output-predictions ../results/fraud_e1_predictions.csv --output-config ../results/fraud_e1_config.json --seed 42 --n-splits 5
python -m app.fraud.train e2 --data ../data/uci_shill_bidding.csv --out ../results --models models --e1-config ../results/fraud_e1_config.json --e1-predictions ../results/fraud_e1_predictions.csv --e1-metrics ../results/fraud_e1.csv --comparison ../results/fraud_e1_e2_e3_comparison.csv --seed 42 --n-splits 5
python -m app.fraud.train e3 --data ../data/uci_shill_bidding.csv --out ../results --models models --e1-config ../results/fraud_e1_config.json --e1-predictions ../results/fraud_e1_predictions.csv --e1-metrics ../results/fraud_e1.csv --comparison ../results/fraud_e1_e2_e3_comparison.csv --seed 42 --n-splits 5
python -m app.fraud.compare --data ../data/uci_shill_bidding.csv --out ../results/tf03 --models-dir models --e1-predictions ../results/fraud_e1_predictions.csv --seed 42 --n-splits 5 --inner-n-splits 3 --n-estimators 300 --repeat 2
python -m fraud.e5 --config fraud/e5_config.json --out "$env:TEMP/fraud_e5-after-fix.csv" --after-fix
python -m pytest tests/test_fraud_features.py tests/test_fraud_train.py tests/test_fraud_compare.py tests/test_fraud_e5.py
```

Các version artifact: Python `3.13.6`, NumPy `2.2.4`, scikit-learn `1.6.1`,
LightGBM `4.6.0`, joblib `1.4.2`, SHAP `0.48.0`. T-F03 compare ghi Python
`3.13.17`; đây là version của lượt compare, không phải version artifact.

Kiểm tra artifact:

```powershell
Get-FileHash -Algorithm SHA256 ai-service/models/rf-3e24ffb-f23a8d4e33c2.joblib
Get-FileHash -Algorithm SHA256 ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.joblib
```

### Điều kiện mở mục Blocked

- UCI E1–E4: **không Blocked**; CSV UCI hiện có và các CSV kết quả có bằng
  chứng. Không cần tạo số suy đoán.
- E5 model mode: cần artifact/card `runtime_compatible=true`, đặt tại path
  được cấu hình, rồi chạy lại E5 ở mode model; kết quả sẽ cập nhật model
  CSV/model card.
- Handler-equivalence: cần `AI_TEST_DATABASE_URL` trỏ tới PostgreSQL riêng,
  Docker/Postgres sẵn sàng, rồi chạy test integration.
- D-F02: chờ các điều kiện trên nếu cần dùng model mode; diễn tập bid → case
  → duyệt/loại vẫn có thể dùng rules-v1.

### Bảng truy vết

| Khẳng định | Nguồn | Băm/commit |
| --- | --- | --- |
| UCI 6,321 dòng, 807 auction, 675 dương | `data/uci_shill_bidding.manifest.json` | SHA-256 `f76ed5d...600db` |
| 5-fold GroupKFold, seed 42 | `results/fraud_e1_config.json` | split fingerprint `dc5a863b...95fd7` |
| E1 OOF metrics | `results/fraud_e1.csv` | CSV SHA-256 `fb55666f...0c50` |
| E2 OOF metrics / threshold | `results/fraud_e2.csv` | CSV SHA-256 `5733ce4a...3ef30` |
| E3 OOF metrics / threshold | `results/fraud_e3.csv` | CSV SHA-256 `8bb8c58d...bd04` |
| T-F03 full/runtime metrics | `results/tf03/fraud_e1.csv`, `fraud_e2.csv`, `fraud_e3.csv` | CSV SHA-256 `9d2ce7c5...ac3f6`, `e3efbc...c8d8`, `0c7b1323...5813` |
| Threshold E4 / SHAP | `results/tf03/fraud_e4.csv`, `fraud_e4_shap.csv` | CSV SHA-256 `e087ef96...b2b2`, `e6314fcc...587d` |
| RF artifact / metadata | `ai-service/models/rf-3e24ffb-f23a8d4e33c2.joblib`, `.metadata.json` | SHA-256 `5a8a0c18...ae37`; commit `3e24ffb` |
| LightGBM artifact / metadata | `ai-service/models/lgbm-3e24ffb-fa619d1d6b9f.joblib`, `.metadata.json` | SHA-256 `f36238e8...465d`; commit `3e24ffb` |
| E5 aggregate rules | `results/fraud_e5.csv` | CSV SHA-256 `37685e3313a159af316bfc1040a85283a776a256442dfdee94f0b1c706e5f43f`; commit `1a371446b928687e210813f629935d9d7fffb0f4` |
| E5 config / runtime defaults | `ai-service/fraud/e5_config.json`, `ai-service/app/fraud/realtime.py` | config hash `2e82bf1fa37be3f3c052c60a4802507e36a9bfefcd876386998f58efe45d8570` |
| Bug / open limits | `results/Bug_Log.md` | `T-F04-E5-001`, `T-F04-E5-L01–L03` |

# Kết quả và giới hạn của hệ thống gợi ý

## Độ chính xác offline trên dữ liệu mô phỏng

Các số dưới đây lấy từ tập test UTC ngày 24–28/01/2026, seed `42`, trên các truy vấn có phiên liên quan hợp lệ. Kết quả đầy đủ gồm cả validation và các nhóm người dùng. Xem [phương pháp đánh giá](HANDOVER.md) và [CSV offline](../results/recommendation_metrics.csv).

| Phương pháp | NDCG@5 | Recall@5 | NDCG@10 | Recall@10 |
| --- | ---: | ---: | ---: | ---: |
| Phổ biến | 0.2879 | 0.4495 | 0.4368 | 0.9141 |
| Chỉ nội dung | 0.5867 | 0.8990 | 0.6208 | 1.0000 |
| Hybrid đã chọn trọng số trên validation | 0.5867 | 0.8990 | 0.6208 | 1.0000 |

- Có 99/300 truy vấn được tính điểm. 201 truy vấn còn lại thiếu phiên liên quan hợp lệ. Recall@10 bằng 1 chỉ áp dụng cho 99 truy vấn này. Hybrid và chỉ nội dung có cùng số đo tổng hợp trong lượt chạy.
- Nhóm warm-start có 95/294 truy vấn được tính điểm. Nhóm cold-start có 4/6 truy vấn được tính điểm. Cả ba phương pháp dùng độ phổ biến cho cold-start nên cùng đạt NDCG@10 là `0.3546` và Recall@10 là `1.0000`. Mẫu nhỏ và cùng cách xếp hạng nên chưa đủ bằng chứng để kết luận phương pháp nào xử lý người mới tốt hơn.
- Simulator tạo người dùng, danh mục ưa thích, khoảng ngân sách, hành vi đổi sở thích và nhiễu ngoài danh mục theo cấu hình. Nó tạo tín hiệu có cấu trúc rõ, nên độ chính xác có thể khác khi dùng dữ liệu thật. Chỉ có một seed trong báo cáo này, chưa đo biến động qua nhiều seed hay ảnh hưởng tới tương tác và tỷ lệ đặt giá của người dùng thật.

## Độ trễ thực đo trên stack kiểm thử

T-P02 đo qua KrakenD trên Docker cô lập, seed `42`, 30 yêu cầu làm nóng và 300 yêu cầu đo mỗi kịch bản, đồng thời 5 yêu cầu. Có 1.200/1.200 yêu cầu thành công. Xem [CSV độ trễ](../results/latency.csv) để lấy run ID, stack và commit nền của lần đo.

| Kịch bản | p95 | Mục tiêu | Kết quả |
| --- | ---: | --- | --- |
| Gợi ý `for-me` | 504.15 ms | ≤ 500 ms | Chưa đạt |
| Gợi ý `similar` | 439.70 ms | ≤ 500 ms | Đạt |
| Bid khi tắt AI | 66.06 ms | Mốc so sánh | Đã đo |
| Bid khi bật AI | 69.57 ms | Tăng ≤ 10% so với tắt AI | Đạt, tăng 5.3% |

Các số đo này phản ánh một cấu hình tải của stack kiểm thử. Còn thiếu số đo ở tải production hoặc nhiều mức đồng thời. Kiểm tra lại Auction Service và lịch sử bid vẫn diễn ra khi cache có kết quả. Nếu thiếu dữ liệu xác minh, AI có thể loại ứng viên và trả danh sách ngắn hơn hoặc rỗng.

## Phạm vi xác nhận fallback

T-R03 kiểm tra `similar` chuyển sang fallback ở `0.149` và vẫn dùng content ở `0.15` sau khi loại ứng viên có truy vấn bid bị timeout hoặc HTTP 503. Các ca biên dùng HTTP giả lập. Lượt suite Linux ghi 282 ca đạt và 7 ca opt-in bị skip. Xem [kết quả T-R03](../results/recommendation_fallback_runs.csv).

### Cập nhật mô hình ML Runtime v2

1. **Dữ liệu huấn luyện là dữ liệu mô phỏng (Synthetic Simulation), không phải telemetry thực tế:**
   - Các chỉ số trên bộ UCI (`data/uci_shill_bidding.csv`) và bộ dữ liệu mô phỏng (`app/simulate/fraud_ml.py`) chỉ chứng minh thuật toán, pipeline trích xuất đặc trưng và khả năng suy luận nhất quán (alignment), **không** phản ánh hiệu năng ngoài thực tế (production).
   - Khi có dữ liệu giao dịch thật được gán nhãn từ Admin (`FraudCase` đã duyệt), cần hiệu chuẩn lại ngưỡng và huấn luyện lại mô hình.

2. **Loại bỏ đặc trưng `successive_outbidding`:**
   - `auction-service` cấm người đang dẫn đầu đặt giá liên tiếp (`409 Conflict`), nên hành vi tự đẩy giá liên tiếp bởi cùng một tài khoản không xảy ra và đặc trưng này đã bị loại bỏ khỏi mô hình.

3. **Phạm vi đơn tài khoản (Single-bidder level):**
   - Theo yêu cầu kiến trúc, mô hình hiện tại chỉ dùng 8 đặc trưng đơn tài khoản (`fraud-runtime-v2`), không sử dụng đặc trưng cặp/nhóm (`pair_features`) hay đồ thị thông đồng. Do đó, các nhóm thông đồng nhiều tài khoản xoay vòng tinh vi (colluding rings) có thể không bị bắt triệt để chỉ bằng các đặc trưng đơn lẻ.
   - Tài khoản hưởng lợi (seller) không nằm trong danh sách bidder và không bị gán nhãn ở cấp độ `(auctionId, bidderId)`.

4. **Phụ thuộc nền danh mục (`auction_bids`):**
   - Khi một danh mục mới hoàn toàn chưa có phiên lịch sử nào, `auction_bids` fallback về `1.0` (trung bình danh mục), làm giảm độ phân biệt tạm thời cho các phiên đầu tiên của danh mục đó.

5. **Quyết định hậu kiểm (Human-in-the-loop):**
   - Mô hình chỉ tạo cảnh báo (`FraudCase` ở trạng thái `PENDING` và sự kiện `fraud.flagged`) để Admin xem xét, tuyệt đối không tự động khóa tài khoản hay hủy giao dịch.
