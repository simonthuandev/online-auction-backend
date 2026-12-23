# Auth Service

Owner: **Thuận**. Cổng mặc định **3001**. Database **auth_db**, role **auth_app**. Models: **User, RefreshToken**. Chỉ service này được truy cập database/Prisma Client tương ứng.

## Nhận việc và chạy

Đọc [README root](../../README.md), [hướng dẫn bàn giao](../../docs/platform-handover.md) và [AGENTS.md](../../AGENTS.md). Setup chung tạo credential, khóa, kết nối và migration. Không cần tự khai báo KrakenD, queue hoặc Redis adapter.

```bash
# Tại root repo, sau quickstart
 docker compose logs -f auth-service
 npm run db:generate -- auth-service
 npm run db:migrate:dev -- auth-service descriptive_change
 npm run db:migrate:deploy -- auth-service
 npm run start:auth
```

Script start riêng chạy trên host; phải dừng container cùng service trước để tránh trùng cổng. Khi muốn full host mode, dùng infra:up và start:all theo README root. Schema đổi cần generate client và rebuild Docker image của service.

## Hợp đồng HTTP

Nguồn chính: [OpenAPI](../../contracts/openapi/auth.json). Dev cung cấp `GET /openapi.json`. Internal routes không được publish qua gateway. `x-backend-path` trong OpenAPI là URL trực tiếp của service; public path trong bảng là URL gateway.

| Method/path | operationId đăng ký handler | Auth/role | Trạng thái |
|---|---|---|---|
| `GET /api/auth/health` | `auth_get__api_auth_health` | public  | completed |
| `GET /internal/auth/dependencies` | `auth_get__internal_auth_dependencies` | internal  | completed |
| `GET /internal/auth/users/{id}/contact` | `auth_get__internal_auth_users_id_contact` | internal | implemented |
| `GET /internal/auth/notification/admin-recipients` | `auth_get__internal_auth_notification_admin-recipients` | internal | implemented |
| `POST /api/auth/register` | `auth_post__api_auth_register` | public  | implemented |
| `POST /api/auth/login` | `auth_post__api_auth_login` | public  | implemented |
| `POST /api/auth/refresh` | `auth_post__api_auth_refresh` | public  | implemented |
| `POST /api/auth/logout` | `auth_post__api_auth_logout` | public  | implemented |
| `GET /api/auth/google/url` | `auth_get__api_auth_google_url` | public  | implemented |
| `POST /api/auth/google` | `auth_post__api_auth_google` | public  | implemented |
| `GET /api/auth/me` | `auth_get__api_auth_me` | bearer  | implemented |
| `PATCH /api/auth/me` | `auth_patch__api_auth_me` | bearer  | implemented |
| `PATCH /api/admin/users/{id}/role` | `auth_patch__api_admin_users_id_role` | bearer ADMIN | implemented |

Completed là các route health/dependencies nền tảng. Implemented là handler nghiệp vụ đăng ký qua `src/service-handlers.ts`. Planned trả 501 khi chưa đăng ký handler. Demo internal chỉ bật dev/test và ghi PlatformProbe, chưa thay đổi bảng nghiệp vụ. Ownership phải kiểm tra trong handler, không chỉ dựa role.

### Ví dụ API Xác thực & Bảo mật (`[AUTH-03]`)

Các request public và protected có thể gọi qua KrakenD API Gateway (`http://localhost:8080`) hoặc gọi trực tiếp vào Auth Service (`http://localhost:3001` - dev/internal).

#### 1. Đăng ký tài khoản (`POST /api/auth/register`)
Mật khẩu tối đa 72 bytes UTF-8 (chuẩn bcrypt). Email tự động chuyển về chữ thường.

```http
POST /api/auth/register HTTP/1.1
Host: localhost:8080
Content-Type: application/json

{
  "email": "bidder@auction.test",
  "password": "Password123!",
  "name": "Bidder One"
}
```

Response 201:
```json
{
  "id": "10000000-0000-4000-8000-000000000003",
  "email": "bidder@auction.test",
  "name": "Bidder One",
  "role": "USER",
  "avatarUrl": null,
  "isActive": true
}
```

#### 2. Đăng nhập (`POST /api/auth/login`)
Cấp cặp `accessToken` (RS256, 15 phút, stateless) và `refreshToken` (HS256, 7 ngày, băm SHA-256 lưu trong DB). Khởi tạo `familyId` mới cho chuỗi refresh.

```http
POST /api/auth/login HTTP/1.1
Host: localhost:8080
Content-Type: application/json

{
  "email": "bidder@auction.test",
  "password": "Password123!"
}
```

Response 200:
```json
{
  "accessToken": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6ImRldi1rZXktMSJ9...",
  "refreshToken": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

#### 3. Làm mới Token & Rotation (`POST /api/auth/refresh`)
- **Single-use Token Rotation**: Mỗi lần refresh thành công, token cũ bị đánh dấu `isRevoked: true` và cấp token mới cùng `familyId`.
- **Reuse Detection (RFC 6819)**: Nếu token đã xoay vòng bị dùng lại (tấn công token replay hoặc rò rỉ token cũ), Auth Service lập tức thu hồi toàn bộ token trong `familyId` đó.
- **Race Condition Protection**: Khóa dòng `SELECT ... FOR UPDATE` trên bảng `"User"` và `"RefreshToken"` đảm bảo khi có nhiều request refresh đồng thời với cùng token, chính xác 1 request thành công và các request còn lại thất bại (401).

```http
POST /api/auth/refresh HTTP/1.1
Host: localhost:8080
Content-Type: application/json

{
  "refreshToken": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

Response 200:
```json
{
  "accessToken": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6ImRldi1rZXktMSJ9...",
  "refreshToken": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

#### 4. Đăng xuất (`POST /api/auth/logout`)
Thu hồi toàn bộ chuỗi token trong cùng `familyId`.

```http
POST /api/auth/logout HTTP/1.1
Host: localhost:8080
Content-Type: application/json

{
  "refreshToken": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

Response 200:
```json
{
  "revoked": true
}
```

### Ví dụ API Google OAuth (`[EXT-01]`)

> **Trạng thái mặc định:** Nếu chưa cấu hình `GOOGLE_CLIENT_ID` (hoặc thiếu `GOOGLE_CLIENT_SECRET` khi trao đổi `code`), cả 2 endpoint Google OAuth đều trả `501 FEATURE_NOT_IMPLEMENTED` trước khi chạm DB.

#### 1. Lấy Google Authorization URL (`GET /api/auth/google/url`)
Tham số query: `redirectUri` (bắt buộc nếu chưa đặt `GOOGLE_REDIRECT_URI`), `state` (tùy chọn).

```http
GET /api/auth/google/url?redirectUri=http%3A%2F%2Flocalhost%3A3000%2Fauth%2Fgoogle%2Fcallback&state=xyz HTTP/1.1
Host: localhost:8080
```

Response 200:
```json
{
  "url": "https://accounts.google.com/o/oauth2/v2/auth?client_id=...&redirect_uri=...&response_type=code&scope=openid+email+profile&prompt=select_account&state=xyz"
}
```

#### 2. Đăng nhập bằng Google (`POST /api/auth/google`)
Hỗ trợ **cả hai** phương thức:
- **Authorization Code flow (Web):** `{ "code": "...", "redirectUri": "..." }` (đổi `code` lấy `id_token` qua Google Token Endpoint rồi xác thực chữ ký RS256 qua Google JWKS cache).
- **ID Token flow (Mobile / One Tap):** `{ "idToken": "<google_id_token>" }` (xác thực trực tiếp chữ ký RS256 qua Google JWKS cache, `aud`, `iss`, `exp`, `email_verified: true`).

```http
POST /api/auth/google HTTP/1.1
Host: localhost:8080
Content-Type: application/json

{
  "code": "4/0AcvDMr...",
  "redirectUri": "http://localhost:3000/auth/google/callback"
}
```

Hoặc:
```json
{
  "idToken": "eyJhbGciOiJSUzI1NiIsImtpZCI6Ii4uLiJ9..."
}
```

Response 200:
```json
{
  "accessToken": "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCIsImtpZCI6ImRldi1rZXktMSJ9...",
  "refreshToken": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
}
```

**Quy tắc liên kết tài khoản:**
- **Local trước → Google sau:** Tự động gắn `googleId`, bật `isEmailVerified: true`, chỉ điền `avatarUrl` nếu trước đó là `null`, và **giữ nguyên `password` cùng `role`** (đăng nhập được bằng cả 2 cách).
- **Google trước (`password = null`) → Register Local:** Trả `409 Conflict` nhắc người dùng đăng nhập bằng Google.
- **Google trước (`password = null`) → Login Local bằng password:** Trả `401 Unauthorized` nhắc người dùng tiếp tục với Google.

### Ví dụ API Profile (`GET/PATCH /api/auth/me`)

**Lấy thông tin cá nhân:**
```http
GET /api/auth/me HTTP/1.1
Host: localhost:8080
Authorization: Bearer <accessToken>
```
Response 200:
```json
{
  "id": "10000000-0000-4000-8000-000000000003",
  "email": "bidder@auction.test",
  "name": "Bidder One",
  "role": "USER",
  "avatarUrl": "https://example.com/avatar.png",
  "isActive": true
}
```

**Cập nhật hồ sơ cá nhân:**
```http
PATCH /api/auth/me HTTP/1.1
Host: localhost:8080
Authorization: Bearer <accessToken>
Content-Type: application/json

{
  "name": "Bidder New Name",
  "avatarUrl": "https://example.com/new-avatar.png"
}
```
Response 200:
```json
{
  "id": "10000000-0000-4000-8000-000000000003",
  "email": "bidder@auction.test",
  "name": "Bidder New Name",
  "role": "USER",
  "avatarUrl": "https://example.com/new-avatar.png",
  "isActive": true
}
```

### Ví dụ API Admin Quản trị Role (`PATCH /api/admin/users/{id}/role`)

**Đổi vai trò người dùng (chỉ ADMIN):**
```http
PATCH /api/admin/users/10000000-0000-4000-8000-000000000003/role HTTP/1.1
Host: localhost:8080
Authorization: Bearer <adminAccessToken>
Content-Type: application/json

{
  "role": "SELLER"
}
```
Response 200:
```json
{
  "id": "10000000-0000-4000-8000-000000000003",
  "email": "bidder@auction.test",
  "name": "Bidder One",
  "role": "SELLER",
  "avatarUrl": "https://example.com/avatar.png",
  "isActive": true
}
```

> **Lưu ý về hiệu lực của Role mới:** Access token đang sống (15 phút) của người dùng vẫn mang role cũ do chữ ký JWT RS256 độc lập. Role mới sẽ có hiệu lực ngay ở lần đăng nhập (login) hoặc làm mới token (refresh) kế tiếp (cơ chế refresh đọc trực tiếp thông tin user từ database nên token mới được cấp sẽ mang role đã cập nhật).

### Ví dụ API Nội bộ Lấy Thông tin Liên hệ (`[EXT-03]`)

Endpoint nội bộ phục vụ `notification-service` lấy thông tin liên hệ hậu commit để gửi email; được bảo vệ bằng header `x-service-key: <INTERNAL_NOTIFICATION_KEY>` và **không** publish qua KrakenD Gateway:

```http
GET /internal/users/10000000-0000-4000-8000-000000000003/contact HTTP/1.1
Host: auth-service:3001
x-service-key: <INTERNAL_NOTIFICATION_KEY>
x-correlation-id: <correlation-uuid>
```

Response 200:
```json
{
  "id": "10000000-0000-4000-8000-000000000003",
  "email": "bidder@auction.test",
  "name": "Bidder One",
  "isActive": true
}
```
Trả `404 Not Found` nếu không tìm thấy user. Với user bị khóa (`isActive: false`), endpoint vẫn trả `200` kèm `isActive: false` để service gọi tự quyết định bỏ qua gửi email.

### Ví dụ API Nội bộ Lấy Danh sách UUID Admin nhận cảnh báo (`[P07]`)

Endpoint nội bộ phục vụ `notification-service` lấy danh sách UUID của các tài khoản `ADMIN` đang hoạt động (`isActive: true`) trước khi ghi thông báo `FRAUD_ALERT`; được bảo vệ bằng `x-service-key: <INTERNAL_NOTIFICATION_KEY>` và **không** publish qua KrakenD Gateway, tuyệt đối không trả email, tên hoặc PII:

```http
GET /internal/auth/notification/admin-recipients HTTP/1.1
Host: auth-service:3001
x-service-key: <INTERNAL_NOTIFICATION_KEY>
x-correlation-id: <correlation-uuid>
```

Response 200:
```json
{
  "userIds": [
    "10000000-0000-4000-8000-000000000001"
  ]
}
```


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

Service nhận `AUTH_DATABASE_URL`, `AUTH_PORT`, JWT public key/issuer/audience, RABBITMQ_URL, REDIS_URL, CORS_ORIGINS và PLATFORM_ADMIN_KEY. Auth nhận thêm private key/refresh secret, `INTERNAL_NOTIFICATION_KEY` (xác thực route nội bộ `/internal/users/{id}/contact`), và các biến Google OAuth tùy chọn (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` — mặc định rỗng). Auction/Product nhận INTERNAL_AUCTION_KEY; Payment/Order nhận INTERNAL_PAYMENT_KEY. Compose chỉ cấp credential cần thiết.

Host entrypoint dùng role riêng từ `AUTH_DB_USER/PASSWORD`; không copy secret vào code. Demo chỉ bật khi PLATFORM_DEMO_ENABLED=true và NODE_ENV khác production.

## Database và migration

[Schema hiện tại](prisma/schema.prisma) và [thiết kế dữ liệu](../../docs/data-model.md). Chỉ thêm migration mới của service mình; không sửa migration đã apply, không dùng db push. Cần giữ các partial unique/check constraint ghi trong SQL. FK xuyên service bị cấm; logical reference chỉ là ID.

## Checklist nghiệp vụ cần làm

- [x] Hoàn thiện profile và quản trị role.
- [x] Hỗ trợ Google OAuth (`GET /api/auth/google/url`, `POST /api/auth/google`) và liên kết tài khoản Local/Google.
- [x] Cung cấp route nội bộ `/internal/users/{id}/contact` (`INTERNAL_NOTIFICATION_KEY`) phục vụ gửi email thông báo.
- [x] Giữ rotation/reuse detection; không lưu refresh token thô.
- [x] Test request hợp lệ/sai quyền/không tồn tại/conflict và response đúng contract.
- [x] Test rollback, retry và event trùng nếu có consumer/producer.
- [x] Cập nhật ví dụ request/event và README khi thêm tính năng.

## Kiểm thử và bàn giao

`npm test` chạy unit/contract tests chung; thêm test nghiệp vụ trong service rồi dùng `npm exec vitest run apps/auth-service`. `npm run typecheck`, `npm run lint` và `npm run platform:smoke` kiểm tra toàn nền tảng. Shared contract/common thay đổi phải chạy cả sáu build/typecheck.

Không cần service khác hoàn thiện nghiệp vụ để bắt đầu: dùng fixture và internal demo adapter. HTTP planned 501 là trạng thái chờ code, không phải lỗi Docker. Dừng demo khi kiểm thử business flow thật để không nhầm fixture với dữ liệu thật.
