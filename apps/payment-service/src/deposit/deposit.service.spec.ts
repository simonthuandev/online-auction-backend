import { describe, expect, it, vi, beforeEach } from 'vitest';
import { randomUUID } from 'node:crypto';
import { ConflictException, ForbiddenException } from '@nestjs/common';
import { DepositStatus } from '@prisma/client/payment/index.js';
import { DepositService } from './deposit.service.js';

describe('DepositService', () => {
  const auctionId = randomUUID();
  const sellerId = randomUUID();
  const winnerId = randomUUID();
  const loserId = randomUUID();
  const cardId = randomUUID();
  const orderId = randomUUID();
  const nowIso = '2026-12-28T03:00:00.000Z';

  let mockDb: any;
  let mockPrisma: any;
  let mockInternalHttp: any;
  let service: DepositService;

  beforeEach(() => {
    mockDb = { query: vi.fn(), execute: vi.fn(), transaction: vi.fn() };
    mockPrisma = {
      savedCard: { findUnique: vi.fn() },
      auctionDeposit: {
        findMany: vi.fn(),
        count: vi.fn(),
        findUnique: vi.fn(),
      },
    };
    mockInternalHttp = { auctionDepositContext: vi.fn() };
    service = new DepositService(mockDb, mockPrisma, mockInternalHttp);
  });

  it('rejects seller depositing on own auction (403) and ended auction (409)', async () => {
    mockInternalHttp.auctionDepositContext.mockResolvedValueOnce({
      auctionId,
      sellerId,
      status: 'ACTIVE',
      startingPrice: '10000000',
      depositRateBps: 1000,
      depositAmount: '1000000',
      productTitle: 'Watch',
    });
    await expect(
      service.payDeposit(
        { sub: sellerId, role: 'SELLER', type: 'access', exp: 9999999999 },
        'dep-key-1234',
        { auctionId, cardId },
        randomUUID(),
      ),
    ).rejects.toBeInstanceOf(ForbiddenException);

    mockInternalHttp.auctionDepositContext.mockResolvedValueOnce({
      auctionId,
      sellerId,
      status: 'ENDED',
      startingPrice: '10000000',
      depositRateBps: 1000,
      depositAmount: '1000000',
      productTitle: 'Watch',
    });
    await expect(
      service.payDeposit(
        { sub: winnerId, role: 'USER', type: 'access', exp: 9999999999 },
        'dep-key-1235',
        { auctionId, cardId },
        randomUUID(),
      ),
    ).rejects.toBeInstanceOf(ConflictException);
  });

  it('settles auction.ended: winner -> APPLIED (deposit.applied), loser -> REFUNDED (deposit.refunded)', async () => {
    const winDepId = randomUUID();
    const loseDepId = randomUUID();
    const executed: Array<{ sql: string; values: unknown[] }> = [];
    const tx = {
      query: vi.fn().mockResolvedValueOnce([
        {
          id: winDepId,
          auctionId,
          userId: winnerId,
          cardBrand: 'VISA',
          cardLast4: '4242',
          amount: '1000000.00',
          status: DepositStatus.HELD,
        },
        {
          id: loseDepId,
          auctionId,
          userId: loserId,
          cardBrand: 'MASTERCARD',
          cardLast4: '0004',
          amount: '1000000.00',
          status: DepositStatus.HELD,
        },
      ]),
      execute: vi.fn(async (sql: string, ...values: unknown[]) => {
        executed.push({ sql, values });
      }),
    } as any;

    await service.handleAuctionEnded(tx, {
      eventId: randomUUID(),
      eventName: 'auction.ended',
      schemaVersion: 1,
      occurredAt: nowIso,
      producer: 'auction',
      aggregateId: auctionId,
      aggregateVersion: 5,
      correlationId: randomUUID(),
      payload: {
        auctionId,
        productId: randomUUID(),
        productTitle: 'Watch',
        productThumbnail: null,
        sellerId,
        winnerId,
        finalPrice: '15000000',
        currency: 'VND',
        endedAt: nowIso,
      },
    });

    expect(executed[0].sql).toContain("status = 'APPLIED'");
    expect(executed[1].values[4]).toBe('deposit.applied');
    expect(executed[2].sql).toContain("status = 'REFUNDED'");
    expect(executed[3].values[4]).toBe('deposit.refunded');
  });

  it('forfeits winner deposit and expires pending attempts on order.cancelled (PAYMENT_DEFAULT)', async () => {
    const depId = randomUUID();
    const executed: Array<{ sql: string; values: unknown[] }> = [];
    const tx = {
      query: vi.fn().mockResolvedValueOnce([
        {
          id: depId,
          auctionId,
          userId: winnerId,
          amount: '1000000.00',
          status: DepositStatus.APPLIED,
        },
      ]),
      execute: vi.fn(async (sql: string, ...values: unknown[]) => {
        executed.push({ sql, values });
      }),
    } as any;

    await service.handleOrderCancelled(tx, {
      eventId: randomUUID(),
      eventName: 'order.cancelled',
      schemaVersion: 1,
      occurredAt: nowIso,
      producer: 'order',
      aggregateId: orderId,
      aggregateVersion: 1,
      correlationId: randomUUID(),
      payload: {
        orderId,
        auctionId,
        productId: randomUUID(),
        productTitle: 'Watch',
        buyerId: winnerId,
        sellerId,
        totalAmount: '15000000',
        currency: 'VND',
        reason: 'PAYMENT_DEFAULT',
        note: 'Quá hạn 7 ngày',
        cancelledAt: nowIso,
      },
    });

    expect(executed[0].sql).toContain('UPDATE "PaymentAttempt"');
    expect(executed[1].sql).toContain("status = 'FORFEITED'");
    expect(executed[2].values[4]).toBe('deposit.forfeited');
  });
});
