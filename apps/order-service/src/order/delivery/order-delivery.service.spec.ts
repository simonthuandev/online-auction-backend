import { describe, it, expect, vi, beforeEach } from 'vitest';
import { randomUUID } from 'node:crypto';
import {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  NotFoundException,
} from '@nestjs/common';
import { OrderStatus } from '@prisma/client/order/index.js';
import { Decimal } from '@prisma/client/order/runtime/library.js';
import { InternalResponseError } from '../../../../../libs/common/src/platform/internal-http.js';
import { OrderDeliveryService } from './order-delivery.service.js';

describe('OrderDeliveryService', () => {
  const admin = { sub: randomUUID(), role: 'ADMIN' } as any;
  const user = { sub: randomUUID(), role: 'USER' } as any;
  const orderId = randomUUID();
  const auctionId = randomUUID();
  const productId = randomUUID();
  const buyerId = randomUUID();
  const sellerId = randomUUID();
  const paymentId = randomUUID();
  const correlationId = randomUUID();
  const now = new Date('2026-12-28T01:00:00.000Z');

  let mockDb: any;
  let mockPrisma: any;
  let mockInternalHttp: any;
  let service: OrderDeliveryService;

  const baseOrder = {
    id: orderId,
    auctionId,
    productId,
    buyerId,
    sellerId,
    totalAmount: new Decimal(15000000),
    depositAmount: new Decimal(1500000),
    payableAmount: new Decimal(13500000),
    currency: 'VND',
    status: OrderStatus.PAID,
    productTitle: 'Leica M6',
    productThumbnail: null,
    paymentId,
    paymentMethod: 'VNPAY',
    paidAt: now,
    deliveredAt: null,
    completedAt: null,
    deliveredBy: null,
    deliveryNote: null,
    cancelledAt: null,
    cancelledBy: null,
    cancellationReason: null,
    createdAt: now,
    updatedAt: now,
  };

  beforeEach(() => {
    mockDb = {
      transaction: vi.fn(),
    };
    mockPrisma = {
      order: {
        findUnique: vi.fn(),
        findUniqueOrThrow: vi.fn(),
      },
    };
    mockInternalHttp = {
      confirmOrderCodPayment: vi.fn(),
    };
    service = new OrderDeliveryService(mockDb, mockPrisma, mockInternalHttp);
  });

  it('throws 403 Forbidden for non-ADMIN caller', async () => {
    await expect(
      service.deliverOrder(orderId, user, undefined, correlationId),
    ).rejects.toBeInstanceOf(ForbiddenException);
  });

  it('throws 400 BadRequest when deliveryNote exceeds 500 characters', async () => {
    await expect(
      service.deliverOrder(
        orderId,
        admin,
        { deliveryNote: 'a'.repeat(501) },
        correlationId,
      ),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('throws 404 NotFound when order does not exist', async () => {
    mockPrisma.order.findUnique.mockResolvedValueOnce(null);
    await expect(
      service.deliverOrder(orderId, admin, undefined, correlationId),
    ).rejects.toBeInstanceOf(NotFoundException);
  });

  it('returns existing order idempotently when already COMPLETED', async () => {
    const completed = {
      ...baseOrder,
      status: OrderStatus.COMPLETED,
      deliveredAt: now,
      completedAt: now,
    };
    mockPrisma.order.findUnique.mockResolvedValueOnce(completed);

    const res = await service.deliverOrder(orderId, admin, undefined, correlationId);
    expect(res.status).toBe('COMPLETED');
    expect(mockDb.transaction).not.toHaveBeenCalled();
    expect(mockInternalHttp.confirmOrderCodPayment).not.toHaveBeenCalled();
  });

  it('throws 409 Conflict for CANCELLED order', async () => {
    mockPrisma.order.findUnique.mockResolvedValueOnce({
      ...baseOrder,
      status: OrderStatus.CANCELLED,
    });

    await expect(
      service.deliverOrder(orderId, admin, undefined, correlationId),
    ).rejects.toBeInstanceOf(ConflictException);
  });

  it('transitions online PAID order to COMPLETED and enqueues order.completed event', async () => {
    mockPrisma.order.findUnique.mockResolvedValueOnce(baseOrder);
    const executed: Array<{ sql: string; values: unknown[] }> = [];
    mockDb.transaction.mockImplementationOnce(async (cb: any) => {
      const tx = {
        query: vi.fn().mockResolvedValueOnce([
          {
            ...baseOrder,
            totalAmount: '15000000.00',
            depositAmount: '1500000.00',
            payableAmount: '13500000.00',
            dbNow: now.toISOString(),
          },
        ]),
        execute: vi.fn(async (sql: string, ...values: unknown[]) => {
          executed.push({ sql, values });
        }),
      };
      return cb(tx);
    });
    mockPrisma.order.findUniqueOrThrow.mockResolvedValueOnce({
      ...baseOrder,
      status: OrderStatus.COMPLETED,
      deliveredAt: now,
      completedAt: now,
      deliveryNote: 'Giao tận nơi',
    });

    const res = await service.deliverOrder(
      orderId,
      admin,
      { deliveryNote: '  Giao tận nơi  ' },
      correlationId,
    );

    expect(mockInternalHttp.confirmOrderCodPayment).not.toHaveBeenCalled();
    expect(executed).toHaveLength(2);
    expect(executed[0].sql).toContain("status = 'COMPLETED'");
    expect(executed[1].sql).toContain('INSERT INTO "OutboxEvent"');
    expect(executed[1].values[3]).toBe('order_exchange');
    expect(executed[1].values[4]).toBe('order.completed');
    expect(res.status).toBe('COMPLETED');
    expect(res.deliveryNote).toBe('Giao tận nơi');
    expect(res.depositAmount).toBe('1500000');
    expect(res.payableAmount).toBe('13500000');
  });

  it('confirms COD payment internally then jumps PENDING_PAYMENT -> COMPLETED', async () => {
    const unpaidOrder = {
      ...baseOrder,
      status: OrderStatus.PENDING_PAYMENT,
      paymentId: null,
      paymentMethod: null,
      paidAt: null,
    };
    mockPrisma.order.findUnique.mockResolvedValueOnce(unpaidOrder);
    mockInternalHttp.confirmOrderCodPayment.mockResolvedValueOnce({
      id: paymentId,
      orderId,
      userId: buyerId,
      amount: '13500000',
      currency: 'VND',
      status: 'SUCCESS',
      paymentUrl: null,
      paymentMethod: 'COD',
      expiresAt: null,
    });

    const executed: Array<{ sql: string; values: unknown[] }> = [];
    mockDb.transaction.mockImplementationOnce(async (cb: any) => {
      const tx = {
        query: vi.fn().mockResolvedValueOnce([
          {
            ...unpaidOrder,
            totalAmount: '15000000.00',
            depositAmount: '1500000.00',
            payableAmount: '13500000.00',
            dbNow: now.toISOString(),
          },
        ]),
        execute: vi.fn(async (sql: string, ...values: unknown[]) => {
          executed.push({ sql, values });
        }),
      };
      return cb(tx);
    });
    mockPrisma.order.findUniqueOrThrow.mockResolvedValueOnce({
      ...unpaidOrder,
      status: OrderStatus.COMPLETED,
      paymentId,
      paymentMethod: 'COD',
      paidAt: now,
      deliveredAt: now,
      completedAt: now,
    });

    const res = await service.deliverOrder(orderId, admin, undefined, correlationId);

    expect(mockInternalHttp.confirmOrderCodPayment).toHaveBeenCalledWith(
      orderId,
      correlationId,
    );
    expect(executed[0].values[0]).toBe(paymentId);
    expect(executed[0].values[1]).toBe('COD');
    expect(executed[1].values[4]).toBe('order.completed');
    expect(res.status).toBe('COMPLETED');
    expect(res.paymentMethod).toBe('COD');
    expect(res.paidAt).toBe(now.toISOString());
    expect(res.completedAt).toBe(now.toISOString());
  });

  it('throws 409 Conflict when PENDING_PAYMENT order has no active COD payment', async () => {
    mockPrisma.order.findUnique.mockResolvedValueOnce({
      ...baseOrder,
      status: OrderStatus.PENDING_PAYMENT,
      paymentId: null,
      paymentMethod: null,
      paidAt: null,
    });
    mockInternalHttp.confirmOrderCodPayment.mockRejectedValueOnce(
      new InternalResponseError(404, 'No payment found'),
    );

    await expect(
      service.deliverOrder(orderId, admin, undefined, correlationId),
    ).rejects.toBeInstanceOf(ConflictException);
    expect(mockDb.transaction).not.toHaveBeenCalled();
  });

  describe('cancelDefaultOrder', () => {
    it('cancels PENDING_PAYMENT order and enqueues order.cancelled PAYMENT_DEFAULT', async () => {
      const executed: Array<{ sql: string; values: unknown[] }> = [];
      mockDb.transaction.mockImplementationOnce(async (cb: any) =>
        cb({
          query: vi.fn().mockResolvedValueOnce([
            {
              ...baseOrder,
              status: OrderStatus.PENDING_PAYMENT,
              totalAmount: '15000000.00',
              depositAmount: '1500000.00',
              payableAmount: '13500000.00',
              dbNow: now.toISOString(),
            },
          ]),
          execute: vi.fn(async (sql: string, ...values: unknown[]) => {
            executed.push({ sql, values });
          }),
        }),
      );
      mockPrisma.order.findUniqueOrThrow.mockResolvedValueOnce({
        ...baseOrder,
        status: OrderStatus.CANCELLED,
        cancelledAt: now,
        cancellationReason: 'Quá hạn 7 ngày',
      });

      const res = await service.cancelDefaultOrder(
        orderId,
        admin,
        { reason: 'Quá hạn 7 ngày' },
        correlationId,
      );
      expect(res.status).toBe('CANCELLED');
      expect(executed[0].sql).toContain("status = 'CANCELLED'");
      expect(executed[1].values[3]).toBe('order_exchange');
      expect(executed[1].values[4]).toBe('order.cancelled');
    });

    it('rejects cancelling a PAID order with 409', async () => {
      mockDb.transaction.mockImplementationOnce(async (cb: any) =>
        cb({
          query: vi.fn().mockResolvedValueOnce([
            {
              ...baseOrder,
              status: OrderStatus.PAID,
              totalAmount: '15000000.00',
              depositAmount: '0.00',
              payableAmount: '15000000.00',
              dbNow: now.toISOString(),
            },
          ]),
          execute: vi.fn(),
        }),
      );
      await expect(
        service.cancelDefaultOrder(
          orderId,
          admin,
          { reason: 'Hủy' },
          correlationId,
        ),
      ).rejects.toBeInstanceOf(ConflictException);
    });
  });
});
