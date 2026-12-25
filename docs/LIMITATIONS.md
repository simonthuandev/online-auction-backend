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
