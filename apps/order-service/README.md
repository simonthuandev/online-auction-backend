# Order Service

Owner: **a Thi**. Cổng mặc định **3004**. Database **order_db**, role **order_app**. Models: **Order**. Chỉ service này được truy cập database/Prisma Client tương ứng.

## Nhận việc và chạy

Đọc [README root](../../README.md), [hướng dẫn bàn giao](../../docs/platform-handover.md) và [AGENTS.md](../../AGENTS.md). Setup chung tạo credential, khóa, kết nối và migration. Không cần tự khai báo KrakenD, queue hoặc Redis adapter.

```bash
# Tại root repo, sau quickstart
 docker compose logs -f order-service
 npm run db:generate -- order-service
 npm run db:migrate:dev -- order-service descriptive_change
 npm run db:migrate:deploy -- order-service
 npm run start:order
```

Script start riêng chạy trên host; phải dừng container cùng service trước để tránh trùng cổng. Khi muốn full host mode, dùng infra:up và start:all theo README root. Schema đổi cần generate client và rebuild Docker image của service.

## Hợp đồng HTTP

Nguồn chính: [OpenAPI](../../contracts/openapi/order.json). Dev cung cấp `GET /openapi.json`. Internal routes không được publish qua gateway. `x-backend-path` trong OpenAPI là URL trực tiếp của service; public path trong bảng là URL gateway.

| Method/path | operationId đăng ký handler | Auth/role | Trạng thái |
|---|---|---|---|
| `GET /api/order/health` | `order_get__api_order_health` | public  | completed |
| `GET /internal/order/dependencies` | `order_get__internal_order_dependencies` | internal  | completed |
| `GET /api/orders` | `order_get__api_orders` | bearer  | implemented |
| `GET /api/orders/{id}` | `order_get__api_orders_id` | bearer  | implemented |
| `GET /internal/orders/{id}/payment-context` | `order_get__internal_orders_id_payment-context` | internal  | implemented |

Completed/implemented là code thật. Planned trả 501 khi chưa đăng ký handler. Demo internal chỉ bật dev/test và ghi PlatformProbe, chưa thay đổi bảng nghiệp vụ. Ownership phải kiểm tra trong handler, không chỉ dựa role.

### Ví dụ HTTP & Event Contract

#### 1. Danh sách đơn hàng của người dùng (`GET /api/orders`)
Chỉ trả về các đơn hàng mà người gọi là `buyerId` hoặc `sellerId`, hỗ trợ `page`, `pageSize` và lọc `status` (`PENDING_PAYMENT`, `PAID`, `CANCELLED`, `COMPLETED`), sắp xếp ổn định theo `createdAt desc, id desc`.

```http
GET /api/orders?page=1&pageSize=20&status=PENDING_PAYMENT HTTP/1.1
Host: localhost:8080
Authorization: Bearer <accessToken>
```

Response 200:
```json
{
  "items": [
    {
      "id": "50000000-0000-4000-8000-000000000001",
      "auctionId": "20000000-0000-4000-8000-000000000001",
      "productId": "30000000-0000-4000-8000-000000000001",
      "buyerId": "10000000-0000-4000-8000-000000000003",
      "sellerId": "10000000-0000-4000-8000-000000000002",
      "totalAmount": "150000",
      "currency": "VND",
      "status": "PENDING_PAYMENT",
      "productTitle": "Vintage Mechanical Watch",
      "productThumbnail": "https://example.com/watch.jpg",
      "paymentId": null,
      "paidAt": null,
      "createdAt": "2026-11-12T10:00:01.000Z",
      "updatedAt": "2026-11-12T10:00:01.000Z"
    }
  ],
  "page": 1,
  "pageSize": 20,
  "total": 1
}
```

#### 2. Chi tiết đơn hàng (`GET /api/orders/{id}`)
Chỉ `buyerId` hoặc `sellerId` của đơn được phép đọc; người dùng khác hoặc không tồn tại đều trả `404 Not Found` (tránh lộ ID đơn hàng).

#### 3. Ngữ cảnh thanh toán nội bộ (`GET /internal/orders/{id}/payment-context`)
Route nội bộ bảo vệ bằng `INTERNAL_PAYMENT_KEY` (`x-service-key`), không xuất bản qua KrakenD Gateway:
- Order không tồn tại → `404 Not Found`.
- Order không ở trạng thái `PENDING_PAYMENT` → `409 Conflict`.

Response 200:
```json
{
  "orderId": "50000000-0000-4000-8000-000000000001",
  "buyerId": "10000000-0000-4000-8000-000000000003",
  "sellerId": "10000000-0000-4000-8000-000000000002",
  "amount": "150000",
  "currency": "VND",
  "status": "PENDING_PAYMENT"
}
```

#### 4. Consumers (`queue.order.events`)
- `auction.ended`: khi `winnerId` và `finalPrice` khác `null` và `currency === 'VND'`, tạo đơn `PENDING_PAYMENT` idempotent bằng `INSERT ... ON CONFLICT ("auctionId") DO NOTHING` trong transaction cùng `ProcessedEvent`. Không có winner thì bỏ qua an toàn.
- `payment.succeeded`: đối chiếu `buyerId === payload.userId`, `totalAmount === payload.amount` và `currency === payload.currency`. Nếu sai lệch hoặc Order `CANCELLED` → ném `PermanentMessageError` để chuyển DLQ; nếu Order chưa kịp tạo → ném `Error` để retry; hợp lệ thì cập nhật `status = 'PAID'`, `paymentId`, `paidAt`. Trùng cùng `paymentId` → no-op.

## Điểm viết nghiệp vụ

`src/service-handlers.ts` đã được đưa vào module. Đăng ký `HttpHandlers.register(operationId, handler)` và `EventHandlers.register(eventName, handler)` ở đây, rồi delegate tới application service/repository của bạn. HTTP validation, token và role đã chạy trước handler.

Ví dụ pattern (copy operationId đúng từ bảng trên):

```ts
this.http.register('<operationId>', async request => {
  // request.principal.sub là user đã xác thực trên protected endpoint.
  // Gọi application service và trả response đúng OpenAPI.
  return this.application.execute(request);
});
```

Không tạo controller trùng route dispatcher. Có thể tự tổ chức domain/application/repository nội bộ. Consumer phải dùng transaction được truyền vào, không mở transaction riêng để ghi nghiệp vụ.

## Kết nối sẵn có

- PrismaService riêng trong `src/prisma`; schema/migration dưới `prisma/`.
- Platform DB token `PLATFORM_DB`: SQL parameterized và transaction adapter.
- Config, auth, lỗi chuẩn, request ID, health, Redis client và RabbitMQ connection đã tích hợp.
- [Event/Socket catalog](../../docs/events-and-sockets.md) là nguồn routing và room convention.
- Publisher dùng enqueueEvent trong transaction; consumer dùng EventHandlers và ProcessedEvent.
- Auction/Payment có outbox + idempotency table; Product/Order/Notification có inbox dedupe.
- Realtime facade chỉ có server hoạt động trong Auction/Notification; không tạo connection socket mới trong business code.

## Biến môi trường

Service nhận `ORDER_DATABASE_URL`, `ORDER_PORT`, JWT public key/issuer/audience, RABBITMQ_URL, REDIS_URL, CORS_ORIGINS và PLATFORM_ADMIN_KEY. Auth nhận thêm private key/refresh secret. Auction/Product nhận INTERNAL_AUCTION_KEY; Payment/Order nhận INTERNAL_PAYMENT_KEY. Compose chỉ cấp credential cần thiết.

Host entrypoint dùng role riêng từ `ORDER_DB_USER/PASSWORD`; không copy secret vào code. Demo chỉ bật khi PLATFORM_DEMO_ENABLED=true và NODE_ENV khác production.

## Database và migration

[Schema hiện tại](prisma/schema.prisma) và [thiết kế dữ liệu](../../docs/data-model.md). Chỉ thêm migration mới của service mình; không sửa migration đã apply, không dùng db push. Cần giữ các partial unique/check constraint ghi trong SQL. FK xuyên service bị cấm; logical reference chỉ là ID.

## Checklist nghiệp vụ cần làm

- [x] Tạo Order từ auction.ended có winner; giữ auctionId unique.
- [x] Chỉ buyer/seller của đơn được đọc.
- [x] payment.succeeded phải khớp buyer, amount, currency trước chuyển PAID.
- [x] Test request hợp lệ/sai quyền/không tồn tại/conflict và response đúng contract.
- [x] Test rollback, retry và event trùng nếu có consumer/producer.
- [x] Cập nhật ví dụ request/event và README khi thêm tính năng.

## Kiểm thử và bàn giao

`npm test` chạy unit/contract tests chung; thêm test nghiệp vụ trong service rồi dùng `npm exec vitest run apps/order-service`. `npm run typecheck`, `npm run lint` và `npm run platform:smoke` kiểm tra toàn nền tảng. Shared contract/common thay đổi phải chạy cả sáu build/typecheck.

Không cần service khác hoàn thiện nghiệp vụ để bắt đầu: dùng fixture và internal demo adapter. HTTP planned 501 là trạng thái chờ code, không phải lỗi Docker. Dừng demo khi kiểm thử business flow thật để không nhầm fixture với dữ liệu thật.
