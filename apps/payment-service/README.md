# Payment Service

Owner: **a Thi**. Cổng mặc định **3005**. Database **payment_db**, role **payment_app**. Models: **Payment, PaymentAttempt**. Chỉ service này được truy cập database/Prisma Client tương ứng.

## Nhận việc và chạy

Đọc [README root](../../README.md), [hướng dẫn bàn giao](../../docs/platform-handover.md) và [AGENTS.md](../../AGENTS.md). Setup chung tạo credential, khóa, kết nối và migration. Không cần tự khai báo KrakenD, queue hoặc Redis adapter.

```bash
# Tại root repo, sau quickstart
 docker compose logs -f payment-service
 npm run db:generate -- payment-service
 npm run db:migrate:dev -- payment-service descriptive_change
 npm run db:migrate:deploy -- payment-service
 npm run start:payment
```

Script start riêng chạy trên host; phải dừng container cùng service trước để tránh trùng cổng. Khi muốn full host mode, dùng infra:up và start:all theo README root. Schema đổi cần generate client và rebuild Docker image của service.

## Hợp đồng HTTP

Nguồn chính: [OpenAPI](../../contracts/openapi/payment.json). Dev cung cấp `GET /openapi.json`. Internal routes không được publish qua gateway. `x-backend-path` trong OpenAPI là URL trực tiếp của service; public path trong bảng là URL gateway.

| Method/path | operationId đăng ký handler | Auth/role | Trạng thái |
|---|---|---|---|
| `GET /api/payment/health` | `payment_get__api_payment_health` | public  | completed |
| `GET /internal/payment/dependencies` | `payment_get__internal_payment_dependencies` | internal  | completed |
| `POST /api/payments` | `payment_post__api_payments` | bearer USER,SELLER | implemented |
| `POST /api/payments/{id}/cod/confirm` | `payment_post__api_payments_id_cod_confirm` | bearer ADMIN | implemented |
| `GET /api/payments/order/{orderId}` | `payment_get__api_payments_order_orderId` | bearer  | implemented |
| `GET /api/payments/vnpay/ipn` | `payment_get__api_payments_vnpay_ipn` | public  | implemented |
| `GET /api/payments/vnpay/return` | `payment_get__api_payments_vnpay_return` | public  | implemented |

> **Lưu ý nghiệp vụ**: Gọi lại `POST /api/payments` sau khi Order đã chuyển sang trạng thái `PAID` có thể nhận về mã phản hồi `409 Conflict`.

Completed/implemented là code thật. Planned trả 501 khi chưa đăng ký handler. Demo internal chỉ bật dev/test và ghi PlatformProbe, chưa thay đổi bảng nghiệp vụ. Ownership phải kiểm tra trong handler, không chỉ dựa role.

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

Service nhận `PAYMENT_DATABASE_URL`, `PAYMENT_PORT`, JWT public key/issuer/audience, RABBITMQ_URL, REDIS_URL, CORS_ORIGINS và PLATFORM_ADMIN_KEY. Auth nhận thêm private key/refresh secret. Auction/Product nhận INTERNAL_AUCTION_KEY; Payment/Order nhận INTERNAL_PAYMENT_KEY. Compose chỉ cấp credential cần thiết.

Host entrypoint dùng role riêng từ `PAYMENT_DB_USER/PASSWORD`; không copy secret vào code. Demo chỉ bật khi PLATFORM_DEMO_ENABLED=true và NODE_ENV khác production.

## Database và migration

[Schema hiện tại](prisma/schema.prisma) và [thiết kế dữ liệu](../../docs/data-model.md). Chỉ thêm migration mới của service mình; không sửa migration đã apply, không dùng db push. Cần giữ các partial unique/check constraint ghi trong SQL. FK xuyên service bị cấm; logical reference chỉ là ID.

## Phương thức thanh toán đã chốt

Chỉ có `COD` (tiền mặt khi nhận hàng) và `VNPAY`; đây là giá trị dùng thống nhất trong Prisma, REST và event contract.

- COD: tạo payment/attempt đang chờ; không tự đánh dấu SUCCESS khi buyer chọn phương thức. Luồng xác nhận thu tiền COD được thực hiện qua `POST /api/payments/{id}/cod/confirm` (chỉ dành cho `ADMIN`). Sau khi xác nhận hợp lệ, cập nhật trạng thái `SUCCESS` và enqueue `payment.succeeded` cùng local transaction; `transactionId` dùng mã biên nhận nội bộ (`COD-${attempt.providerReference}`).
- VNPay: xác minh checksum/ref/amount ở IPN trước khi ghi nhận thành công. Return URL chỉ phục vụ hiển thị; không tin trạng thái do client gửi.

### Thanh toán VNPay Sandbox & IPN/Return (`[PAY-04]`)

- **Cấu hình môi trường (`payment-service`):**
  - `VNPAY_TMN_CODE`, `VNPAY_HASH_SECRET`, `VNPAY_PAY_URL` (Sandbox: `https://sandbox.vnpayment.vn/paymentv2/vpcpay.html`), `VNPAY_RETURN_URL` (ví dụ `http://localhost:8080/api/payments/vnpay/return`).
  - Mặc định để rỗng trong `.env.example`/`setup.mjs`; khi thiếu bất kỳ biến nào, `POST /api/payments` với `paymentMethod: "VNPAY"` trả `501 FEATURE_NOT_IMPLEMENTED` **trước khi** tạo attempt trong DB.
- **Sinh URL thanh toán (`POST /api/payments` với `paymentMethod: "VNPAY"`):**
  - `vnp_Amount` = `amount * 100` (tính bằng `BigInt`), `vnp_TxnRef` = `attempt.providerReference`, `vnp_CreateDate` / `vnp_ExpireDate` theo múi giờ **GMT+7** (`YYYYMMDDHHmmss`), sắp xếp khóa `vnp_*` theo thứ tự ASCII, encode space thành `+`, ký `HMAC-SHA512` bằng `VNPAY_HASH_SECRET`.
- **Server-to-server IPN (`GET /api/payments/vnpay/ipn`):**
  - Nguồn xác nhận duy nhất, **luôn trả HTTP `200`** theo chuẩn `{ "RspCode", "Message" }`:
    - `00`: Xác nhận thành công (hoặc ghi nhận thất bại `vnp_ResponseCode !== '00'` → attempt `FAILED`, Payment giữ `PENDING` để thử lại).
    - `01`: Không tìm thấy attempt theo `vnp_TxnRef`.
    - `02`: Attempt đã được xác nhận trước đó (idempotent), hoặc Payment đã `SUCCESS` từ attempt khác (ghi nhận attempt kèm `manualRefundRequired: true`, **không** phát event thứ hai).
    - `04`: `vnp_Amount` không khớp `Payment.amount * 100`.
    - `97`: Chữ ký `vnp_SecureHash` không hợp lệ (so sánh constant-time `timingSafeEqual`).
    - `99`: Thiếu cấu hình, sai tham số hoặc lỗi hệ thống không mong muốn.
  - Khi thành công (`00`): hỗ trợ cả callback trễ sau khi attempt bị đánh dấu `EXPIRED`; chuyển đổi `vnp_PayDate` (GMT+7) sang UTC, cập nhật `PaymentAttempt` & `Payment` → `SUCCESS` và `enqueueEvent('payment.succeeded')` trong cùng transaction.
- **Return URL (`GET /api/payments/vnpay/return`):**
  - Chỉ xác minh chữ ký `vnp_SecureHash` bằng `timingSafeEqual` để FE/Mobile hiển thị kết quả (`00` / `97` / mã lỗi VNPay); **tuyệt đối không** ghi/sửa database.

```http
GET /api/payments/vnpay/ipn?vnp_Amount=15000000&vnp_PayDate=20261112170500&vnp_ResponseCode=00&vnp_TmnCode=SANDBOX01&vnp_TransactionNo=14009988&vnp_TransactionStatus=00&vnp_TxnRef=a1b2c3d4e5f6&vnp_SecureHash=<hmac_sha512_hex> HTTP/1.1
Host: localhost:8080
```

Response 200:
```json
{
  "RspCode": "00",
  "Message": "Confirm Success"
}
```

### Xác nhận thanh toán COD (`POST /api/payments/{id}/cod/confirm`)

- **Quyền hạn**: Endpoint bảo vệ bằng Bearer token, chỉ cho phép role `ADMIN`. Người dùng không có quyền ADMIN sẽ bị trả `403 Forbidden`.
- **Đầu vào/Đầu ra**: Request không yêu cầu body, `{id}` là Payment ID. Phản hồi thành công `200 OK` với thông tin Payment đã cập nhật trạng thái `SUCCESS`.
- **Xử lý giao dịch**:
  1. Khóa Payment bằng `SELECT ... FOR UPDATE` để chống race condition.
  2. Tìm `PaymentAttempt` phương thức COD đang `PENDING` chưa hết hạn. Nếu đã hết hạn thì đánh dấu `EXPIRED` và trả `409 Conflict`. Nếu không tìm thấy attempt hợp lệ trả `409 Conflict`.
  3. Cập nhật `PaymentAttempt` và `Payment` sang `SUCCESS`. `paidAt` do server gán thời gian hiện tại (`new Date().toISOString()`), `transactionId` gán theo mẫu `COD-${attempt.providerReference}`.
  4. Ghi outbox event `payment.succeeded` (`aggregateId = payment.id`, `aggregateVersion = 1`) trong cùng local transaction.
- **Tính Idempotent**:
  - Nếu gọi lại confirm trên Payment đã `SUCCESS` với COD, hệ thống trả về `200 OK` với Payment hiện tại và **không** phát thêm event thứ hai.

Migration mới `20261026000000_payment_method_cod` đổi nhãn enum cũ `MOCK_GATEWAY` thành `COD`, giữ dữ liệu/ID/status/index và migration foundation. Các attempt demo cũ sẽ đọc ra COD; việc đổi tên không phải bằng chứng thu tiền thật. Áp dụng bằng `npm run db:migrate:deploy -- payment-service`, generate client rồi rebuild các service chịu ảnh hưởng.

Đây là điều chỉnh contract baseline trước bàn giao, không tương thích với payload cũ mang phương thức mock. Cập nhật client cùng Payment/Order/Notification. JSON trong outbox, broker queue/DLQ, probe hoặc biên nhận lịch sử không tự đổi theo enum: kiểm tra dữ liệu demo cũ trước khi replay; không đổi thanh toán giả thành chứng từ thu tiền thật. Không xóa volume để nâng cấp.

## Checklist nghiệp vụ cần làm

- [x] Lấy amount/buyer từ Order, không tin amount client.
- [x] Triển khai COD với xác nhận thu tiền có quyền phù hợp (ADMIN).
- [x] Provider VNPay với IPN xác minh checksum/ref/amount.
- [x] Bảo vệ một pending attempt, success không bị kết quả đến muộn ghi đè.
- [x] Test request hợp lệ/sai quyền/không tồn tại/conflict và response đúng contract.
- [x] Test rollback, retry và event trùng nếu có consumer/producer.
- [x] Cập nhật ví dụ request/event và README khi thêm tính năng.

## Kiểm thử và bàn giao

`npm test` chạy unit/contract tests chung; thêm test nghiệp vụ trong service rồi dùng `npm exec vitest run apps/payment-service`. `npm run typecheck`, `npm run lint` và `npm run platform:smoke` kiểm tra toàn nền tảng. Shared contract/common thay đổi phải chạy cả sáu build/typecheck.

Không cần service khác hoàn thiện nghiệp vụ để bắt đầu: dùng fixture và internal demo adapter. HTTP planned 501 là trạng thái chờ code, không phải lỗi Docker. Dừng demo khi kiểm thử business flow thật để không nhầm fixture với dữ liệu thật.
