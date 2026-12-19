# Thiết Kế Chi Tiết Database Cho 6 Microservices (ERD & UML)

Tài liệu này mô tả thiết kế Cơ sở dữ liệu (Database Design) **đang thực thi thực tế** trong 6 file `apps/*-service/prisma/schema.prisma` và các file SQL migration của dự án `online-auction-backend`.
Bạn có thể copy trực tiếp các khối mã Mermaid bên dưới và dán vào [Mermaid Live Editor](https://mermaid.live/) để xuất ra hình ảnh ERD hoặc UML sắc nét.

> **Ký hiệu liên kết trong sơ đồ:**
>
> - **Đường nét liền (`--`):** Khóa ngoại vật lý (Physical Foreign Key) nội bộ trong cùng 1 Database của Service.
> - **Đường nét đứt (`..`):** Liên kết logic (Logical Reference / Weak Relationship) giữa các Service khác nhau (không tạo FK vật lý hay SQL `JOIN` xuyên DB).

---

## 1. Sơ Đồ ERD Nghiệp Vụ (Domain Entity Relationship Diagram — 6 Microservices)

```mermaid
erDiagram

    %% ==========================================
    %% 1. SERVICE: AUTH SERVICE (auth_db)
    %% ==========================================
    User {
        uuid id PK
        string email UK "Unique"
        string password "Hashed bcrypt (Nullable for OAuth)"
        string name "Full name"
        string avatarUrl "Cloudinary URL (Nullable)"
        string role "USER, SELLER, ADMIN (default USER)"
        string provider "LOCAL, GOOGLE (default LOCAL)"
        string googleId UK "Google Subject ID (Nullable)"
        boolean isActive "Active or Banned status (default true)"
        boolean isEmailVerified "Email verification flag (default false)"
        timestamp createdAt
        timestamp updatedAt
    }

    RefreshToken {
        uuid id PK
        string tokenHash UK "SHA-256 hashed refresh token"
        uuid jti UK "JWT ID (Unique)"
        uuid familyId "Token Family grouping"
        uuid userId FK "Physical FK -> User.id (Cascade)"
        boolean isRevoked "Revoke status (default false)"
        timestamp expiresAt
        timestamp createdAt
    }

    User ||--o{ RefreshToken : "owns (Cascade)"

    %% ==========================================
    %% 2. SERVICE: PRODUCT SERVICE (product_db)
    %% ==========================================
    Category {
        uuid id PK
        string name UK "Unique - e.g. Electronics"
        string description "Nullable"
        timestamp createdAt
    }

    Product {
        uuid id PK
        uuid sellerId "Logical Ref -> auth_db.User.id"
        uuid categoryId FK "Physical FK -> Category.id (Restrict)"
        string title "Product name"
        string description "Detailed description"
        string condition "NEW, USED, LIKE_NEW (default NEW)"
        string status "DRAFT, READY, RESERVED, IN_AUCTION, SOLD"
        uuid reservedAuctionId UK "Nullable - Logical Ref -> auction_db.Auction.id"
        json reservationSnapshot "Nullable - Snapshot khi giu cho phien"
        int lastAuctionVersion "Default 0 - Chan event cu ghi de"
        timestamp createdAt
        timestamp updatedAt
    }

    ProductImage {
        uuid id PK
        uuid productId FK "Physical FK -> Product.id (Cascade)"
        string url "Cloudinary CDN URL"
        boolean isPrimary "Partial Unique max 1 true per product"
        timestamp createdAt
    }

    Category ||--o{ Product : "aggregates (Restrict)"
    Product ||--o{ ProductImage : "owns (Cascade)"

    %% ==========================================
    %% 3. SERVICE: AUCTION SERVICE (auction_db)
    %% ==========================================
    Auction {
        uuid id PK
        uuid productId "Logical Ref -> product_db.Product.id (max 1 open)"
        uuid sellerId "Logical Ref -> auth_db.User.id"
        string productTitle "Snapshot ten san pham (Nullable)"
        string productThumbnail "Snapshot anh san pham (Nullable)"
        decimal startingPrice "Decimal(18,2) > 0"
        decimal currentPrice "Decimal(18,2) >= startingPrice"
        decimal bidIncrement "Decimal(18,2) > 0"
        string currency "Default VND"
        timestamp startTime "Scheduled start"
        timestamp endTime "Scheduled end (> startTime)"
        string status "INITIALIZING, PENDING, ACTIVE, ENDED, CANCELLED"
        uuid leadingBidderId "Nullable - Nguoi dang dan dau"
        uuid winnerId "Nullable - Logical Ref -> auth_db.User.id"
        decimal finalPrice "Nullable Decimal(18,2) - Gia chot"
        int version "Default 0 - Khoa dong va version event"
        json initializationRequest "Payload tao phien ban dau"
        string initializationError "Nullable - Loi giu cho san pham"
        timestamp createdAt
        timestamp updatedAt
    }

    Bid {
        uuid id PK
        uuid auctionId FK "Physical FK -> Auction.id (Restrict)"
        uuid bidderId "Logical Ref -> auth_db.User.id"
        decimal amount "Decimal(18,2) > 0"
        timestamp createdAt
    }

    Auction ||--o{ Bid : "owns (Restrict)"

    %% ==========================================
    %% 4. SERVICE: ORDER SERVICE (order_db)
    %% ==========================================
    Order {
        uuid id PK
        uuid auctionId UK "Logical Ref (1:1) -> auction_db.Auction.id"
        uuid productId "Logical Ref -> product_db.Product.id"
        uuid buyerId "Logical Ref (Winner) -> auth_db.User.id"
        uuid sellerId "Logical Ref -> auth_db.User.id"
        decimal totalAmount "Decimal(18,2) > 0 - Final winning price"
        string currency "Default VND"
        string status "PENDING_PAYMENT, PAID, CANCELLED, COMPLETED"
        string productTitle "Snapshot name at purchase"
        string productThumbnail "Snapshot image at purchase (Nullable)"
        uuid paymentId UK "Nullable - Logical Ref -> payment_db.Payment.id"
        timestamp paidAt "Nullable - Payment completion time"
        timestamp createdAt
        timestamp updatedAt
    }

    %% ==========================================
    %% 5. SERVICE: PAYMENT SERVICE (payment_db)
    %% ==========================================
    Payment {
        uuid id PK
        uuid orderId UK "Logical Ref (1:1) -> order_db.Order.id"
        uuid userId "Logical Ref (Payer) -> auth_db.User.id"
        decimal amount "Decimal(18,2) > 0 - Payment total"
        string currency "Default VND"
        string status "PENDING, SUCCESS, FAILED, EXPIRED"
        timestamp paidAt "Nullable - Payment completion time"
        timestamp createdAt
        timestamp updatedAt
    }

    PaymentAttempt {
        uuid id PK
        uuid paymentId FK "Physical FK -> Payment.id (Restrict)"
        string paymentMethod "COD, VNPAY"
        string providerReference UK "Unique provider reference"
        string transactionId UK "Nullable - Gateway Transaction Code"
        string status "PENDING, SUCCESS, FAILED, EXPIRED (max 1 PENDING)"
        timestamp expiresAt "Attempt expiration time"
        timestamp paidAt "Nullable - Attempt completion time"
        json providerResponse "Nullable - Gateway payload response"
        timestamp createdAt
        timestamp updatedAt
    }

    Payment ||--o{ PaymentAttempt : "attempts (Restrict)"

    %% ==========================================
    %% 6. SERVICE: NOTIFICATION SERVICE (notification_db)
    %% ==========================================
    Notification {
        uuid id PK
        uuid userId "Logical Ref (Receiver) -> auth_db.User.id"
        uuid sourceEventId "Composite UK (sourceEventId, userId, type)"
        string title "Notification title"
        string message "Notification content"
        string type "OUTBID, AUCTION_WON, AUCTION_ENDED, PAYMENT_SUCCESS"
        boolean isRead "Default false"
        json metadata "Context data (auctionId, etc.)"
        timestamp createdAt
    }

    %% ==========================================
    %% TOAN BO LIEN KET LOGIC LIEN MICROSERVICES (Net dut)
    %% ==========================================
    User ||..o{ Product : "sellerId (Logical)"
    User ||..o{ Auction : "sellerId / leadingBidderId / winnerId (Logical)"
    User ||..o{ Bid : "bidderId (Logical)"
    User ||..o{ Order : "buyerId / sellerId (Logical)"
    User ||..o{ Payment : "userId (Logical)"
    User ||..o{ Notification : "userId (Logical)"

    Product ||..o{ Auction : "productId (Logical 1:N, max 1 open)"
    Product ||..o{ Order : "productId (Logical)"
    Auction ||..o| Order : "auctionId (Logical 1:1)"
    Order ||..o| Payment : "orderId (Logical 1:1)"
```

---

## 2. Sơ Đồ ERD Bảng Hạ Tầng Phân Tán (Platform & Reliability Tables)

Để đảm bảo giao tiếp bất đồng bộ qua RabbitMQ không bị mất tin, không xử lý trùng lặp và kiểm thử kết nối hạ tầng, các service sở hữu thêm các bảng platform sau (tách riêng sơ đồ để tránh trùng tên bảng giữa các database):

```mermaid
erDiagram

    OutboxEvent {
        uuid id PK "Event ID (equals envelope.eventId)"
        uuid aggregateId UK "Composite UK (aggregateId, aggregateVersion)"
        int aggregateVersion UK "Composite UK (aggregateId, aggregateVersion)"
        string exchange "Target RabbitMQ exchange"
        string routingKey "Target routing key"
        json envelope "Full event JSON envelope"
        string status "Default PENDING"
        int attempts "Default 0"
        timestamp availableAt "Next publish attempt time"
        timestamp leaseUntil "Nullable - Worker lease expiration"
        string leaseOwner "Nullable - Worker lease holder"
        string lastError "Nullable - Last publish error"
        timestamp createdAt
        timestamp sentAt "Nullable - Confirmed publish time"
    }

    IdempotencyRecord {
        uuid id PK
        string actorId UK "Composite UK (actorId, operation, key)"
        string operation UK "Composite UK (actorId, operation, key)"
        string key UK "Idempotency-Key header"
        string requestHash "SHA-256 of canonical request body"
        json response "Nullable - Cached JSON response"
        int statusCode "Nullable - Cached HTTP status"
        timestamp createdAt
    }

    ProcessedEvent {
        string consumerName PK "Composite PK (consumerName, eventId)"
        uuid eventId PK "Composite PK (consumerName, eventId)"
        timestamp processedAt
    }

    PlatformProbe {
        uuid id PK
        string runId UK "Composite UK (runId, kind)"
        string kind UK "Composite UK (runId, kind)"
        json data "Smoke/integration probe payload"
        timestamp createdAt
    }

    OutboxEvent ||..o{ ProcessedEvent : "eventId via RabbitMQ (at-least-once)"
```

| Bảng hạ tầng        | `auth_db` | `product_db` | `auction_db` | `order_db` | `payment_db` | `notification_db` | Mục đích chính                                                           |
| :------------------ | :-------: | :----------: | :----------: | :--------: | :----------: | :---------------: | :----------------------------------------------------------------------- |
| `OutboxEvent`       |     —     |      —       |      ✓       |     —      |      ✓       |         —         | Lưu event cùng transaction với DB write trước khi relay đẩy lên RabbitMQ |
| `IdempotencyRecord` |     —     |      —       |      ✓       |     —      |      ✓       |         —         | Chống xử lý trùng request khi client retry cùng `Idempotency-Key`        |
| `ProcessedEvent`    |     —     |      ✓       |      —       |     ✓      |      —       |         ✓         | Inbox dedupe chống xử lý trùng event từ RabbitMQ (at-least-once)         |
| `PlatformProbe`     |     ✓     |      ✓       |      ✓       |     ✓      |      ✓       |         ✓         | Fixture kiểm tra kết nối và smoke/integration test theo `runId`          |

---

## 3. Sơ Đồ UML Class Diagram (Chuẩn Aggregation & Đầy Đủ Dependency)

> **Cập nhật theo implementation thực tế:**
>
> - `RefreshToken` dùng `tokenHash` + `jti` thay cho raw `token`.
> - `Product` bổ sung `RESERVED`, `reservedAuctionId`, `reservationSnapshot`, `lastAuctionVersion`; `Category -> Product` dùng `Restrict`.
> - `Auction` đổi `DRAFT` thành `INITIALIZING`, bổ sung `productTitle`, `productThumbnail`, `currency`, `leadingBidderId`, `initializationRequest`, `initializationError`; `Auction -> Bid` dùng `Restrict`.
> - `Order` bổ sung `currency`, `paymentId`, `paidAt`.
> - `Payment` tách `paymentMethod`, `transactionId`, `providerResponse` sang `PaymentAttempt` (hỗ trợ nhiều lần thử thanh toán) và bổ sung `EXPIRED`.
> - `Notification` bổ sung `sourceEventId` với unique `(sourceEventId, userId, type)`.

```mermaid
classDiagram
    direction TB

    %% Package: Auth Service
    namespace auth_db {
        class User {
            +UUID id
            +String email
            +String password
            +String name
            +String avatarUrl
            +UserRole role
            +AuthProvider provider
            +String googleId
            +Boolean isActive
            +Boolean isEmailVerified
            +DateTime createdAt
            +DateTime updatedAt
        }
        class RefreshToken {
            +UUID id
            +String tokenHash
            +UUID jti
            +UUID familyId
            +UUID userId
            +Boolean isRevoked
            +DateTime expiresAt
            +DateTime createdAt
        }
    }
    User "1" *-- "0..*" RefreshToken : Composition (Cascade)

    %% Package: Product Service
    namespace product_db {
        class Category {
            +UUID id
            +String name
            +String description
            +DateTime createdAt
        }
        class Product {
            +UUID id
            +UUID sellerId
            +UUID categoryId
            +String title
            +String description
            +ProductCondition condition
            +ProductStatus status
            +UUID reservedAuctionId
            +JSON reservationSnapshot
            +Int lastAuctionVersion
            +DateTime createdAt
            +DateTime updatedAt
        }
        class ProductImage {
            +UUID id
            +UUID productId
            +String url
            +Boolean isPrimary
            +DateTime createdAt
        }
    }
    Category "1" o-- "0..*" Product : Aggregation (Restrict)
    Product "1" *-- "0..*" ProductImage : Composition (Cascade)

    %% Package: Auction Service
    namespace auction_db {
        class Auction {
            +UUID id
            +UUID productId
            +UUID sellerId
            +String productTitle
            +String productThumbnail
            +Decimal startingPrice
            +Decimal currentPrice
            +Decimal bidIncrement
            +String currency
            +DateTime startTime
            +DateTime endTime
            +AuctionStatus status
            +UUID leadingBidderId
            +UUID winnerId
            +Decimal finalPrice
            +Int version
            +JSON initializationRequest
            +String initializationError
            +DateTime createdAt
            +DateTime updatedAt
        }
        class Bid {
            +UUID id
            +UUID auctionId
            +UUID bidderId
            +Decimal amount
            +DateTime createdAt
        }
    }
    Auction "1" *-- "0..*" Bid : Composition (Restrict)

    %% Package: Order Service
    namespace order_db {
        class Order {
            +UUID id
            +UUID auctionId
            +UUID productId
            +UUID buyerId
            +UUID sellerId
            +Decimal totalAmount
            +String currency
            +OrderStatus status
            +String productTitle
            +String productThumbnail
            +UUID paymentId
            +DateTime paidAt
            +DateTime createdAt
            +DateTime updatedAt
        }
    }

    %% Package: Payment Service
    namespace payment_db {
        class Payment {
            +UUID id
            +UUID orderId
            +UUID userId
            +Decimal amount
            +String currency
            +PaymentStatus status
            +DateTime paidAt
            +DateTime createdAt
            +DateTime updatedAt
        }
        class PaymentAttempt {
            +UUID id
            +UUID paymentId
            +PaymentMethod paymentMethod
            +String providerReference
            +String transactionId
            +PaymentStatus status
            +DateTime expiresAt
            +DateTime paidAt
            +JSON providerResponse
            +DateTime createdAt
            +DateTime updatedAt
        }
    }
    Payment "1" *-- "0..*" PaymentAttempt : Composition (Restrict)

    %% Package: Notification Service
    namespace notification_db {
        class Notification {
            +UUID id
            +UUID userId
            +UUID sourceEventId
            +String title
            +String message
            +NotificationType type
            +Boolean isRead
            +JSON metadata
            +DateTime createdAt
        }
    }

    %% ==============================================
    %% QUAN HE LOGICAL LIEN MICROSERVICES (Dependency net dut)
    %% ==============================================
    Product ..> User : sellerId (Logical)
    Auction ..> User : sellerId, leadingBidderId, winnerId (Logical)
    Bid ..> User : bidderId (Logical)
    Order ..> User : buyerId, sellerId (Logical)
    Payment ..> User : userId (Logical)
    Notification ..> User : userId (Logical)

    Auction "0..*" ..> "1" Product : productId (Logical, max 1 open)
    Product ..> Auction : reservedAuctionId (Logical)
    Order ..> Product : productId (Logical)
    Order "1" ..> "1" Auction : auctionId (Logical)
    Order ..> Payment : paymentId (Logical)
    Payment "1" ..> "1" Order : orderId (Logical)
```

---

## 4. Ràng Buộc SQL Ngoài Prisma (Partial Unique Indexes & CHECK Constraints)

Những ràng buộc dưới đây được cài đặt trực tiếp trong SQL migration của từng service (Prisma schema không biểu diễn trực tiếp được, nhưng phải luôn giữ khi tạo migration mới):

- **Product (`apps/product-service/prisma/migrations/20261025000000_platform_foundation/migration.sql`):**
  - `ProductImage_one_primary`: `CREATE UNIQUE INDEX "ProductImage_one_primary" ON "ProductImage" ("productId") WHERE "isPrimary" = true;` (mỗi sản phẩm tối đa 1 ảnh chính).
- **Auction (`apps/auction-service/prisma/migrations/20261025000000_platform_foundation/migration.sql`):**
  - `Auction_one_open_per_product`: `CREATE UNIQUE INDEX "Auction_one_open_per_product" ON "Auction" ("productId") WHERE status IN ('INITIALIZING','PENDING','ACTIVE');` (mỗi sản phẩm tại một thời điểm tối đa 1 phiên đang mở, vẫn giữ lịch sử 1-N qua các phiên đã `ENDED`/`CANCELLED`).
  - `Auction_times`: `CHECK ("endTime" > "startTime")`.
  - `Auction_prices`: `CHECK ("startingPrice" > 0 AND "bidIncrement" > 0 AND "currentPrice" >= "startingPrice")`.
  - `Bid_amount_positive`: `CHECK (amount > 0)`.
- **Order (`apps/order-service/prisma/migrations/20261025000000_platform_foundation/migration.sql`):**
  - `Order_amount_positive`: `CHECK ("totalAmount" > 0)`.
- **Payment (`apps/payment-service/prisma/migrations/20261025000000_platform_foundation/migration.sql`):**
  - `PaymentAttempt_one_pending`: `CREATE UNIQUE INDEX "PaymentAttempt_one_pending" ON "PaymentAttempt" ("paymentId") WHERE status = 'PENDING';` (mỗi payment tại một thời điểm tối đa 1 attempt `PENDING`).
  - `Payment_amount_positive`: `CHECK (amount > 0)`.
