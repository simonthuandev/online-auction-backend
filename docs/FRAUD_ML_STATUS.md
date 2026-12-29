# Fraud ML Runtime Status (`ai-service`)

- **Ngày kiểm tra:** 2026-12-29
- **Nhánh Git:** `feat/fraud-ml-runtime` (tạo từ `main` tại commit `45de826`)

## 1. Hiện trạng cấu hình & Scorer đang chạy

- **Docker Compose (`docker-compose.yml`):**
  - `AI_FRAUD_MODEL_PATH: '${AI_FRAUD_MODEL_PATH:-}'` (dòng 522)
  - `AI_FRAUD_MODEL_CARD_PATH: '${AI_FRAUD_MODEL_CARD_PATH:-}'` (dòng 523)
- **File `.env` và `.env.example`:**
  - `AI_FRAUD_MODEL_PATH=` (trống)
  - `AI_FRAUD_MODEL_CARD_PATH=` (trống)
- **Mâu thuẫn giữa Compose và `.env`:** Không có mâu thuẫn; cả hai đều để trống đường dẫn model và model card.
- **Container đang chạy (`auction-main-baseline-ai-service-1`):**
  - `AI_FRAUD_MODEL_PATH=""`, `AI_FRAUD_MODEL_CARD_PATH=""`
  - Scorer thực tế đang hoạt động: **`rules-v1`** (`RULES_MODEL_VERSION = "rules-v1"` trong `ai-service/app/fraud/realtime.py`).

## 2. Kiểm tra cơ sở dữ liệu (`ai_db`)

- Truy vấn 5 bản ghi gần nhất trong bảng `"FraudScore"`:
  - Tổng số bản ghi hiện có: **`0`** (`TOTAL: 0`), chưa có lịch sử chấm điểm `modelVersion` nào được ghi nhận trong DB hiện tại.

## 3. Hiện trạng code & artifact trong repo

- **`ai-service/app/fraud/features.py`:** Định nghĩa 9 đặc trưng chuẩn (`FEATURE_NAMES`), trong đó `successive_outbidding` luôn trả về `None` ở runtime v1, và 4 đặc trưng (`auction_bids`, `auction_starting_price`, `early_bidding`, `auction_duration`) được đánh dấu `scale_mismatch` so với UCI.
- **`ai-service/app/fraud/realtime.py` (`load_compatible_artifact`):** Chỉ nạp `.joblib` nếu có model card hợp lệ, `runtime_compatible = true`, danh sách `feature_names` khớp `FEATURE_NAMES`, và `threshold` nằm trong `(0, 1)`.
- **`ai-service/app/fraud/post_auction.py` (`PostAuctionFraudScorer`):** Dùng `score_features` và SHAP explanation (nếu `shap_compatible=true`), tạo `FraudCase` và enqueue event `fraud.flagged` qua outbox.
- **`ai-service/app/config.py`:** Đọc `AI_FRAUD_MODEL_PATH`, `AI_FRAUD_MODEL_CARD_PATH`, `AI_FRAUD_POST_AUCTION_*`, `AI_FRAUD_RULE_*`, `AI_FRAUD_MODEL_THRESHOLD_OVERRIDE`.
- **Artifacts hiện có trong `ai-service/models/`:**
  - `rf-3e24ffb-f23a8d4e33c2.joblib` (`runtime_compatible = false`)
  - `lgbm-3e24ffb-fa619d1d6b9f.joblib` (`runtime_compatible = false`)
  - Không có artifact V4 hay `pair_features.py` trong `ai-service/app/`, `docker-compose.yml`, `.env` hay `.env.example` (chỉ còn dữ liệu thử nghiệm cũ trong `.local/`).
