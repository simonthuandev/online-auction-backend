import { describe, expect, it, vi } from 'vitest';
import { computeSoftCloseExtension } from './soft-close.domain.js';
import { AuctionBidService } from './auction-bid.service.js';

describe('computeSoftCloseExtension', () => {
  const endTime = new Date('2026-12-28T12:00:00.000Z');

  it('extends endTime when bid lands inside softCloseWindowSeconds', () => {
    const now = new Date('2026-12-28T11:59:15.000Z'); // 45s left
    const res = computeSoftCloseExtension({
      now,
      endTime,
      softCloseWindowSeconds: 120,
      softCloseExtendSeconds: 120,
      extensionCount: 0,
      maxExtensions: 10,
    });

    expect(res.extended).toBe(true);
    expect(res.nextEndTime.toISOString()).toBe('2026-12-28T12:01:15.000Z');
    expect(res.nextExtensionCount).toBe(1);
  });

  it('does not extend when bid is outside softCloseWindowSeconds', () => {
    const now = new Date('2026-12-28T11:55:00.000Z'); // 5 min left
    const res = computeSoftCloseExtension({
      now,
      endTime,
      softCloseWindowSeconds: 120,
      softCloseExtendSeconds: 120,
      extensionCount: 0,
      maxExtensions: 10,
    });

    expect(res.extended).toBe(false);
    expect(res.nextEndTime.toISOString()).toBe(endTime.toISOString());
    expect(res.nextExtensionCount).toBe(0);
  });

  it('stops extending once extensionCount reaches maxExtensions', () => {
    const now = new Date('2026-12-28T11:59:30.000Z');
    const res = computeSoftCloseExtension({
      now,
      endTime,
      softCloseWindowSeconds: 120,
      softCloseExtendSeconds: 120,
      extensionCount: 10,
      maxExtensions: 10,
    });

    expect(res.extended).toBe(false);
    expect(res.nextEndTime.toISOString()).toBe(endTime.toISOString());
    expect(res.nextExtensionCount).toBe(10);
  });

  it('is disabled when softCloseWindowSeconds is 0', () => {
    const now = new Date('2026-12-28T11:59:50.000Z');
    const res = computeSoftCloseExtension({
      now,
      endTime,
      softCloseWindowSeconds: 0,
      softCloseExtendSeconds: 120,
      extensionCount: 0,
      maxExtensions: 10,
    });

    expect(res.extended).toBe(false);
    expect(res.nextEndTime.toISOString()).toBe(endTime.toISOString());
  });
});

describe('AuctionBidService soft-close integration', () => {
  it('updates endTime + extensionCount and emits Socket.IO soft-close fields without altering bid.placed RMQ payload', async () => {
    const auctionId = '11111111-1111-4111-8111-111111111111';
    const productId = '22222222-2222-4222-8222-222222222222';
    const sellerId = '33333333-3333-4333-8333-333333333333';
    const bidderId = '44444444-4444-4444-8444-444444444444';

    const executedSql: Array<{ sql: string; params: unknown[] }> = [];
    let savedRequestHash = '';
    const tx = {
      query: vi.fn(async (sql: string) => {
        if (sql.includes('FROM "IdempotencyRecord"')) {
          return [{ requestHash: savedRequestHash, response: null, statusCode: null }];
        }
        if (sql.includes('FROM "Auction"')) {
          return [
            {
              id: auctionId,
              productId,
              sellerId,
              productTitle: 'Rolex Datejust',
              startingPrice: '10000000',
              currentPrice: '10000000',
              bidIncrement: '500000',
              depositAmount: '0',
              softCloseWindowSeconds: 120,
              softCloseExtendSeconds: 120,
              extensionCount: 0,
              maxExtensions: 10,
              currency: 'VND',
              startTime: '2026-12-28T11:00:00.000Z',
              endTime: '2026-12-28T12:00:00.000Z',
              status: 'ACTIVE',
              leadingBidderId: null,
              version: 1,
              dbNow: '2026-12-28T11:59:30.000Z',
            },
          ];
        }
        if (sql.includes('INSERT INTO "Bid"')) {
          return [
            {
              id: '55555555-5555-4555-8555-555555555555',
              auctionId,
              bidderId,
              amount: '10500000',
              createdAt: '2026-12-28T11:59:30.000Z',
            },
          ];
        }
        return [];
      }),
      execute: vi.fn(async (sql: string, ...params: unknown[]) => {
        if (sql.includes('INSERT INTO "IdempotencyRecord"')) {
          savedRequestHash = String(params[4]);
        }
        executedSql.push({ sql, params });
        return 1;
      }),
    };

    const db = {
      transaction: vi.fn(async (fn: (t: typeof tx) => Promise<unknown>) =>
        fn(tx),
      ),
      query: vi.fn(async () => []),
      execute: vi.fn(async () => 1),
    };

    const publishBidUpdate = vi.fn();
    const realtime = { publishBidUpdate };

    const service = new AuctionBidService(
      db as never,
      realtime as never,
      undefined,
    );

    await service.placeBid(bidderId, auctionId, 'idem-soft-close-1', {
      amount: '10500000',
    });

    // Verify Auction UPDATE extended endTime and incremented extensionCount
    const updateCall = executedSql.find((c) => c.sql.includes('UPDATE "Auction"'));
    expect(updateCall).toBeDefined();
    expect(updateCall!.sql).toContain('"endTime" = $4::timestamp');
    expect(updateCall!.sql).toContain('"extensionCount" = $5');
    expect(updateCall!.params[3]).toBe('2026-12-28T12:01:30.000Z');
    expect(updateCall!.params[4]).toBe(1);

    // Verify outbox bid.placed payload has exact v1 keys (no extra fields for ai-service)
    const outboxCall = executedSql.find((c) =>
      c.sql.includes('INSERT INTO "OutboxEvent"'),
    );
    expect(outboxCall).toBeDefined();
    const rawJson = outboxCall!.params.find(
      (p): p is string => typeof p === 'string' && p.startsWith('{'),
    );
    expect(rawJson).toBeDefined();
    const envelope = JSON.parse(rawJson!);
    expect(Object.keys(envelope.payload).sort()).toEqual([
      'auctionId',
      'bidTime',
      'currency',
      'currentPrice',
      'newBidderId',
      'previousBidderId',
      'productId',
      'productTitle',
    ]);

    // Verify Socket.IO payload includes soft-close metadata
    expect(publishBidUpdate).toHaveBeenCalledTimes(1);
    const [, socketPayload] = publishBidUpdate.mock.calls[0]!;
    expect(socketPayload).toMatchObject({
      auctionId,
      currentPrice: '10500000',
      version: 2,
      endTime: '2026-12-28T12:01:30.000Z',
      extended: true,
      extensionCount: 1,
    });
  });
});
