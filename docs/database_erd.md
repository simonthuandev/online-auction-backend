# Thiết Kế Chi Tiết Database Cho 6 Microservices (ERD & UML)

Tài liệu này chứa mã nguồn thiết kế Cơ sở dữ liệu (Database Design) cho toàn bộ 6 Microservices của hệ thống Đấu giá trực tuyến.
Bạn có thể copy trực tiếp các đoạn mã bên dưới và dán vào [Mermaid Live Editor](https://mermaid.live/) để xuất ra hình ảnh ERD hoặc UML sắc nét.

---

## 1. Sơ Đồ ERD Chuẩn (Entity Relationship Diagram - Đầy đủ 100% liên kết)

> **Hướng dẫn:** Copy toàn bộ khối mã bên dưới dán vào Mermaid Live Editor.
> - **Đường nét liền (`--`):** Khóa ngoại vật lý (Physical Foreign Key) nội bộ trong cùng 1 Database của Service.
> - **Đường nét đứt (`..`):** Liên kết logic (Logical Reference / Weak Relationship) giữa các Service khác nhau (không ràng buộc cứng FK qua DB).

```mermaid
erDiagram

    %% ==========================================
    %% 1. SERVICE: AUTH SERVICE (auth_db)
    %% ==========================================
    User {
        uuid id PK
        string email "Unique"
        string password "Hashed bcrypt (Nullable for OAuth)"
        string name "Full name"
        string avatarUrl "Cloudinary URL"
        string role "USER, SELLER, ADMIN"
        string provider "LOCAL, GOOGLE"
        string googleId "Google Subject ID"
        boolean isActive "Active or Banned status"
        boolean isEmailVerified "Email verification flag"
        timestamp createdAt
        timestamp updatedAt
    }

    RefreshToken {
        uuid id PK
        string token "JWT Refresh string"
        uuid familyId "Token Family grouping"
        uuid userId FK "Physical FK -> User.id (Cascade)"
        boolean isRevoked "Revoke status"
        timestamp expiresAt
        timestamp createdAt
    }

    User ||--o{ RefreshToken : "owns (Cascade)"

    %% ==========================================
    %% 2. SERVICE: PRODUCT SERVICE (product_db)
    %% ==========================================
    Category {
        uuid id PK
        string name "Unique - e.g. Electronics"
        string description
        timestamp createdAt
    }

    Product {
        uuid id PK
        uuid sellerId "Logical Ref -> auth_db.User.id"
        uuid categoryId FK "Physical FK -> Category.id (SetNull / Restrict)"
        string title "Product name"
        string description "Detailed description"
        string condition "NEW, USED, LIKE_NEW"
        string status "DRAFT, READY, IN_AUCTION, SOLD"
        timestamp createdAt
        timestamp updatedAt
    }

    ProductImage {
        uuid id PK
        uuid productId FK "Physical FK -> Product.id (Cascade)"
        string url "Cloudinary CDN URL"
        boolean isPrimary "Main thumbnail image"
        timestamp createdAt
    }

    Category ||--o{ Product : "aggregates (SetNull / Restrict)"
    Product ||--o{ ProductImage : "owns (Cascade)"

    %% ==========================================
    %% 3. SERVICE: AUCTION SERVICE (auction_db)
    %% ==========================================
    Auction {
        uuid id PK
        uuid productId "Logical Ref (1:1) -> product_db.Product.id"
        uuid sellerId "Logical Ref -> auth_db.User.id"
        decimal startingPrice "Initial price"
        decimal currentPrice "Highest bid so far"
        decimal bidIncrement "Minimum step for next bid"
        timestamp startTime "Scheduled start"
        timestamp endTime "Scheduled end"
        string status "DRAFT, PENDING, ACTIVE, ENDED, CANCELLED"
        uuid winnerId "Logical Ref -> auth_db.User.id"
        decimal finalPrice "Winning price after ended"
        int version "Pessimistic / Optimistic lock tag"
        timestamp createdAt
        timestamp updatedAt
    }

    Bid {
        uuid id PK
        uuid auctionId FK "Physical FK -> Auction.id (Cascade)"
        uuid bidderId "Logical Ref -> auth_db.User.id"
        decimal amount "Bidding amount"
        timestamp createdAt
    }

    Auction ||--o{ Bid : "owns (Cascade)"

    %% ==========================================
    %% 4. SERVICE: ORDER SERVICE (order_db)
    %% ==========================================
    Order {
        uuid id PK
        uuid auctionId "Logical Ref (1:1) -> auction_db.Auction.id"
        uuid productId "Logical Ref -> product_db.Product.id"
        uuid buyerId "Logical Ref (Winner) -> auth_db.User.id"
        uuid sellerId "Logical Ref -> auth_db.User.id"
        decimal totalAmount "Final winning price"
        string status "PENDING_PAYMENT, PAID, CANCELLED, COMPLETED"
        string productTitle "Snapshot name at purchase"
        string productThumbnail "Snapshot image at purchase"
        timestamp createdAt
        timestamp updatedAt
    }

    %% ==========================================
    %% 5. SERVICE: PAYMENT SERVICE (payment_db)
    %% ==========================================
    Payment {
        uuid id PK
        uuid orderId "Logical Ref (1:1) -> order_db.Order.id"
        uuid userId "Logical Ref (Payer) -> auth_db.User.id"
        decimal amount "Payment total"
        string paymentMethod "VNPAY, COD"
        string status "PENDING, SUCCESS, FAILED"
        string transactionId "Gateway Transaction Code"
        timestamp paidAt "Payment completion time"
        timestamp createdAt
        timestamp updatedAt
    }

    %% ==========================================
    %% 6. SERVICE: NOTIFICATION SERVICE (notification_db)
    %% ==========================================
    Notification {
        uuid id PK
        uuid userId "Logical Ref (Receiver) -> auth_db.User.id"
        string title "Notification title"
        string message "Notification content"
        string type "OUTBID, AUCTION_WON, PAYMENT_SUCCESS"
        boolean isRead "Read status"
        json metadata "Context data (auctionId, etc.)"
        timestamp createdAt
    }

    %% ==========================================
    %% TOÀN BỘ LIÊN KẾT LOGIC LIÊN MICROSERVICES (Nét đứt)
    %% ==========================================
    User ||..o{ Product : "sellerId (Logical)"
    User ||..o{ Auction : "sellerId / winnerId (Logical)"
    User ||..o{ Bid : "bidderId (Logical)"
    User ||..o{ Order : "buyerId / sellerId (Logical)"
    User ||..o{ Payment : "userId (Logical)"
    User ||..o{ Notification : "userId (Logical)"

    Product ||..o| Auction : "productId (Logical 1:1)"
    Product ||..o{ Order : "productId (Logical)"
    Auction ||..o| Order : "auctionId (Logical 1:1)"
    Order ||..|| Payment : "orderId (Logical 1:1)"
```

---

## 2. Sơ Đồ UML Class Diagram (Chuẩn Aggregation & Đầy Đủ Dependency)

> **Cập nhật:**
> - `User` bổ sung: `avatarUrl`, `provider`, `googleId`, `isActive`, `isEmailVerified`.
> - `Payment` bổ sung phương thức: `VNPAY`, `COD`.
> - `Order` bổ sung snapshot data: `productTitle`, `productThumbnail`.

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
            +String role
            +String provider
            +String googleId
            +Boolean isActive
            +Boolean isEmailVerified
            +DateTime createdAt
            +DateTime updatedAt
        }
        class RefreshToken {
            +UUID id
            +String token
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
            +String condition
            +String status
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
    Category "1" o-- "0..*" Product : Aggregation (SetNull / Restrict)
    Product "1" *-- "0..*" ProductImage : Composition (Cascade)

    %% Package: Auction Service
    namespace auction_db {
        class Auction {
            +UUID id
            +UUID productId
            +UUID sellerId
            +Decimal startingPrice
            +Decimal currentPrice
            +Decimal bidIncrement
            +DateTime startTime
            +DateTime endTime
            +String status
            +UUID winnerId
            +Decimal finalPrice
            +Int version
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
    Auction "1" *-- "0..*" Bid : Composition (Cascade)

    %% Package: Order Service
    namespace order_db {
        class Order {
            +UUID id
            +UUID auctionId
            +UUID productId
            +UUID buyerId
            +UUID sellerId
            +Decimal totalAmount
            +String status
            +String productTitle
            +String productThumbnail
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
            +String paymentMethod
            +String status
            +String transactionId
            +DateTime paidAt
            +DateTime createdAt
            +DateTime updatedAt
        }
    }

    %% Package: Notification Service
    namespace notification_db {
        class Notification {
            +UUID id
            +UUID userId
            +String title
            +String message
            +String type
            +Boolean isRead
            +JSON metadata
            +DateTime createdAt
        }
    }

    %% ==============================================
    %% QUAN HỆ LOGICAL LIÊN MICROSERVICES (Dependency nét đứt)
    %% ==============================================
    Product ..> User : sellerId (Logical)
    Auction ..> User : sellerId, winnerId (Logical)
    Bid ..> User : bidderId (Logical)
    Order ..> User : buyerId, sellerId (Logical)
    Payment ..> User : userId (Logical)
    Notification ..> User : userId (Logical)

    Auction ..> Product : productId (Logical 1:1)
    Order ..> Product : productId (Logical)
    Order ..> Auction : auctionId (Logical 1:1)
    Payment ..> Order : orderId (Logical 1:1)
```
