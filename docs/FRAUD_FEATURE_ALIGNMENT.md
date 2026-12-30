# Bảng kiểm kê & Chuẩn hóa 9 đặc trưng gian lận (`docs/FRAUD_FEATURE_ALIGNMENT.md`)

Tài liệu kiểm kê 9 đặc trưng mục tiêu từ tập UCI Shill Bidding (`data/uci_shill_bidding.csv`, 6.321 dòng) so với biểu diễn runtime trong `ai-service/app/fraud/features.py`, cùng quyết định chuẩn hóa dùng chung cho cả huấn luyện và suy luận.

## 1. Thống kê `describe()` của `data/uci_shill_bidding.csv`

Chạy bằng `pandas.read_csv('data/uci_shill_bidding.csv').describe()`:

| Cột UCI | Count | Mean | Std | Min | 25% | 50% | 75% | Max |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `Bidder_Tendency` | 6321 | 0.142541 | 0.197084 | 0.000000 | 0.027027 | 0.062500 | 0.166667 | 1.000000 |
| `Bidding_Ratio` | 6321 | 0.127670 | 0.131530 | 0.011765 | 0.043478 | 0.083333 | 0.166667 | 1.000000 |
| `Successive_Outbidding` | 6321 | 0.103781 | 0.279698 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 1.000000 |
| `Last_Bidding` | 6321 | 0.463119 | 0.380097 | 0.000000 | 0.047928 | 0.440937 | 0.860363 | 0.999900 |
| `Auction_Bids` | 6321 | 0.231606 | 0.255252 | 0.000000 | 0.000000 | 0.142857 | 0.454545 | 0.788235 |
| `Starting_Price_Average` | 6321 | 0.472821 | 0.489912 | 0.000000 | 0.000000 | 0.000000 | 0.993593 | 0.999935 |
| `Early_Bidding` | 6321 | 0.430683 | 0.380785 | 0.000000 | 0.026620 | 0.360104 | 0.826761 | 0.999900 |
| `Winning_Ratio` | 6321 | 0.367731 | 0.436573 | 0.000000 | 0.000000 | 0.000000 | 0.851852 | 1.000000 |
| `Auction_Duration` | 6321 | 4.615093 | 2.466629 | 1.000000 | 3.000000 | 5.000000 | 7.000000 | 10.000000 |

---

## 2. Kiểm kê chi tiết & Quyết định cho từng đặc trưng

| # | Đặc trưng | Định nghĩa & Hàm tính ở runtime (`file:dòng`) | Đơn vị / Thang đo (UCI vs Runtime v1) | Mức lệch | QUYẾT ĐỊNH |
| --- | --- | --- | --- | --- | --- |
| 1 | `bidder_tendency` | Tỷ lệ số phiên lịch sử của bidder với cùng seller hiện tại trên tổng số phiên lịch sử đã kết thúc trước `startTime`.<br>Hàm: `extract_runtime_features` (`ai-service/app/fraud/features.py:488-503`) | UCI: `ratio [0, 1]`<br>Runtime v1: `ratio [0, 1]` | Khớp ngữ nghĩa & thang đo | **Giữ nguyên** (`ratio_[0,1]`, mặc định `0.0` nếu chưa có lịch sử) |
| 2 | `bidding_ratio` | Tỷ lệ số lượt đặt giá của bidder trên tổng số lượt đặt giá hợp lệ trong prefix tới `as_of`.<br>Hàm: `extract_runtime_features` (`ai-service/app/fraud/features.py:505-509`) | UCI: `ratio [0, 1]`<br>Runtime v1: `ratio [0, 1]` | Khớp ngữ nghĩa & thang đo | **Giữ nguyên** (`ratio_[0,1]`, mặc định `0.0` nếu prefix rỗng) |
| 3 | `successive_outbidding` | Kiểm tra bidder tự vượt giá chính mình liên tiếp.<br>Hàm: `extract_runtime_features` (`ai-service/app/fraud/features.py:511-514`) | UCI: `{0, 0.5, 1}`<br>Runtime v1: luôn `None` | Vô nghĩa ở runtime | **BỎ HẲN** ở cả huấn luyện lẫn suy luận. Luật `auction-service` (`apps/auction-service/src/auction/bid/auction-bid.domain.ts:59-66`) ném `409 Conflict` (`Current highest bidder cannot bid again`), nên không bao giờ xảy ra. |
| 4 | `last_bidding` | Tiến độ thời gian của lượt đặt giá cuối cùng của bidder: `(lastBidAt - startTime) / duration`.<br>Hàm: `extract_runtime_features` (`ai-service/app/fraud/features.py:516-524`) | UCI: `progress [0, 1]`<br>Runtime v1: `progress [0, 1]` | Khớp ngữ nghĩa & thang đo | **Giữ nguyên** (`progress_ratio_[0,1]`, không `null` khi có bid) |
| 5 | `auction_bids` | Tỷ lệ tổng số bid của phiên tới `as_of` chia cho trung bình số bid của các phiên cùng danh mục tại cùng tỷ lệ thời gian trôi qua.<br>Hàm: `_compute_auction_bids_ratio` (`ai-service/app/fraud/features.py:357-409`, gọi ở `:526-536`) | UCI: chuẩn hóa `[0, 1]`<br>Runtime v1: `ratio_vs_category_peer_mean` `[0, +∞)` hoặc `None` nếu thiếu peer | Lệch thang đo & có thể `None` | **Chuẩn hóa về biểu diễn chuẩn dùng chung (`log1p_peer_ratio` / `ratio_vs_category_peer_mean`):** giữ tỷ số `prefix_total_bids / mean_peer_bids` (kẹp `[0, 10.0]`), fallback về `1.0` nếu chưa có baseline danh mục để đảm bảo không `null`. |
| 6 | `auction_starting_price` | Giá khởi điểm của phiên.<br>Hàm: `_parse_positive_vnd` (`ai-service/app/fraud/features.py:239-248`, gọi ở `:538-541`) | UCI: chuẩn hóa `[0, 1]`<br>Runtime v1: số nguyên VNĐ (`10^5`–`10^9`) | Lệch thang đo rất lớn (`scale_mismatch`) | **Chuẩn hóa về biểu diễn chuẩn dùng chung (`log1p_vnd`):** `math.log1p(starting_price_vnd)` (mặc định `0.0` nếu thiếu), đưa về dải liên tục ổn định (~`11.5–21.0`) dùng chung cho cả train và runtime. |
| 7 | `early_bidding` | Thời điểm đặt giá đầu tiên của bidder trong phiên.<br>Hàm: `extract_runtime_features` (`ai-service/app/fraud/features.py:543-552`) | UCI: `progress [0, 1]` liên tục<br>Runtime v1: nhị phân `{0.0, 1.0}` (`< 25%`) | Lệch biểu diễn (`scale_mismatch`) | **Chuẩn hóa về biểu diễn chuẩn dùng chung (`progress_ratio_[0,1]`):** tính `(first_bid_time - start_time) / duration` kẹp `[0.0, 1.0]`, giữ nguyên thông tin liên tục thay vì cắt ngưỡng nhị phân. |
| 8 | `winning_ratio` | Tỷ lệ số phiên lịch sử bidder thắng trên tổng số phiên lịch sử đã tham gia.<br>Hàm: `extract_runtime_features` (`ai-service/app/fraud/features.py:554-567`) | UCI: `ratio [0, 1]`<br>Runtime v1: `ratio [0, 1]` | Khớp ngữ nghĩa & thang đo | **Giữ nguyên** (`ratio_[0,1]`, mặc định `0.0` nếu chưa có lịch sử) |
| 9 | `auction_duration` | Tổng thời lượng phiên đấu giá (`endTime - startTime`).<br>Hàm: `extract_runtime_features` (`ai-service/app/fraud/features.py:433-437, 569-571`) | UCI: số ngày (`1..10`)<br>Runtime v1: số giây (`seconds`) | Lệch đơn vị (`days` vs `seconds`) | **Chuẩn hóa về biểu diễn chuẩn dùng chung (`hours`):** `duration_seconds / 3600.0` (đơn vị giờ, không `null` với phiên hợp lệ), dùng thống nhất ở cả huấn luyện và suy luận. |

---

## 3. Schema chuẩn cho ML Runtime (`fraud-runtime-v2`)

Sau khi loại bỏ `successive_outbidding` và chuẩn hóa 4 đặc trưng còn lại, vector đặc trưng chuẩn dùng chung giữa pipeline huấn luyện và suy luận (`extract_ml_runtime_features` trong `ai-service/app/fraud/features.py`) gồm **đúng 8 đặc trưng không-null** theo thứ tự cố định:

1. `bidder_tendency` (`ratio_[0,1]`)
2. `bidding_ratio` (`ratio_[0,1]`)
3. `last_bidding` (`progress_ratio_[0,1]`)
4. `auction_bids` (`ratio_vs_category_peer_mean`)
5. `auction_starting_price` (`log1p_vnd`)
6. `early_bidding` (`progress_ratio_[0,1]`)
7. `winning_ratio` (`ratio_[0,1]`)
8. `auction_duration` (`hours`)

**Schema version:** `"fraud-runtime-v2"`
**Ghi chú:** Hàm `extract_runtime_features` cũ vẫn giữ nguyên 9 trường để `rules-v1` và các unit test hiện tại hoạt động bình thường; hàm chuẩn hóa dùng chung `extract_ml_runtime_features` (hoặc `to_ml_feature_vector`) biến đổi trực tiếp từ cùng nguồn dữ liệu sự kiện/projection sang vector 8 đặc trưng không-null dùng chung cho cả script huấn luyện và suy luận ML.
