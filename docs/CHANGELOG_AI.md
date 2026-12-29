# Changelog AI Service (`feat/fraud-ml-runtime`)

## `[F-ML]` Đưa mô hình ML phát hiện gian lận (`fraud-runtime-v2`) vào `ai-service`

- **`ai-service/app/fraud/features.py`:**
  - Thêm schema chuẩn `ML_SCHEMA_VERSION = "fraud-runtime-v2"`, `ML_FEATURE_NAMES` (8 đặc trưng không-null, bỏ `successive_outbidding`), `ML_FEATURE_UNITS`, `ML_FEATURE_SCHEMA`.
  - Thêm `extract_ml_runtime_features` và `to_ml_ordered_vector` dùng chung cho cả pipeline huấn luyện và suy luận runtime (chuẩn hóa `auction_bids`, `auction_starting_price = log1p_vnd`, `early_bidding = progress_ratio_[0,1]`, `auction_duration = hours`).
- **`ai-service/app/simulate/fraud_ml.py`:**
  - Thêm bộ sinh dữ liệu mô phỏng đa kịch bản (shill đơn lẻ nhiều biến thể, shill thích nghi, tập unseen held-out `unseen_stealth_shill`, các kịch bản hợp lệ: phiên sôi động, đặt sát giờ, người mới, người mua trung thành, người thắng nhiều), có ≥ 35 phiên nền mỗi danh mục và chia tập theo nhóm `auction_id`.
- **`ai-service/app/fraud/train_runtime.py`:**
  - Huấn luyện Logistic Regression, Random Forest, LightGBM với `class_weight="balanced"`, chọn ngưỡng trên validation, so sánh với `rules-v1` (kèm precision giả định ở tỷ lệ 1%, 2%, 5%) và xuất kết quả ra `results/fraud_ml_runtime_*.csv` cùng model + model card trong `ai-service/models/`.
- **`ai-service/app/fraud/verify_runtime_model.py`:**
  - Script kiểm tra ≥ 5 ca khớp đặc trưng và tính hợp lệ của `feature_schema` trước khi tự động đặt `runtime_compatible = true` trong model card.
- **`ai-service/app/fraud/realtime.py` & `ai-service/app/fraud/post_auction.py`:**
  - Cập nhật `load_compatible_artifact_with_reason` kiểm tra `feature_schema` (`name`, `order`, `unit`, `schema_version`) và `runtime_compatible = true`, lưu `last_fallback_reason` và `active_scorer`.
  - Khi nạp mô hình `fraud-runtime-v2`, tự động trích xuất vector 8 đặc trưng qua `extract_ml_runtime_features`; mọi lỗi hoặc lệch schema đều fallback an toàn về `rules-v1` kèm log `WARNING`.
- **`ai-service/app/routers/health.py`:**
  - Thêm endpoint `GET /health/fraud` trả về `activeScorer` (`model_id` hoặc `rules-v1`), `mode`, `schemaVersion` và `lastFallbackReason`.
- **Cấu hình & Tài liệu:**
  - Cập nhật `.env.example`, `docker-compose.yml`, `ai-service/models/README.md`.
  - Thêm `docs/FRAUD_ML_STATUS.md`, `docs/FRAUD_ML_ASSUMPTIONS.md`, `docs/FRAUD_FEATURE_ALIGNMENT.md`, `docs/LIMITATIONS.md`.
  - Thêm bộ kiểm thử `ai-service/tests/test_fraud_ml_runtime.py`.
