# Khảo sát repo cho phần AI

Đối chiếu bản mô tả đính kèm với `README.md`, `docs/platform-handover.md`, README của các service liên quan, mã nguồn và contract trong repo. Bản bàn giao nền tảng mô tả giai đoạn cũ còn fixture. Repo hiện đã có handler nghiệp vụ như bid, vòng đời phiên và thông báo.

Nguồn backend chính đã rà là `online-auction-backend` tại `main:aeba80c` (PR #72). Xem bảng thay đổi sau cập nhật trong [bản chốt D01](D01_CONTRACT_DECISIONS.md#đối-chiếu-sau-khi-backend-cập-nhật).

## Cấu trúc hiện tại

- `apps/` có Auth, Product, Auction, Order, Payment và Notification. Mỗi service quản lý DB và Prisma Client riêng. Phần FastAPI dự kiến ở `ai-service/` với `ai_db` riêng.
- `contracts/openapi/` và `contracts/events/` là nguồn hợp đồng. KrakenD và kiểu TypeScript được sinh từ nguồn. Socket.IO của Auction và Notification chạy trong service tương ứng. Compose định nghĩa stack chạy và cấu hình dev riêng.
- Chưa tìm thấy frontend ứng dụng trong repo hiện tại. Kế hoạch dùng trang demo tĩnh cho hai khối gợi ý và màn hình admin duyệt cảnh báo.

## Hợp đồng và nguồn dữ liệu

| Nguồn hiện có | Payload hoặc trường chính | Dùng cho AI |
| --- | --- | --- |
| `bid.placed.v1` | `auctionId`, `productId`, `productTitle`, `newBidderId`, `previousBidderId`, `currentPrice`, `currency`, `bidTime` | Dùng `bidTime` làm mốc chấm tại thời điểm bid. Tra `sellerId` và lịch phiên qua projection hoặc REST Auction do payload bid chưa có các trường đó. |
| `auction.started.v1` | `auctionId`, `productId`, `sellerId`, `startTime`, `endTime` | Tính thời lượng theo `endTime - startTime`. API danh sách Auction bổ sung phiên `PENDING`, bootstrap và phục hồi metadata khi thiếu event. |
| `auction.ended.v1` | `auctionId`, `productId`, `productTitle`, `productThumbnail`, `sellerId`, `winnerId`, `finalPrice`, `currency`, `endedAt` | Khởi chạy tầng chấm sau phiên, ghi `won` nếu `winnerId` có giá trị. Dùng projection/REST cho lịch phiên. Có người thắng chưa đủ để xác nhận giao dịch đã thanh toán. |
| `payment.succeeded.v1` | `paymentId`, `orderId`, `userId`, `amount`, `currency`, `paymentMethod`, `transactionId`, `paidAt` | Nếu làm huấn luyện lại, xác minh quan hệ `orderId`–`auctionId` qua hợp đồng Order có thẩm quyền. Payload thanh toán chưa có `auctionId`. |
| `GET /api/products/{id}` | `title`, `description`, `category`, `categoryId`, `condition`, `specifications`, `appraisal` | Dùng bốn tín hiệu TF-IDF đã chốt. Product REST cũng bù danh mục khi thiếu `Auction.categoryId`. |
| `GET /api/auctions`, `GET /api/auctions/{id}` | Trạng thái, giá, `sellerId`, `productId`, `startTime`, `endTime`, `categoryId` tùy chọn/nullable | Tách truy vấn `PENDING`/`ACTIVE`. Dùng `sort=starting_soon` hoặc `sort=ending_soon` tương ứng và lọc theo danh mục khi có. |
| `GET /api/auctions/{id}/bids` | `bidderId` và phân trang `page`, `pageSize` | Dùng để loại phiên đã bid khi projection AI không khả dụng hoặc chưa đầy đủ. |

Envelope event dùng `eventId`, `eventName`, `schemaVersion`, `occurredAt`, `producer`, `aggregateId`, `aggregateVersion`, `correlationId`. Tiền theo hợp đồng hiện tại là chuỗi số nguyên VND. Chưa thấy nguồn watchlist hoặc thu nhận `view`/`watch` tương ứng. Đề xuất nhận `view`/`watch` từ demo qua `POST /api/events`, lấy UUID người dùng từ JWT; lấy `bid`/`won` từ RabbitMQ. Chốt việc đếm watch lặp hoặc bỏ theo dõi trong D1.

## Điểm nối đề xuất cho D1

1. Chốt 7 API AI và event `fraud.flagged.v1`, quyền USER/ADMIN, timeout và tuyến dự phòng. Khai báo ở nguồn hợp đồng và kiểm tra generator hỗ trợ FastAPI. Khi đổi contract, chạy `npm run contracts:generate` và `npm run contracts:check`.
2. Tái sử dụng event hiện có. Chỉ thêm trường tùy chọn nếu có nhu cầu mà REST/projection chưa đáp ứng, cùng fixture payload cũ. Tránh gọi AI đồng bộ trong luồng bid.
3. Ghi `ProcessedEvent`, projection, điểm/case và outbox trong transaction của `ai_db` theo từng lần xử lý. Notification nhận `fraud.flagged` trong handler do chính nó sở hữu và ghi thông báo `FRAUD_ALERT` cho ADMIN. Chốt cách lấy tập UUID admin qua Auth theo hợp đồng.
4. Chạy integration bằng Compose project và env riêng. Ghi từng đổi ở nền tảng vào `docs/CHANGELOG_AI.md`.
