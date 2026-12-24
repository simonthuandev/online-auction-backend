# Demo Runbook — Online Auction Backend (10–15 phút)

Tài liệu này hướng dẫn dựng mới toàn bộ stack từ bản clone sạch, chạy kịch bản demo End-to-End (COD + VNPay Sandbox/Fixture + Resilience) và khung trình bày kiến trúc của từng thành viên.

---

## 1. Chuẩn bị từ clone sạch (2–3 phút)

Yêu cầu máy host: **Node.js 24.x**, **Docker Engine/Desktop (Compose v2 + Buildx)**.

```bash
npm ci
npm run setup:dev
npm run db:generate -- all
docker compose up -d --build
docker compose ps -a
npm run db:seed
npm run platform:check
```

Kiểm tra nhanh trạng thái trước khi bắt đầu demo:
- Toàn bộ 6 service (`auth`, `product`, `auction`, `order`, `payment`, `notification`) + `krakend` + `postgres` + `redis` + `rabbitmq` ở trạng thái `Up (healthy)`.
- Các container `*-migrate`, `db-bootstrap`, `gateway-config` đã thoát với mã `0`.
- `npm run platform:check` trả `200` trên KrakenD (`:8080`) và `/health/ready` của cả 6 service.
- Tài khoản seed trong `.env` (mật khẩu là `SEED_PASSWORD`):
  - `admin@auction.test` (`ADMIN`)
  - `seller@auction.test` (`SELLER`)
  - `bidder@auction.test` (`USER`)
  - `bidder2@auction.test` (`USER`)

---

## 2. Demo 1 — Golden Flow đầy đủ với COD (3–4 phút)

Chạy tự động toàn bộ luồng nghiệp vụ qua KrakenD + Socket.IO + RabbitMQ Outbox:

```bash
npm run platform:e2e
```

Kịch bản thực thi tuần tự 11 bước và xuất báo cáo tại `.local/e2e-report.json`:
1. Kiểm tra health readiness trên Gateway (`:8080`) và từng service.
2. Snapshot số lượng message hiện có trên 3 hàng đợi `.dlq` để đối chiếu sạch cuối bài.
3. Đăng nhập 4 tài khoản seed qua `POST /api/auth/login` và xác minh profile `GET /api/auth/me`.
4. Kết nối Socket.IO:
   - Guest (không token) kết nối `/auctions` thành công, token giả bị từ chối.
   - Bidder 1, Bidder 2, Seller kết nối `/notifications` bằng Access Token RS256.
5. **Product:** Admin tạo Category (`POST /api/categories`); Seller tạo Product ở trạng thái `DRAFT` (`POST /api/products`) → đính kèm ảnh primary và chuyển `READY` (`PATCH /api/products/{id}`).
6. **Auction (`202` + Worker Reservation):** Seller tạo phiên đấu giá (`POST /api/auctions` kèm `Idempotency-Key`, lặp lại key cùng body trả cùng `auctionId`); worker gọi internal reservation sang Product (`RESERVED`), scheduler tự mở phiên `ACTIVE` khi đến `startTime` và phát socket `auction:status_changed`.
7. **Bid & Outbid Realtime:** Bidder 1 đặt `100000` (`201`, socket `auction:bid_updated`); Bidder 2 đặt `110000` (`201`, socket `auction:bid_updated` + Bidder 1 nhận notification `OUTBID`).
8. **Đóng phiên & Tạo đơn:** Khi hết `endTime`, Auction chuyển `ENDED` (winner = Bidder 2, `finalPrice = 110000`), phát event `auction.ended`:
   - Product chuyển `SOLD`.
   - Order sinh đúng **1 đơn** `PENDING_PAYMENT`.
   - Notification phát `AUCTION_WON` cho Bidder 2 và `AUCTION_ENDED` cho Seller.
9. **Thanh toán COD:** Bidder 2 tạo thanh toán `POST /api/payments` (`COD` → `PENDING`) → Admin xác nhận thu tiền `POST /api/payments/{id}/cod/confirm` → Payment `SUCCESS` + phát `payment.succeeded` → Order chuyển `PAID` + Notification `PAYMENT_SUCCESS`.
10. Kiểm tra endpoint VNPay đã được đăng ký (không còn `501` route placeholder).
11. Đối chiếu cả 3 hàng đợi `.dlq` không phát sinh message lỗi mới.

---

## 3. Demo 2 — VNPay Sandbox & Kiểm thử Fixture HMAC-SHA512 (3 phút)

### 3.1. Chế độ mặc định (chưa cấu hình key VNPay)
- Khi 4 biến `VNPAY_*` trong `.env` đang để trống:
  - `POST /api/payments` với `paymentMethod: "VNPAY"` trên đơn hợp lệ trả `501 FEATURE_NOT_IMPLEMENTED` **trước khi** tạo `PaymentAttempt` (không sinh dữ liệu rác).
  - `GET /api/payments/vnpay/return` và `/ipn` đã hoạt động thật (trả HTTP `200 { "RspCode": "99", "Message": "VNPay is not configured" }`).

### 3.2. Bật VNPay Sandbox hoặc chạy demo chữ ký HMAC-SHA512
Điền 4 biến vào `.env`:

```env
VNPAY_TMN_CODE=<mã terminal từ VNPay Sandbox hoặc mã test nội bộ>
VNPAY_HASH_SECRET=<hash secret từ VNPay Sandbox hoặc chuỗi bí mật test>
VNPAY_PAY_URL=https://sandbox.vnpayment.vn/paymentv2/vpcpay.html
VNPAY_RETURN_URL=http://localhost:8080/api/payments/vnpay/return
```

Khởi động lại `payment-service` để nạp biến môi trường mới:

```bash
docker compose up -d payment-service
```

Kiểm chứng nhanh luồng VNPay:
1. Tạo đơn đấu giá mới hoặc tạo payment qua `POST /api/payments` `{ "orderId": "<orderId>", "paymentMethod": "VNPAY" }` (kèm `Idempotency-Key`) → nhận `paymentUrl` đã ký `vnp_SecureHash`, `vnp_Amount = amount * 100`, `vnp_CreateDate` / `vnp_ExpireDate` theo GMT+7.
2. Gọi `GET /api/payments/vnpay/return?...` với chữ ký đúng → trả `{ "RspCode": "00", "Message": "Payment verified" }`; đọc lại `GET /api/orders/{id}` **vẫn là `PENDING_PAYMENT`** (Return URL là read-only).
3. Gửi IPN giả mạo sai chữ ký tới `GET /api/payments/vnpay/ipn?...` → trả HTTP `200 { "RspCode": "97", "Message": "Invalid checksum" }`.
4. Gửi IPN chữ ký đúng với `vnp_ResponseCode=00` & `vnp_TxnRef` của attempt → trả `{ "RspCode": "00", "Message": "Confirm Success" }`, Payment thành `SUCCESS`, `payment.succeeded` đẩy ra Outbox → Order thành `PAID` + Notification `PAYMENT_SUCCESS`.
5. Gửi lặp lại chính IPN đó lần thứ 2 → trả `{ "RspCode": "02", "Message": "Order already confirmed" }`, **không** phát event lần thứ hai.

---

## 4. Demo 3 — Độ bền phân tán (Resilience, Outage & DLQ) (3–4 phút)

Chạy trên stack Compose **tách biệt** với `PLATFORM_DEMO_ENABLED=false` (tuyệt đối không chạm database dev cá nhân):

```bash
# Tạo file env tách biệt (ví dụ .local/.env.integration với cổng 18080, 15432, 16379, 15673... và PLATFORM_DEMO_ENABLED=false)
docker compose --env-file .local/.env.integration -p auction-verify-resilience up -d --build
PLATFORM_ENV_FILE=.local/.env.integration npm run db:seed
PLATFORM_TEST_PROJECT=auction-verify-resilience PLATFORM_ENV_FILE=.local/.env.integration npm run platform:e2e:resilience
```

Script `platform:e2e:resilience` chứng minh 5 tình huống lỗi thực tế:
1. **HTTP Idempotency:** Gửi lặp `Idempotency-Key` trên Auction/Bid/Payment trả kết quả cũ; đổi payload cùng key trả `409 Conflict`.
2. **Dừng `order-service` giữa phiên:** Phiên kết thúc khi `order-service` đang tắt → khi bật lại tự động tiêu thụ event tồn đọng tạo đúng **1 Order**.
3. **Dừng `rabbitmq` khi xác nhận COD:** `POST /api/payments/{id}/cod/confirm` vẫn thành công `200` (Outbox ghi cục bộ cùng transaction), `/health/ready` chuyển `degraded` → khi bật lại RabbitMQ, Outbox Relay tự đẩy `payment.succeeded` để Order thành `PAID`.
4. **Replay event thật & chặn event cũ:** Replay `auction.ended` & `payment.succeeded` không tạo trùng Order/Notification (`ProcessedEvent` dedupe); đẩy lại `auction.started` cũ không kéo ngược Product `SOLD`.
5. **Poison Message & DLQ:** Đẩy event sai số tiền → đi thẳng vào `queue.order.events.dlq` → script kiểm tra và dọn sạch.

Khi thao tác tay với DLQ trên môi trường dev:

```bash
npm run rmq:inspect
npm run rmq:replay -- queue.order.events 1
```

Dọn stack verify tách biệt sau khi xong:

```bash
docker compose --env-file .local/.env.integration -p auction-verify-resilience down
```

---

## Demo bổ sung — Google OAuth (`[EXT-01]`)

### Chế độ mặc định (chưa cấu hình Google OAuth)
- Khi `GOOGLE_CLIENT_ID` trong `.env` đang để trống:
  - `GET /api/auth/google/url` và `POST /api/auth/google` đều trả `501 FEATURE_NOT_IMPLEMENTED` trước khi chạm DB.

### Bật Google OAuth trên local
Điền 3 biến vào `.env` (chỉ được inject vào `auth-service`):

```env
GOOGLE_CLIENT_ID=<client-id.apps.googleusercontent.com>
GOOGLE_CLIENT_SECRET=<client-secret>
GOOGLE_REDIRECT_URI=http://localhost:3000/auth/google/callback
```

Khởi động lại `auth-service` để nạp biến môi trường mới:

```bash
docker compose up -d auth-service
```

Kiểm chứng nhanh:
1. Gọi `GET /api/auth/google/url` (hoặc truyền `?redirectUri=...&state=...`) → trả `200 { "url": "https://accounts.google.com/o/oauth2/v2/auth?..." }`.
2. Gửi `POST /api/auth/google` với `{ "code": "<google_code>", "redirectUri": "http://localhost:3000/auth/google/callback" }` hoặc `{ "idToken": "<google_id_token>" }` → nhận cặp `{ accessToken, refreshToken }` chuẩn nền tảng.
3. Thử đăng nhập Google bằng email của tài khoản Local có sẵn → tự động gắn `googleId`, giữ nguyên `password` & `role`; tài khoản tạo từ Google (`password = null`) sẽ nhận `409 Conflict` khi register Local và `401 Unauthorized` khi login bằng mật khẩu.

---

## Demo bổ sung — Upload ảnh Cloudinary Signed Direct Upload (`[EXT-02]`)

### Chế độ mặc định (chưa cấu hình Cloudinary)
- Khi bất kỳ biến nào trong `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` trong `.env` đang để trống:
  - `POST /api/uploads/cloudinary-signature` trả `501 FEATURE_NOT_IMPLEMENTED` (vẫn giữ kiểm tra phân quyền trước đó: chưa đăng nhập trả `401`, tài khoản `USER` gửi `purpose: "product"` trả `403`).

### Bật Cloudinary trên local
Điền 4 biến vào `.env` (chỉ được inject vào `product-service`):

```env
CLOUDINARY_CLOUD_NAME=<cloud-name>
CLOUDINARY_API_KEY=<api-key>
CLOUDINARY_API_SECRET=<api-secret>
CLOUDINARY_FOLDER=online-auction
```

Khởi động lại `product-service` để nạp biến môi trường mới:

```bash
docker compose up -d product-service
```

### Kiểm chứng nhanh
1. Seller gọi `POST /api/uploads/cloudinary-signature` với `{ "purpose": "product" }` → nhận `200 { uploadUrl, cloudName, apiKey, timestamp, signature, folder, allowedFormats, maxFileSizeBytes }` (`folder` = `online-auction/products`, tự động tạo trên Cloudinary nếu chưa tồn tại; `CLOUDINARY_API_SECRET` không bao giờ lộ ra response).
2. Client (Web/Mobile) upload ảnh trực tiếp lên `POST <uploadUrl>` (`multipart/form-data` gồm `file`, `api_key`, `timestamp`, `signature`, `folder`, `allowed_formats`, `unique_filename="true"`) → nhận `secure_url`.
3. Gắn `secure_url` nhận được vào sản phẩm qua `POST /api/products` / `PATCH /api/products/{id}` (hoặc xin chữ ký với `purpose: "avatar"` để cập nhật hồ sơ qua `PATCH /api/users/me`).

---

## Demo bổ sung — Email Thông báo đa Provider (`[EXT-03]`)

### Chế độ mặc định (`EMAIL_PROVIDER=disabled`)
- Khi `EMAIL_PROVIDER=disabled` (hoặc bỏ trống), `notification-service` chỉ lưu thông báo vào `notification_db` và phát Socket.IO, không gọi sang `auth-service` hay gửi email ra ngoài.

### Lựa chọn 1 — Test hộp thư Local với Mailpit (không cần API key thật)
1. Khởi động container Mailpit qua Compose profile `mail`:
   ```bash
   docker compose --profile mail up -d mailpit
   ```
2. Cấu hình `.env`:
   ```env
   EMAIL_PROVIDER=smtp
   EMAIL_FROM=noreply@auction.local
   SMTP_HOST=mailpit
   SMTP_PORT=1025
   SMTP_SECURE=false
   SMTP_USER=
   SMTP_PASS=
   EMAIL_NOTIFY_OUTBID=true
   EMAIL_ALLOW_TEST_DOMAINS=true
   ```
3. Khởi động lại `notification-service` và chạy E2E hoặc thao tác thực tế:
   ```bash
   docker compose up -d notification-service
   npm run platform:e2e
   ```
4. Mở giao diện hộp thư tại `http://localhost:8025` để xem email HTML tiếng Việt (`AUCTION_WON`, `AUCTION_ENDED`, `PAYMENT_SUCCESS`, `OUTBID`) được gửi đến các tài khoản seed.

### Lựa chọn 2 — Gửi email thật qua Resend với subdomain của `simonthuan.dev` (từ `localhost`)
1. Trên Resend Dashboard, thêm subdomain (ví dụ `auction-mail.simonthuan.dev`) và cấu hình đầy đủ các bản ghi DNS (SPF/DKIM) trên Name.com đến khi trạng thái chuyển **Verified**.
2. Cấu hình `.env`:
   ```env
   EMAIL_PROVIDER=resend
   EMAIL_FROM=Online Auction <noreply@auction-mail.simonthuan.dev>
   RESEND_API_KEY=<re_api_key_cua_ban>
   EMAIL_NOTIFY_OUTBID=false
   EMAIL_ALLOW_TEST_DOMAINS=false
   ```
   > Giữ `EMAIL_ALLOW_TEST_DOMAINS=false` để các tài khoản seed đuôi `.test` không gửi ra Resend gây bounce.
3. Khởi động lại `notification-service`:
   ```bash
   docker compose up -d notification-service
   ```

### Lựa chọn 3 — Gmail SMTP App Password
1. Bật xác thực 2 bước (2-Step Verification) trên Google Account và tạo App Password (16 ký tự).
2. Cấu hình `.env`:
   ```env
   EMAIL_PROVIDER=smtp
   EMAIL_FROM=<your-email@gmail.com>
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=465
   SMTP_SECURE=true
   SMTP_USER=<your-email@gmail.com>
   SMTP_PASS=<16-char-app-password>
   EMAIL_NOTIFY_OUTBID=false
   EMAIL_ALLOW_TEST_DOMAINS=false
   ```
3. Khởi động lại `notification-service`: `docker compose up -d notification-service`.

---

## 5. Khung trình bày kiến trúc cho 3 thành viên

| Thành viên | Service phụ trách | Điểm nhấn kiến trúc khi trình bày |
| --- | --- | --- |
| **TV1** | `auth-service`, `auction-service` | JWT RS256 stateless + Refresh Token rotation & reuse detection (`SELECT ... FOR UPDATE` trong `auth_db`); Auction worker reservation (`202 INITIALIZING` → `PENDING`); Lifecycle scheduler dùng `FOR UPDATE SKIP LOCKED` + `timezone('UTC', now())`; đặt bid dùng `withIdempotency`, khóa dòng `Auction`, tăng `version` nguyên tử, `BigInt` cho chuỗi tiền VND, phát Socket.IO chỉ sau commit. |
| **TV2** | `product-service`, `notification-service` | Database-per-service tách biệt (`product_db`, `notification_db`); Reservation nội bộ qua `INTERNAL_AUCTION_KEY` dùng `FOR UPDATE` + idempotent theo `auctionId` (partial unique `ProductImage_one_primary`); Upload ảnh Cloudinary theo Signed Direct Upload (`POST /api/uploads/cloudinary-signature`) không qua KrakenD; Consumer `lifecycle` kiểm tra `reservedAuctionId` & `aggregateVersion > lastAuctionVersion` chống event cũ/đảo thứ tự; Notification dedupe 2 lớp (`ProcessedEvent` + `UNIQUE(sourceEventId, userId, type)`), phát socket `/notifications` và gửi email đa provider (`disabled \| resend \| smtp`) best-effort hậu commit qua `INTERNAL_NOTIFICATION_KEY`. |
| **TV3** | `order-service`, `payment-service` | Order tạo từ `auction.ended` (`ON CONFLICT ("auctionId") DO NOTHING`), chỉ buyer/seller được đọc, đối chiếu `buyerId`/`amount`/`currency` trước khi `PAID`; Payment tách `Payment` & `PaymentAttempt` (partial unique `PaymentAttempt_one_pending`), lấy giá từ `payment-context` ngoài transaction; hỗ trợ COD (Admin confirm) và VNPay (HMAC-SHA512 constant-time, GMT+7 ↔ UTC, IPN luôn trả HTTP 200, callback trễ & Outbox `payment.succeeded`). |

---

## 6. Stack tích hợp AI độc lập, Fixtures & Cấu hình đo p95 (`[P09]`)

Mục này chuẩn hóa stack Compose tách biệt cho kiểm thử tích hợp AI (`T-P01`, `T-P02`) mà **không** chạm `.env`, database dev hoặc volume cá nhân.

### 6.1. Cấu hình tải, số yêu cầu và mục tiêu p95 đã chốt (`D01`)

Toàn bộ cấu hình tải, cổng cô lập và schema provenance được khóa tại [`ai-service/tests/fixtures/load_config.json`](../ai-service/tests/fixtures/load_config.json):

| Hạng mục | Giá trị chốt (`D01`) | Ghi chú |
| --- | --- | --- |
| Project Compose tách biệt | `auction-ai-verify` | Bắt buộc chứa `verify` hoặc `test` |
| File env tách biệt | `.local/.env.ai-integration` | Tuyệt đối không dùng `.env` cá nhân |
| Chế độ Demo | `PLATFORM_DEMO_ENABLED=false`, `AI_CONSUMER_ALLOW_DEMO=false` | Chứng minh xử lý event & auth thật |
| Làm nóng (warmup) | `30` requests | Chạy trước khi đo mỗi route |
| Số yêu cầu đo | `300` requests / route | Chạy song song ở mức `concurrency = 5` |
| Gợi ý (`for-me`, `similar`) | `p95 ≤ 500 ms` qua KrakenD | Báo cáo kèm `error_rate` (`maxErrorRate = 0.0`) |
| Đặt giá (`POST /api/auctions/{id}/bids`) | So sánh `ai_disabled` vs `ai_enabled`, tăng p95 `≤ 10%` | Dùng 5 phiên `ACTIVE` riêng, luân phiên 2 bidder, tăng đúng `bidIncrement` (seed `42`) |
| Kết quả đo thật (`T-P02`) | `results/latency.csv` | Không tạo số liệu giả ở `P09` |

Bộ cổng cô lập mặc định của stack tích hợp (không trùng bất kỳ cổng dev nào):
- `POSTGRES_PORT=15432`, `REDIS_PORT=16379`, `RABBITMQ_PORT=15673`, `RABBITMQ_MANAGEMENT_PORT=25672`
- `API_GATEWAY_PORT=18080`, `AUTH_PORT=13001`, `PRODUCT_PORT=13002`, `AUCTION_PORT=13003`, `ORDER_PORT=13004`, `PAYMENT_PORT=13005`, `NOTIFICATION_PORT=13006`, `AI_PORT=18000`

### 6.2. Khởi tạo & chạy stack tích hợp AI cô lập (không reset volume)

1. Tạo `.local/.env.ai-integration` với các cổng cô lập và tắt chế độ demo:

```bash
mkdir -p .local
cat > .local/.env.ai-integration <<'EOF'
POSTGRES_PORT=15432
REDIS_PORT=16379
RABBITMQ_PORT=15673
RABBITMQ_MANAGEMENT_PORT=25672
API_GATEWAY_PORT=18080
AUTH_PORT=13001
PRODUCT_PORT=13002
AUCTION_PORT=13003
ORDER_PORT=13004
PAYMENT_PORT=13005
NOTIFICATION_PORT=13006
AI_PORT=18000
PLATFORM_DEMO_ENABLED=false
AI_CONSUMER_ALLOW_DEMO=false
EOF
PLATFORM_ENV_FILE=.local/.env.ai-integration npm run setup:dev
```

2. Dựng stack, chạy migration cho cả 6 service NestJS + `ai-migrate`, seed 4 tài khoản chuẩn (`admin`, `seller`, `bidder`, `bidder2`):

```bash
docker compose --env-file .local/.env.ai-integration -p auction-ai-verify up -d --build
PLATFORM_ENV_FILE=.local/.env.ai-integration npm run db:seed
```

3. Kiểm tra sức khỏe toàn bộ 7 service qua KrakenD (`:18080`), `/readyz` của `ai-service` (`:18000`), và seed bộ fixture chuẩn (`seed=42`, 5 phiên benchmark + phiên `PENDING` trong 24h + tương tác `view`/`watch`):

```bash
cd ai-service
PLATFORM_TEST_PROJECT=auction-ai-verify PLATFORM_ENV_FILE=../.local/.env.ai-integration \
  python -m tests.integration_fixtures check-stack

PLATFORM_TEST_PROJECT=auction-ai-verify PLATFORM_ENV_FILE=../.local/.env.ai-integration \
  python -m tests.integration_fixtures seed-fixtures --seed 42
```

Mỗi lần seed thật tạo `runId`, nhóm phiên và manifest riêng, kể cả khi dùng cùng `--seed`. Giờ mở phiên được tính tại lúc gửi yêu cầu tạo phiên. Helper kiểm tra các cổng khai báo trong env và xác minh URL PostgreSQL, RabbitMQ trỏ về đúng cổng cô lập trên máy local.

4. Chạy test xác nhận stack cô lập (opt-in):

```bash
cd ai-service
AI_INTEGRATION_STACK_READY=true PLATFORM_TEST_PROJECT=auction-ai-verify \
  PLATFORM_ENV_FILE=../.local/.env.ai-integration \
  python -m pytest -m integration tests/test_p09_integration_fixtures.py
```

### 6.3. Bật/tắt `ai-service` khi đo p95 đặt bid (`T-P02`) & dọn dẹp an toàn

Khi chạy bài đo so sánh `ai_disabled` vs `ai_enabled` ở `T-P02`:

```bash
# Baseline khi AI tắt
docker compose --env-file .local/.env.ai-integration -p auction-ai-verify stop ai-service

# Bật lại AI và đợi /readyz trả 200 trước khi đo chế độ ai_enabled
docker compose --env-file .local/.env.ai-integration -p auction-ai-verify start ai-service
```

Dừng stack cô lập sau khi hoàn tất (tuyệt đối **không** dùng `-v` hoặc `prisma migrate reset` để giữ volume và lịch sử migration):

```bash
docker compose --env-file .local/.env.ai-integration -p auction-ai-verify down
```
