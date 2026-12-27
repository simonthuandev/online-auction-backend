import {
  Injectable,
  Inject,
  BadRequestException,
  ConflictException,
  ForbiddenException,
  NotFoundException,
} from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import {
  PLATFORM_DB,
  InternalHttp,
  InternalResponseError,
  enqueueEvent,
  type Database,
  type IntegrationEvent,
  type Principal,
} from '@app/common';
import { PrismaService } from '../../prisma/prisma.service.js';
import {
  mapOrderToResponse,
  type OrderResponse,
} from '../query/order-query.service.js';

export interface DeliverOrderInput {
  deliveryNote?: string;
}

export interface CancelDefaultOrderInput {
  reason: string;
}

interface LockedOrderRow {
  id: string;
  auctionId: string;
  productId: string;
  buyerId: string;
  sellerId: string;
  totalAmount: string;
  depositAmount: string;
  payableAmount: string | null;
  currency: string;
  status: 'PENDING_PAYMENT' | 'PAID' | 'CANCELLED' | 'COMPLETED';
  productTitle: string;
  productThumbnail: string | null;
  paymentId: string | null;
  paymentMethod: 'COD' | 'VNPAY' | 'CARD' | null;
  paidAt: string | Date | null;
  deliveredAt: string | Date | null;
  completedAt: string | Date | null;
  deliveryNote: string | null;
  cancelledAt: string | Date | null;
  cancellationReason: string | null;
  createdAt: string | Date;
  updatedAt: string | Date;
  dbNow: string | Date;
}

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

@Injectable()
export class OrderDeliveryService {
  constructor(
    @Inject(PLATFORM_DB) private readonly db: Database,
    private readonly prisma: PrismaService,
    private readonly internalHttp: InternalHttp,
  ) {}

  /**
   * Xác nhận đã giao hàng và hoàn tất đơn hàng (chỉ ADMIN):
   * - Online (PAID): chuyển PAID -> COMPLETED, ghi deliveredAt/completedAt/deliveredBy/deliveryNote, phát order.completed.
   * - COD (PENDING_PAYMENT + COD attempt PENDING): gọi nội bộ payment-service xác nhận thu COD trước,
   *   sau đó chuyển thẳng sang COMPLETED (ghi cả paidAt & deliveredAt/completedAt), phát order.completed.
   * - Idempotent: đơn đã COMPLETED thì trả về 200 với dữ liệu hiện tại, không phát event thứ hai.
   */
  async deliverOrder(
    orderId: string,
    principal: Principal,
    body: DeliverOrderInput | undefined,
    correlationId: string,
  ): Promise<OrderResponse> {
    if (principal.role !== 'ADMIN') {
      throw new ForbiddenException('Forbidden: Only ADMIN can deliver orders');
    }

    let deliveryNote: string | null = null;
    if (body?.deliveryNote !== undefined) {
      if (typeof body.deliveryNote !== 'string') {
        throw new BadRequestException('deliveryNote must be a string');
      }
      const trimmed = body.deliveryNote.trim();
      if (trimmed.length > 500) {
        throw new BadRequestException(
          'deliveryNote must be at most 500 characters',
        );
      }
      deliveryNote = trimmed.length > 0 ? trimmed : null;
    }

    const existing = await this.prisma.order.findUnique({
      where: { id: orderId },
    });
    if (!existing) {
      throw new NotFoundException('Order not found');
    }
    if (existing.status === 'COMPLETED') {
      return mapOrderToResponse(existing);
    }
    if (existing.status === 'CANCELLED') {
      throw new ConflictException('Cancelled order cannot be delivered');
    }

    // Gọi nội bộ payment-service BÊN NGOÀI transaction DB nếu đơn đang chờ thanh toán COD
    let confirmedCodPayment: { id: string; paidAt: string } | null = null;
    if (existing.status === 'PENDING_PAYMENT') {
      try {
        const payment = await this.internalHttp.confirmOrderCodPayment(
          orderId,
          correlationId,
        );
        confirmedCodPayment = {
          id: payment.id,
          paidAt: new Date().toISOString(),
        };
      } catch (err) {
        if (
          err instanceof InternalResponseError &&
          (err.status === 404 || err.status === 409)
        ) {
          throw new ConflictException(
            'Order is unpaid and has no active COD payment to confirm',
          );
        }
        throw err;
      }
    }

    await this.db.transaction(async (tx) => {
      const rows = await tx.query<LockedOrderRow>(
        `SELECT
           id,
           "auctionId",
           "productId",
           "buyerId",
           "sellerId",
           "totalAmount"::text,
           "depositAmount"::text,
           "payableAmount"::text,
           currency,
           status,
           "productTitle",
           "productThumbnail",
           "paymentId",
           "paymentMethod",
           "paidAt",
           "deliveredAt",
           "completedAt",
           "deliveryNote",
           "cancelledAt",
           "cancellationReason",
           "createdAt",
           "updatedAt",
           to_char(timezone('UTC', now()), 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "dbNow"
         FROM "Order"
         WHERE id = $1
         FOR UPDATE`,
        orderId,
      );

      const order = rows[0];
      if (!order) {
        throw new NotFoundException('Order not found');
      }

      if (order.status === 'COMPLETED') {
        return;
      }
      if (order.status === 'CANCELLED') {
        throw new ConflictException('Cancelled order cannot be delivered');
      }
      if (order.status === 'PENDING_PAYMENT' && !confirmedCodPayment) {
        throw new ConflictException(
          'Order is unpaid and has no active COD payment to confirm',
        );
      }

      const nowIso = new Date(order.dbNow).toISOString();
      const paymentId = order.paymentId ?? confirmedCodPayment?.id ?? null;
      const paymentMethod =
        order.paymentMethod ?? (confirmedCodPayment ? 'COD' : null);
      const paidAtIso = order.paidAt
        ? new Date(order.paidAt).toISOString()
        : confirmedCodPayment
          ? nowIso
          : null;

      await tx.execute(
        `UPDATE "Order"
         SET status = 'COMPLETED'::"OrderStatus",
             "paymentId" = COALESCE("paymentId", $1),
             "paymentMethod" = COALESCE("paymentMethod", $2),
             "paidAt" = COALESCE("paidAt", $3::timestamp),
             "deliveredAt" = $4::timestamp,
             "completedAt" = $4::timestamp,
             "deliveredBy" = $5,
             "deliveryNote" = $6,
             "updatedAt" = timezone('UTC', now())
         WHERE id = $7`,
        paymentId,
        paymentMethod,
        paidAtIso,
        nowIso,
        principal.sub,
        deliveryNote,
        order.id,
      );

      const totalAmount = String(order.totalAmount).split('.')[0];
      const event: IntegrationEvent = {
        eventId: randomUUID(),
        eventName: 'order.completed',
        schemaVersion: 1,
        occurredAt: nowIso,
        producer: 'order',
        aggregateId: order.id,
        aggregateVersion: 1,
        correlationId: UUID_REGEX.test(correlationId)
          ? correlationId
          : randomUUID(),
        payload: {
          orderId: order.id,
          auctionId: order.auctionId,
          productId: order.productId,
          productTitle: order.productTitle,
          buyerId: order.buyerId,
          sellerId: order.sellerId,
          totalAmount,
          currency: 'VND',
          paymentMethod,
          deliveredAt: nowIso,
          completedAt: nowIso,
        },
      };

      await enqueueEvent(tx, event);
    });

    const updated = await this.prisma.order.findUniqueOrThrow({
      where: { id: orderId },
    });
    return mapOrderToResponse(updated);
  }

  /**
   * Hủy đơn hàng quá hạn/bùng thanh toán (chỉ ADMIN):
   * - Order: PENDING_PAYMENT -> CANCELLED
   * - Phát order.cancelled (reason: PAYMENT_DEFAULT) để:
   *   1) payment-service tịch thu cọc (FORFEITED) & thông báo DEPOSIT_FORFEITED
   *   2) product-service trả sản phẩm SOLD -> READY cho seller đấu giá lại
   */
  async cancelDefaultOrder(
    orderId: string,
    principal: Principal,
    body: CancelDefaultOrderInput,
    correlationId: string,
  ): Promise<OrderResponse> {
    if (principal.role !== 'ADMIN') {
      throw new ForbiddenException(
        'Forbidden: Only ADMIN can cancel defaulted orders',
      );
    }

    const reason =
      typeof body?.reason === 'string' ? body.reason.trim() : '';
    if (!reason || reason.length > 500) {
      throw new BadRequestException(
        'reason must be between 1 and 500 characters',
      );
    }

    await this.db.transaction(async (tx) => {
      const rows = await tx.query<LockedOrderRow>(
        `SELECT
           id,
           "auctionId",
           "productId",
           "buyerId",
           "sellerId",
           "totalAmount"::text,
           "depositAmount"::text,
           "payableAmount"::text,
           currency,
           status,
           "productTitle",
           "productThumbnail",
           "paymentId",
           "paymentMethod",
           "paidAt",
           "deliveredAt",
           "completedAt",
           "deliveryNote",
           "cancelledAt",
           "cancellationReason",
           "createdAt",
           "updatedAt",
           to_char(timezone('UTC', now()), 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "dbNow"
         FROM "Order"
         WHERE id = $1
         FOR UPDATE`,
        orderId,
      );

      const order = rows[0];
      if (!order) {
        throw new NotFoundException('Order not found');
      }
      if (order.status === 'CANCELLED') {
        return;
      }
      if (order.status !== 'PENDING_PAYMENT') {
        throw new ConflictException(
          'Only PENDING_PAYMENT orders can be cancelled for payment default',
        );
      }

      const nowIso = new Date(order.dbNow).toISOString();
      await tx.execute(
        `UPDATE "Order"
         SET status = 'CANCELLED'::"OrderStatus",
             "cancelledAt" = $1::timestamp,
             "cancelledBy" = $2,
             "cancellationReason" = $3,
             "updatedAt" = $1::timestamp
         WHERE id = $4`,
        nowIso,
        principal.sub,
        reason,
        order.id,
      );

      const totalAmount = String(order.totalAmount).split('.')[0];
      await enqueueEvent(tx, {
        eventId: randomUUID(),
        eventName: 'order.cancelled',
        schemaVersion: 1,
        occurredAt: nowIso,
        producer: 'order',
        aggregateId: order.id,
        aggregateVersion: 1,
        correlationId: UUID_REGEX.test(correlationId)
          ? correlationId
          : randomUUID(),
        payload: {
          orderId: order.id,
          auctionId: order.auctionId,
          productId: order.productId,
          productTitle: order.productTitle,
          buyerId: order.buyerId,
          sellerId: order.sellerId,
          totalAmount,
          currency: 'VND',
          reason: 'PAYMENT_DEFAULT',
          note: reason,
          cancelledAt: nowIso,
        },
      });
    });

    const updated = await this.prisma.order.findUniqueOrThrow({
      where: { id: orderId },
    });
    return mapOrderToResponse(updated);
  }
}
