# Hạn chế của Mô hình Gian lận ML Runtime (`docs/LIMITATIONS.md`)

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
