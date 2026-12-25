# Bàn giao hệ thống gợi ý đấu giá

D-R01 ghi lại hành vi của API gợi ý, cách đánh giá offline và cách kiểm tra lại các kết quả đã công bố. Xem [giới hạn và số đo](LIMITATIONS.md) khi sử dụng các kết quả này.

## Luồng gợi ý khi chạy hệ thống

`ai-service` đọc phiên và bid từ projection trong `ai_db`. Tương tác `view` và `watch` đi qua `POST /api/events` với USER access token và `Idempotency-Key`. Tín hiệu `bid` và `won` đến từ sự kiện RabbitMQ. Cả hai API gợi ý qua KrakenD lấy UUID người dùng từ `sub` của JWT.

| Route | Cách xếp hạng và giá trị `source` |
| --- | --- |
| `GET /api/recommendations/for-me?limit=10` | `hybrid` kết hợp nội dung, lọc cộng tác, độ phổ biến, mức cấp bách và độ phù hợp về giá. Khi người dùng chưa có tương tác, `cold_start` dùng độ phổ biến giảm theo thời gian. Người dùng đã có tương tác nhưng thiếu tín hiệu cá nhân hóa hoặc điểm hợp lệ cao nhất dưới `0.15` sẽ nhận `fallback`. |
| `GET /api/auctions/{id}/similar?limit=10` | `content` xếp theo cosine giữa các vector TF-IDF từ tên, mô tả, danh mục và tình trạng sản phẩm. Dùng `fallback` khi không có điểm nội dung đủ ngưỡng `0.15` sau khi xác minh ứng viên. Phiên nguồn được loại khỏi danh sách. |

Fallback phía AI ưu tiên danh mục phù hợp, thời điểm kết thúc sớm và UUID để phân xử hòa điểm. Phiên đủ điều kiện là `ACTIVE` còn hiệu lực hoặc `PENDING` mở trong vòng 24 giờ. AI loại phiên do chính người dùng bán, phiên người dùng đã bid và phiên có lịch sử bid không xác minh được. Trước khi trả kết quả mới hoặc lấy từ cache, AI kiểm tra lại dữ liệu phiên và lịch sử bid qua Auction Service. Cache kết quả tồn tại 60 giây trong từng tiến trình và được tách theo người dùng, route, phiên nguồn và số lượng yêu cầu.

Demo P08 còn có fallback phía client qua REST Auction/Product khi lời gọi AI quá 800 ms, gặp lỗi mạng hoặc lỗi phù hợp để thử lại bằng REST. Phản hồi AI thành công với `items: []` là hợp lệ. Xem [hợp đồng D01](D01_CONTRACT_DECISIONS.md), [README của AI service](../ai-service/README.md) và [hướng dẫn chạy demo](demo-runbook.md).

## Phương pháp đánh giá offline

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

## Chạy lại và đối chiếu kết quả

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
