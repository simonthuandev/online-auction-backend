# Fraud ML Runtime Assumptions

Tài liệu này ghi lại các giả định hợp lý được chọn khi triển khai mô hình ML chạy thật cho `ai-service` trên nhánh `feat/fraud-ml-runtime`.

1. **Tập đặc trưng chuẩn hóa (`runtime-v2` / 8 đặc trưng):**
   - Loại bỏ hoàn toàn `successive_outbidding` khỏi cả huấn luyện và suy luận vì luật nghiệp vụ của `auction-service` (`apps/auction-service/src/auction/bid/auction-bid.domain.ts:59-66`) cấm người đang dẫn đầu đặt giá liên tiếp, khiến đặc trưng này luôn không khả dụng ở runtime.
   - Giữ lại 8 đặc trưng còn lại với biểu diễn chuẩn dùng chung đặt trong `ai-service/app/fraud/features.py` (`RUNTIME_CANONICAL_FEATURE_NAMES`, schema version `fraud-runtime-v2`).
   - Không để giá trị `null` khi suy luận ML: nếu đặc trưng không thể tính ở runtime (ví dụ phiên chưa có category peer baseline hoặc thiếu giá khởi điểm), áp dụng giá trị mặc định an toàn / `0.0` hoặc cơ chế fallback có kiểm soát được định nghĩa thống nhất trong hàm trích xuất chuẩn, đồng thời đảm bảo cả pipeline huấn luyện và suy luận dùng chung đúng một hàm.

2. **Chuẩn hóa thang đo cho 4 đặc trưng từng bị lệch với UCI:**
   - `auction_bids`: Tỷ số `prefix_total_bids / mean_peer_bids` trong cùng danh mục tại cùng tỷ lệ thời gian trôi qua (có tối thiểu 30 phiên nền cùng danh mục trong mô phỏng; nếu thiếu baseline ở runtime thực tế, fallback về `1.0` — tương đương mức trung bình danh mục — hoặc đánh dấu thiếu tùy chính sách không-null). Ta chọn quy ước không-null bằng `1.0` khi thiếu baseline danh mục để mô hình cây/tuyến tính không nhận `NaN`, và ghi rõ trong `FRAUD_FEATURE_ALIGNMENT.md`.
   - `auction_starting_price`: Chuẩn hóa bằng `log1p(starting_price_vnd)` (logarit tự nhiên của giá khởi điểm VNĐ) để giảm lệch đuôi phải (heavy-tail) và ổn định cho Logistic Regression lẫn mô hình cây.
   - `early_bidding`: Chuẩn hóa về tiến độ thời gian đặt giá đầu tiên `(first_bid_time - start_time) / duration` trong `[0.0, 1.0]` (thay vì nhị phân `{0, 1}` như runtime v1, giúp giàu thông tin hơn và khớp ngữ nghĩa liên tục `[0, 1]` của UCI).
   - `auction_duration`: Chuẩn hóa về `duration_hours = duration_seconds / 3600.0` (hoặc `log1p(duration_seconds / 3600.0)`), thống nhất đơn vị giờ giữa huấn luyện và suy luận.

3. **Định nghĩa nhãn & tài khoản hưởng lợi:**
   - Chỉ gán nhãn `is_shill = 1` cho **bidder thực hiện hành vi đặt giá gian lận** (solo shill hoặc adaptive shill) trong kịch bản.
   - **Tài khoản hưởng lợi (seller / beneficiary)** không nằm trong danh sách bidder của phiên (`auction-service` cấm seller tự đặt giá trên phiên của mình), và ở post-auction scorer chỉ chấm điểm các `bidder_id` có đặt giá trong phiên; do đó tài khoản hưởng lợi không bị gán nhãn `is_shill = 1` ở cấp độ `(auction_id, bidder_id)`. Việc phát hiện thông đồng phía seller là phạm vi riêng ngoài mô hình bidder-level này.

4. **Ngân sách cảnh báo & chọn ngưỡng:**
   - Chọn ngưỡng trên tập **validation** (không dùng tập test) nhằm đạt cân bằng giữa Precision mục tiêu (ví dụ `precision >= 0.80` hoặc tối ưu `F1` trên validation với trọng số lớp `balanced`), phù hợp với việc cảnh báo hậu kiểm cho Admin duyệt (`FraudCase` ở trạng thái `PENDING`, không tự động khóa tài khoản).

5. **Phạm vi chấm điểm runtime:**
   - Cả `RealtimeFraudScorer` (`bid.placed`) và `PostAuctionFraudScorer` (`auction.ended`) đều dùng chung `load_compatible_artifact` và `score_features`. Với hậu kiểm (`auction.ended`), khi điểm ML vượt ngưỡng sẽ gắn cờ `flagged = True`, tạo `FraudCase` và phát `fraud.flagged`.
