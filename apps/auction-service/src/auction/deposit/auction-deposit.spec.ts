import { describe, expect, it, vi, beforeEach } from 'vitest';
import { randomUUID } from 'node:crypto';
import { ForbiddenException } from '@nestjs/common';
import {
  calculateDepositAmount,
  resolveTieredDepositRateBps,
} from './auction-deposit.domain.js';
import { AuctionDepositService } from './auction-deposit.service.js';
import { AuctionBidService } from '../bid/auction-bid.service.js';

describe('4-tier deposit policy (exact BigInt VND)', () => {
  it('resolves exact bps boundaries for <10M, 10M..<50M, 50M..<150M, >=150M', () => {
    expect(resolveTieredDepositRateBps(9_999_999n)).toBe(500);
    expect(resolveTieredDepositRateBps(10_000_000n)).toBe(1000);
    expect(resolveTieredDepositRateBps(49_999_999n)).toBe(1000);
    expect(resolveTieredDepositRateBps(50_000_000n)).toBe(1500);
    expect(resolveTieredDepositRateBps(149_999_999n)).toBe(1500);
    expect(resolveTieredDepositRateBps(150_000_000n)).toBe(2000);
    expect(resolveTieredDepositRateBps(250_000_000n)).toBe(2000);
  });

  it('rounds up to exact single VND dong without rounding to 1000', () => {
    expect(calculateDepositAmount(5_555_000n, 1000)).toBe(555_500n);
    expect(calculateDepositAmount(2_800_000n, 500)).toBe(140_000n);
    expect(calculateDepositAmount(1_000_001n, 500)).toBe(50_001n);
    expect(calculateDepositAmount(185_000_000n, 2000)).toBe(37_000_000n);
    expect(calculateDepositAmount(100_000n, 0)).toBe(0n);
  });
});

describe('AuctionDepositService & Bid Guard', () => {
  const auctionId = randomUUID();
  const userId = randomUUID();
  const sellerId = randomUUID();
  const depositId = randomUUID();

  let mockDb: any;
  let mockPrisma: any;
  let mockInternalHttp: any;
  let service: AuctionDepositService;

  beforeEach(() => {
    mockDb = { query: vi.fn(), execute: vi.fn(), transaction: vi.fn() };
    mockPrisma = {
      auction: { findUnique: vi.fn() },
      auctionDepositPass: { findUnique: vi.fn() },
    };
    mockInternalHttp = { checkDeposit: vi.fn() };
    service = new AuctionDepositService(mockDb, mockPrisma, mockInternalHttp);
  });

  it('falls back to internal payment-service checkDeposit when pass missing locally', async () => {
    mockPrisma.auction.findUnique.mockResolvedValueOnce({
      id: auctionId,
      depositRateBps: 1000,
      depositAmount: { toFixed: () => '1400000' },
    });
    mockPrisma.auctionDepositPass.findUnique.mockResolvedValueOnce(null);
    mockInternalHttp.checkDeposit.mockResolvedValueOnce({
      hasDeposit: true,
      depositId,
      amount: '1400000',
      status: 'HELD',
    });

    const res = await service.getMyDepositStatus(
      auctionId,
      userId,
      randomUUID(),
    );
    expect(res).toEqual({
      auctionId,
      depositRequired: true,
      depositRateBps: 1000,
      depositAmount: '1400000',
      hasDeposit: true,
      depositStatus: 'HELD',
    });
    expect(mockDb.execute).toHaveBeenCalledTimes(1);
  });

  it('upserts AuctionDepositPass on deposit.held and updates to REFUNDED', async () => {
    const tx = { execute: vi.fn() } as any;
    await service.handleDepositEvent(tx, {
      eventId: randomUUID(),
      eventName: 'deposit.held',
      schemaVersion: 1,
      occurredAt: new Date().toISOString(),
      producer: 'payment',
      aggregateId: depositId,
      aggregateVersion: 1,
      correlationId: randomUUID(),
      payload: {
        depositId,
        auctionId,
        userId,
        amount: '1400000',
        currency: 'VND',
        cardBrand: 'VISA',
        cardLast4: '4242',
        heldAt: new Date().toISOString(),
      },
    });
    expect(tx.execute.mock.calls[0][6]).toBe('HELD');

    await service.handleDepositEvent(tx, {
      eventId: randomUUID(),
      eventName: 'deposit.refunded',
      schemaVersion: 1,
      occurredAt: new Date().toISOString(),
      producer: 'payment',
      aggregateId: depositId,
      aggregateVersion: 2,
      correlationId: randomUUID(),
      payload: {
        depositId,
        auctionId,
        userId,
        amount: '1400000',
        currency: 'VND',
        cardBrand: 'VISA',
        cardLast4: '4242',
        settledAt: new Date().toISOString(),
      },
    });
    expect(tx.execute.mock.calls[1][6]).toBe('REFUNDED');
  });

  it('blocks placeBid with 403 DEPOSIT_REQUIRED when auction requires deposit and bidder has no HELD pass', async () => {
    let capturedHash = '';
    const tx = {
      execute: vi.fn(async (sql: string, ...args: unknown[]) => {
        if (sql.includes('INSERT INTO "IdempotencyRecord"')) {
          capturedHash = String(args[4]);
        }
      }),
      query: vi.fn(async (sql: string) => {
        if (sql.includes('SELECT "requestHash"')) {
          return [{ requestHash: capturedHash, response: null, statusCode: null }];
        }
        if (sql.includes('FROM "Auction"')) {
          return [
            {
              id: auctionId,
              productId: randomUUID(),
              sellerId,
              productTitle: 'Rolex',
              startingPrice: '10000000',
              currentPrice: '10000000',
              bidIncrement: '500000',
              depositAmount: '1000000',
              currency: 'VND',
              startTime: new Date('2026-12-27T00:00:00Z'),
              endTime: new Date('2026-12-29T00:00:00Z'),
              status: 'ACTIVE',
              leadingBidderId: null,
              version: 1,
              dbNow: new Date('2026-12-28T00:00:00Z'),
            },
          ];
        }
        if (sql.includes('FROM "AuctionDepositPass"')) {
          return [];
        }
        return [];
      }),
    };
    const db = {
      query: vi.fn(),
      execute: vi.fn(),
      transaction: vi.fn(async (cb: any) => cb(tx)),
    };
    const bidSvc = new AuctionBidService(db, { publishBidUpdate: vi.fn() } as any);

    await expect(
      bidSvc.placeBid(userId, auctionId, 'idemp-key-deposit-1', {
        amount: '10000000',
      }),
    ).rejects.toThrow(ForbiddenException);
  });
});
