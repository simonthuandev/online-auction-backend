# D01 · Quyết định hợp đồng AI

Bản chốt v1 để Thuận, Khoa và Tuấn triển khai chung. `D01` là tên bảng chốt ngày D1. ID các việc trong lịch là `P01`, `F10`, `R10`, `P02` và `F11`. Khi cần sửa quyết định, cập nhật bảng này và nguồn contract trong cùng PR, với người phụ trách phía cung cấp và phía sử dụng cùng rà soát.

**Repo triển khai và nguồn đối chiếu:** `online-auction-backend`, nhánh `main`, commit `aeba80cca92334d485535434e21abd131f56217f` (PR #72). Bản chốt và [Sheet nhiệm vụ](../Task_Plan_AI.xlsx) được lưu cùng backend. Khi giao task cho model, mở repo này và trỏ tới bản chốt.

## Đối chiếu sau khi backend cập nhật

| Phần | Phát hiện trên backend chính | Quyết định cho AI |
| --- | --- | --- |
| Auction | `GET /api/auctions` có `categoryId`, `minPrice`, `maxPrice`, `sort`. Auction detail/list có `categoryId` tùy chọn và nullable. Migration thêm cột, chưa backfill các phiên cũ. | P04, R14/R15 và P08 ưu tiên trường mới khi có. Nếu thiếu, lấy category từ Product REST. Dùng bộ lọc danh mục như đường nhanh, bổ sung lượt tìm không lọc để vẫn xét được các phiên cũ. |
| Product | Có `specifications` và `appraisal` tùy chọn, cùng các bộ lọc/sắp xếp catalog mới. | TF-IDF v1 vẫn dùng `title`, `description`, `category.name` và `condition`. Khi response thiếu đối tượng `category`, dùng `categoryId` làm tín hiệu danh mục dự phòng. |
| Auth | Có `GET /api/admin/users` cho ADMIN và API hồ sơ public. Danh sách quản trị trả thêm dữ liệu cá nhân, yêu cầu JWT người dùng. | P07 vẫn cần endpoint nội bộ chỉ trả UUID ADMIN hoạt động như bảng REST bên dưới. Thuận phụ trách phía Auth. |
| Notification | Có API đọc tất cả và xóa thông báo. Contract enum vẫn gồm `OUTBID`, `AUCTION_WON`, `AUCTION_ENDED`, `PAYMENT_SUCCESS`. | P07 triển khai consumer/migration và bổ sung `FRAUD_ALERT` vào REST schema. Nguồn trạng thái case là `ai_db`, độc lập với thao tác đọc/xóa thông báo. |
| RabbitMQ và Socket | Bốn JSON event (`bid.placed`, `auction.started`, `auction.ended`, `payment.succeeded`) và `contracts/socket.json` trùng về nội dung với repo kế hoạch. | Giữ các event hiện có cho consumer. Bổ sung `fraud.flagged.v1` và binding theo P05/P07. |
| Order và Payment | Bổ sung trường thời gian, thuộc tính thanh toán và API quản trị COD. | Không phát sinh thay đổi cho AI v1. Khi làm F6, vẫn xác minh `orderId`–`auctionId` qua hợp đồng Order có thẩm quyền. |

Đã sinh lại ba artifact trong thư mục tạm và so với commit backend, tất cả khớp. `npm run contracts:check` trên checkout Windows hiện báo drift vì file sinh sẵn trong cây làm việc có CRLF. Sau khi chuẩn hóa về LF, cả ba file khớp đầu ra generator.

## Việc hoàn thành trong ngày D1

| ID | Owner | Trạng thái | Bằng chứng hoặc điều kiện hoàn thành |
| --- | --- | --- | --- |
| P01 | Tuấn | Done | Bảng quyết định khóa tuyến API, event, quyền, ranh giới dữ liệu, trách nhiệm và mục tiêu đo. Đây là phần chốt bằng tài liệu. |
| F10 | Thuận | Done | Đã chốt mốc chấm, danh sách 9 đặc trưng, cách xử lý thiếu dữ liệu và quy tắc tạo case. Phần viết hàm thuộc F12. |
| R10 | Khoa | Done | Đã chốt nguồn tương tác, điều kiện lọc, fallback và hợp đồng API gợi ý. |
| P02 | Tuấn | Todo | Cần code FastAPI, cấu hình qua env, `/healthz`, `/readyz`, migration runner và điểm kiểm tra JWT. Done khi chạy app và migration trên `ai_db` của môi trường riêng. |
| F11 | Thuận | Blocked | Cần CSV UCI tại `data/uci_shill_bidding.csv`. Sau khi có CSV, chạy EDA và lưu manifest/kết quả thật. |

## Quy ước chung

- UUID cho định danh. UTC ISO 8601 cho thời gian. Tiền là chuỗi số nguyên VND. Dữ liệu về người dùng trong `ai_db` dùng UUID và tín hiệu nghiệp vụ. Ghi chú admin tối đa 500 ký tự, chỉ ghi nhận định nghiệp vụ, tránh thông tin cá nhân.
- API AI xác minh Bearer access token RS256 của Auth, gồm signature, issuer, audience, expiry, `type=access`, UUID `sub` và role. FastAPI kiểm tra role cho cả request qua KrakenD lẫn request trực tiếp. `401` khi thiếu hoặc sai token, `403` khi role không phù hợp. Lỗi từ API AI dùng `{code,message,details?,requestId?}` như envelope hiện có. Client đọc HTTP status khi lỗi đến từ gateway.
- Mục tiêu chạy D9 trên Compose riêng, sau 30 request làm nóng, 300 request đo mỗi route ở mức song song 5. `for-me` và `similar` p95 ≤ 500 ms qua gateway, báo cả tỷ lệ lỗi. Đo p95 bid với AI tắt và bật, cùng cấu hình và tải, mục tiêu mức tăng ≤ 10% so với baseline tắt AI. Dùng các phiên/giá hợp lệ để hai nhóm đo so sánh được. Đây là tiêu chí thử nghiệm. Số liệu thật do T-P02 lưu cùng cấu hình, seed và commit.

## REST v1

| Method và path | Quyền | Input và đầu ra chốt | Owner triển khai |
| --- | --- | --- | --- |
| `POST /api/events` | USER | Bắt buộc `Idempotency-Key` dài 1–128 ký tự và body `{auctionId,type,occurredAt}`. `type=view\|watch`. Lấy `userId` từ JWT. `202 {eventId,status:"accepted"}` khi nhận. Cùng user/key/body chuẩn hóa trả lại kết quả cũ, cùng key khác body trả `409`. Body hoặc thời điểm tương lai quá 5 phút trả `400`. | Khoa, R13 |
| `GET /api/recommendations/for-me` | USER | `limit` mặc định 10, từ 1–50. `200 {items:[{auctionId,score}],source}`. `source=hybrid\|cold_start\|fallback`. Điểm 0–1. Mảng rỗng hợp lệ. | Khoa, R16 |
| `GET /api/auctions/{id}/similar` | USER | `{id}` UUID, cùng `limit` và dạng response. `source=content\|fallback`. Loại phiên nguồn. `404` khi xác nhận Auction không tồn tại, `503` khi metadata nguồn không sẵn sàng do lỗi upstream. | Khoa, R16 |
| `GET /api/admin/fraud/cases` | ADMIN | `status=PENDING\|CONFIRMED\|DISMISSED` tùy chọn, `page=1`, `pageSize=20`, tối đa 100 mỗi trang. `200 {items,page,pageSize,total}`. Xếp theo `createdAt DESC, id DESC`. | Thuận, F18 |
| `GET /api/admin/fraud/cases/{id}` | ADMIN | `200 CaseDetail`, `404` nếu case không tồn tại. | Thuận, F18 |
| `PATCH /api/admin/fraud/cases/{id}` | ADMIN | `{status,note}` với `status=CONFIRMED\|DISMISSED` và ghi chú đã trim dài 1–500 ký tự. `200 CaseDetail`, `404` nếu thiếu case, `409` nếu đã có quyết định khác. Gửi lại đúng actor, status và note trả bản ghi cũ. Kiểm tra chuyển trạng thái nguyên tử. | Thuận, F18 |
| `GET /api/admin/fraud/cases/stats` | ADMIN | `200 {pending,confirmed,dismissed}` tính từ `FraudCase`. Đăng ký `/stats` trước `/{id}`. | Thuận, F18 |
| `GET /internal/auth/notification/admin-recipients` | Nội bộ, `x-service-key` của Notification | `200 {userIds:[UUID]}` gồm ADMIN đang hoạt động tại thời điểm gọi, không lộ email/tên. Auth sở hữu truy vấn. Khai báo trong OpenAPI Auth theo quyền internal. | Thuận sở hữu Auth, Tuấn tích hợp P07 |

`CaseSummary` gồm `{id,auctionId,bidderId,status,score,modelVersion,createdAt}`. `CaseDetail` bổ sung `{stage,reasons,features,reviewedBy,reviewedAt,note}`. `stage` là `realtime` hoặc `post_auction` của điểm mới nhất dùng hiển thị. Ba trường duyệt là `null` cho case mới. `reasons` là danh sách tối đa ba mã lý do theo thứ tự ảnh hưởng, `features` là object với tên đã chốt và giá trị số hoặc `null`. ID không tồn tại trả `404`, UUID sai định dạng trả `400`.

## Event và quyền sở hữu dữ liệu

| Nguồn | Quyết định | Nội dung triển khai |
| --- | --- | --- |
| `bid.placed.v1` | Dùng `bidTime` để chấm realtime, `newBidderId` để ghi tương tác `bid`. | Dùng `eventId` chống trùng. Tra `sellerId`, `startingPrice` và lịch phiên từ projection/Auction REST. |
| `auction.started.v1` và `auction.ended.v1` | Bổ sung metadata, chốt điểm sau phiên và ghi `won` khi có `winnerId`. | Dùng `endedAt` cho điểm hậu phiên. `won` là thắng phiên; khi huấn luyện lại phải xác minh giao dịch thật qua hợp đồng Order. |
| `fraud.flagged.v1` | Event name `fraud.flagged`, `schemaVersion=1`, `producer=ai`, `aggregateId=caseId`, `aggregateVersion=1` cho lần tạo case. Routing key `fraud.flagged` trên `ai_exchange`. | Envelope theo các event hiện có. Payload bắt buộc `{caseId,auctionId,bidderId,score,reasons,modelVersion,flaggedAt}`. `score` từ 0 đến 1. Ghi outbox cùng transaction với case và relay sau commit. Notification nhận vào queue hiện có với binding bổ sung. |
| Danh sách admin | Notification lấy UUID đang hoạt động từ route nội bộ Auth trước khi tạo thông báo. | Lỗi Auth dùng retry theo platform. Chỉ gửi thông báo chung với `caseId`, thông tin chi tiết và quyết định duyệt giữ ở API ADMIN. Ghi Notification trong transaction của consumer, socket sau commit. |

AI dùng `queue.ai.events` cho ba event Auction, retry 5 giây với tối đa 3 lần retry và có DLQ. `ProcessedEvent`, projection, `FraudScore`, `FraudCase` và outbox tương ứng dùng chung transaction của lần xử lý. Event cũ được bảo vệ bằng phiên bản, còn bid cần lưu theo `eventId` để không mất lịch sử khi đến sai thứ tự. Điểm realtime định danh theo bid event, điểm sau phiên theo event và bidder. Unique `(auctionId,bidderId)` cho case. Cảnh báo chỉ phát khi tạo case lần đầu. Điểm mới có thể cập nhật dấu hiệu hiển thị mà giữ quyết định đã duyệt. Không có hành động tự khóa.

## F10 · Gian lận

Hai mốc chấm là `bidTime` cho realtime và `endedAt` cho hậu phiên. Trong phiên hiện tại chỉ dùng prefix bid tại hoặc trước mốc chấm, dùng thứ tự event/version khi trùng mốc. Lịch sử dùng các phiên kết thúc trước `startTime` của phiên đang xét. Nếu projection thiếu do chưa backfill, biểu diễn là `null` và đánh dấu thiếu dữ liệu. Khi biết chắc mẫu số bằng 0, tỷ lệ quy ước là 0. Không dùng kết quả thắng/thua của chính phiên đang chấm để tính lịch sử.

| Tên trường | Cách tính runtime v1 |
| --- | --- |
| `bidder_tendency` | Số phiên lịch sử bidder tham gia của seller này chia tổng phiên lịch sử bidder tham gia. |
| `bidding_ratio` | Số bid của bidder trong prefix chia tổng bid hợp lệ trong prefix. |
| `successive_outbidding` | Giữ cột để đối chiếu dữ liệu UCI. Runtime v1 ghi `null` vì Auction từ chối bid mới của người đang dẫn đầu. |
| `last_bidding` | Tiến độ tại bid cuối đã thấy của bidder, `(lastBidAt-startTime)/(endTime-startTime)`, kẹp vào [0,1]. |
| `auction_bids` | Số bid trong prefix chia cho số bid trung bình của các phiên lịch sử cùng category ở cùng tỷ lệ thời lượng. Thiếu đối chứng hoặc trung bình 0 thì `null`. |
| `auction_starting_price` | `startingPrice` theo VND dạng số cho mô hình, lấy từ Auction REST. |
| `early_bidding` | `1` nếu bid đầu đã thấy của bidder trước 25% thời lượng, ngược lại `0`. |
| `winning_ratio` | Số phiên lịch sử bidder thắng chia số phiên lịch sử bidder tham gia. |
| `auction_duration` | Số giây từ `startTime` đến `endTime` theo metadata đã biết tại mốc chấm. |

Chấm v1 chạy luật trước. Tín hiệu thử nghiệm gồm tập trung vào seller (≥ 80% trên ít nhất 5 phiên lịch sử), tần suất bid cao (≥ 50% trên ít nhất 6 bid trong phiên) và thắng ít (≤ 10% trên ít nhất 10 phiên lịch sử). Điểm luật là số tín hiệu đúng chia 3. Tạo case khi có ít nhất hai tín hiệu đúng, hoặc vượt ngưỡng đã hiệu chỉnh của artifact được xác nhận tương thích. Đây là giá trị khởi đầu cần đo. Hậu phiên bổ sung toàn bộ prefix của phiên đã kết thúc, có thể tạo case cho bidder chưa được gắn cờ ở realtime. Giải thích luật dùng các mã tín hiệu đúng. Artifact tương thích dùng tối đa ba lý do từ SHAP.

Huấn luyện UCI bỏ `Record ID`, `Auction ID`, `Bidder ID` khỏi ma trận đầu vào, giữ Auction ID riêng cho GroupKFold. Các trường runtime là đặc trưng tương ứng về ý nghĩa, có khác biệt về cách tính và khả năng quan sát. Chỉ nạp mô hình vào đường xử lý thật khi xác minh schema, đơn vị, mốc thời gian, dữ liệu thiếu và ngưỡng trên dữ liệu tương thích. [Danh mục biến của bộ dữ liệu UCI](https://archive.ics.uci.edu/dataset/562/shill%2Bbidding%2Bdataset).

## R10 · Gợi ý

- `view`, `watch` do demo gửi, `bid` và `won` đến từ broker. Trọng số lần lượt 1, 2, 3, 5, giảm theo `0.5^(tuổi sự kiện theo ngày/14)`. `watch` chỉ tính một lần cho mỗi cặp user/phiên trong v1. Khoảng thời gian lịch sử và lưới trọng số được ghi cùng cấu hình benchmark.
- Ứng viên là `ACTIVE` có `endTime > now` hoặc `PENDING` có `now < startTime ≤ now + 24h`. Bỏ phiên của người dùng, phiên người dùng đã bid, và phiên nguồn với `/similar`. Dùng UUID từ JWT, projection bid đối chiếu với Auction REST khi chưa đủ dữ liệu.
- `for-me` kết hợp nội dung, CF, phổ biến, cấp bách, hợp giá với các thành phần chuẩn hóa 0–1 và trọng số không âm có tổng bằng 1, chọn bằng grid search trên validation của R14/T-R02. `similar` dùng cosine TF-IDF từ title, description, category và condition. Người mới dùng nhóm ứng viên phổ biến. Khi top score hybrid/content dưới `0.15` hoặc thiếu tín hiệu, thử fallback. Đây là ngưỡng khởi đầu cần đánh giá. TTL cache khởi đầu 60 giây, tách UUID, kiểm tra lại ứng viên trước khi trả.
- Khi AI lỗi/timeout, demo chờ tối đa 800 ms cho request AI rồi đọc Auction/Product REST. Lấy `GET /api/auctions?status=ACTIVE&sort=ending_soon` và `GET /api/auctions?status=PENDING&sort=starting_soon` riêng vì Auction nhận một trạng thái mỗi request. Nếu biết danh mục, lấy ứng viên theo `categoryId` trước, rồi bổ sung từ trang không lọc nếu thiếu. Suy ra danh mục cho phiên có `categoryId=null` qua Product REST. Sau khi gộp, ưu tiên cùng danh mục rồi phiên sắp kết thúc, phá hòa bằng UUID. Demo dùng `sellerId` và tra `GET /api/auctions/{id}/bids` theo `page`/`pageSize` để loại phiên đã bid. Nếu không xác nhận được ứng viên đủ điều kiện thì bỏ ứng viên đó. Khi nguồn dự phòng lỗi, hiển thị danh sách trống. Bid tiếp tục chạy theo luồng hiện tại.

## Thứ tự triển khai để tránh sửa trùng file

| Việc | Owner | Phạm vi code cần làm |
| --- | --- | --- |
| P02, D1 | Tuấn | Khung FastAPI và migration trong `ai-service/`. Kiểm tra readiness với DB và schema đã migrate, health phản ánh tiến trình app. |
| P05, D4 | Tuấn | Sở hữu PR nguồn `fraud.flagged.v1`, relay AI và topology/binding. `eventSchemas()` đọc file JSON tự động, còn binding AI vẫn cần khai báo. Giữ `enqueueEvent` hiện tại cho producer Nest và relay riêng ở Python. |
| P06, D5 | Tuấn | Sở hữu PR `contracts/openapi/ai.json` và nguồn generator/gateway. `catalog.mjs` đang liệt kê cố định sáu service, cho nên cần cho gateway đọc thêm AI mà giữ danh sách sáu service Nest cho tác vụ build/migrate hiện tại. Dùng cùng đường dẫn public cho FastAPI và gateway. |
| P07, D6 | Tuấn, phối hợp Thuận | Tuấn sở hữu Notification và migration `FRAUD_ALERT`. Thuận cung cấp route nội bộ Auth trong cùng đầu việc tích hợp; thống nhất owner từng file. |
| F12/F15/F17/F18 và R13/R16 | Thuận và Khoa | Thuận viết phần fraud, Khoa viết phần recommend. Mỗi người sở hữu module và migration nghiệp vụ của mình. Đề xuất đổi trường qua Tuấn để hợp đồng chỉ có một PR sửa tại một thời điểm. |

Các PR thay hợp đồng sửa nguồn trong `contracts/openapi/` hoặc `contracts/events/`, chạy `npm run contracts:generate` và `npm run contracts:check`. Ghi thay đổi nền tảng vào `docs/CHANGELOG_AI.md`. Với thay đổi dùng chung, chạy build/typecheck cả sáu service và integration smoke bằng Compose project/env riêng.
