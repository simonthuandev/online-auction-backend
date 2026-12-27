import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  DEFAULT_SEED_DATA_PATH,
  buildAuctionSchedule,
  deterministicUuid,
  normalizeImages,
  parseAndValidateSeedData,
  readSeedJsonFile,
} from './seed-lib.mjs';

const UUID_V5_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function makeBaseRaw() {
  return {
    users: [
      {
        key: 'admin',
        id: '10000000-0000-4000-8000-000000000001',
        email: 'admin@auction.test',
        name: 'Admin',
        role: 'ADMIN',
      },
      {
        key: 'seller',
        id: '10000000-0000-4000-8000-000000000002',
        email: 'seller@auction.test',
        name: 'Seller',
        role: 'SELLER',
      },
      {
        key: 'bidder',
        id: '10000000-0000-4000-8000-000000000003',
        email: 'bidder@auction.test',
        name: 'Bidder',
        role: 'USER',
      },
    ],
    categories: [{ key: 'cat-1', name: 'Category 1', description: 'Desc' }],
    products: [
      {
        key: 'prod-1',
        sellerKey: 'seller',
        categoryKey: 'cat-1',
        title: 'Product 1',
        description: 'Description 1',
        condition: 'NEW',
        status: 'READY',
        images: [{ url: '', isPrimary: true }],
        specifications: [{ label: 'Brand', value: 'Test' }],
        appraisal: null,
      },
    ],
    auctions: [
      {
        key: 'auc-1',
        productKey: 'prod-1',
        startingPrice: '1000000',
        bidIncrement: '100000',
        startOffsetMinutes: 5,
        durationMinutes: 60,
      },
    ],
  };
}

describe('deterministicUuid', () => {
  it('returns stable RFC 4122 UUIDv5 values for identical inputs', () => {
    const a = deterministicUuid('product', 'leica-m6-classic-1994');
    const b = deterministicUuid('product', 'leica-m6-classic-1994');
    expect(a).toBe(b);
    expect(a).toMatch(UUID_V5_REGEX);
  });

  it('produces distinct UUIDs across namespaces and keys', () => {
    const p = deterministicUuid('product', 'item-1');
    const a = deterministicUuid('auction', 'item-1');
    const p2 = deterministicUuid('product', 'item-2');
    expect(new Set([p, a, p2]).size).toBe(3);
  });

  it('rejects empty namespace or key', () => {
    expect(() => deterministicUuid('', 'key')).toThrow();
    expect(() => deterministicUuid('ns', '   ')).toThrow();
  });
});

describe('normalizeImages', () => {
  it('filters blank placeholder URLs cleanly', () => {
    expect(
      normalizeImages([{ url: '', isPrimary: true }, { url: '   ' }], 'p'),
    ).toEqual([]);
  });

  it('promotes the first valid URL to primary when none is marked', () => {
    expect(
      normalizeImages(
        [
          { url: '' },
          { url: 'https://cdn.example.test/a.jpg' },
          { url: 'https://cdn.example.test/b.jpg' },
        ],
        'p',
      ),
    ).toEqual([
      { url: 'https://cdn.example.test/a.jpg', isPrimary: true },
      { url: 'https://cdn.example.test/b.jpg', isPrimary: false },
    ]);
  });

  it('preserves a single explicit primary image', () => {
    expect(
      normalizeImages(
        [
          { url: 'https://cdn.example.test/a.jpg', isPrimary: false },
          { url: 'https://cdn.example.test/b.jpg', isPrimary: true },
        ],
        'p',
      ),
    ).toEqual([
      { url: 'https://cdn.example.test/a.jpg', isPrimary: false },
      { url: 'https://cdn.example.test/b.jpg', isPrimary: true },
    ]);
  });

  it('rejects more than one primary image', () => {
    expect(() =>
      normalizeImages(
        [
          { url: 'https://cdn.example.test/a.jpg', isPrimary: true },
          { url: 'https://cdn.example.test/b.jpg', isPrimary: true },
        ],
        'p',
      ),
    ).toThrow(/at most 1/);
  });

  it('rejects non-http(s) image URLs', () => {
    expect(() =>
      normalizeImages([{ url: 'javascript:alert(1)', isPrimary: true }], 'p'),
    ).toThrow(/http:\/\/ or https:\/\//);
  });
});

describe('parseAndValidateSeedData', () => {
  it('validates the committed seed-data.json against all business constraints', () => {
    const raw = readSeedJsonFile(DEFAULT_SEED_DATA_PATH);
    const parsed = parseAndValidateSeedData(raw);

    expect(parsed.summary.userCount).toBe(6);
    expect(parsed.summary.roleCounts).toEqual({
      ADMIN: 1,
      SELLER: 3,
      USER: 2,
    });

    // Preserve the 4 original E2E user IDs and emails
    expect(parsed.users.slice(0, 4).map((u) => [u.id, u.email])).toEqual([
      ['10000000-0000-4000-8000-000000000001', 'admin@auction.test'],
      ['10000000-0000-4000-8000-000000000002', 'seller@auction.test'],
      ['10000000-0000-4000-8000-000000000003', 'bidder@auction.test'],
      ['10000000-0000-4000-8000-000000000004', 'bidder2@auction.test'],
    ]);

    expect(parsed.summary.categoryCount).toBe(10);
    expect(parsed.summary.productCount).toBe(30);
    expect(parsed.summary.productStatusCounts).toEqual({
      RESERVED: 15,
      READY: 12,
      DRAFT: 3,
    });

    // All 30 products have appraisal: null as requested
    expect(parsed.products.every((p) => p.appraisal === null)).toBe(true);

    expect(parsed.summary.auctionCount).toBe(15);
    expect(parsed.summary.auctionOffsetCounts).toEqual({
      '+5m': 8,
      '+30m': 7,
    });

    // Duration range 30..360 minutes, BigInt-positive prices, 4-tier deposit & soft-close
    for (const auc of parsed.auctions) {
      expect(auc.durationMinutes).toBeGreaterThanOrEqual(30);
      expect(auc.durationMinutes).toBeLessThanOrEqual(360);
      expect(BigInt(auc.startingPrice)).toBeGreaterThan(0n);
      expect(BigInt(auc.bidIncrement)).toBeGreaterThan(0n);
      expect(auc.requireDeposit).toBe(true);
      expect([500, 1000, 1500, 2000]).toContain(auc.depositRateBps);
      expect(BigInt(auc.depositAmount)).toBeGreaterThan(0n);
      expect(auc.softCloseWindowSeconds).toBe(120);
      expect(auc.softCloseExtendSeconds).toBe(120);
      expect(auc.maxExtensions).toBe(10);
    }

    // All 3 sellers participate in auctions
    expect(new Set(parsed.auctions.map((a) => a.sellerKey)).size).toBe(3);

    // Every auction links to a product marked RESERVED
    const reservedIds = new Set(
      parsed.products
        .filter((p) => p.effectiveStatus === 'RESERVED')
        .map((p) => p.id),
    );
    expect(reservedIds.size).toBe(15);
    for (const auc of parsed.auctions) {
      expect(reservedIds.has(auc.productId)).toBe(true);
    }
  });

  it('rejects a non-SELLER user referenced as sellerKey', () => {
    const raw = makeBaseRaw();
    raw.products[0].sellerKey = 'bidder';
    expect(() => parseAndValidateSeedData(raw)).toThrow(/must have role SELLER/);
  });

  it('rejects unknown categoryKey', () => {
    const raw = makeBaseRaw();
    raw.products[0].categoryKey = 'missing-category';
    expect(() => parseAndValidateSeedData(raw)).toThrow(/unknown category/);
  });

  it('rejects duplicate auctions for the same productKey', () => {
    const raw = makeBaseRaw();
    raw.auctions.push({
      key: 'auc-2',
      productKey: 'prod-1',
      startingPrice: '2000000',
      bidIncrement: '100000',
      startOffsetMinutes: 30,
      durationMinutes: 60,
    });
    expect(() => parseAndValidateSeedData(raw)).toThrow(/Duplicate auction/);
  });

  it('rejects float, zero, or numeric VND prices', () => {
    for (const bad of ['1000.50', '0', '-500', 1000000]) {
      const raw = makeBaseRaw();
      // @ts-expect-error testing invalid runtime input
      raw.auctions[0].startingPrice = bad;
      expect(() => parseAndValidateSeedData(raw)).toThrow(/BigInt-safe|greater than 0/);
    }
  });

  it('rejects non-positive startOffsetMinutes or durationMinutes', () => {
    const raw1 = makeBaseRaw();
    raw1.auctions[0].startOffsetMinutes = 0;
    expect(() => parseAndValidateSeedData(raw1)).toThrow(/startOffsetMinutes/);

    const raw2 = makeBaseRaw();
    raw2.auctions[0].durationMinutes = -10;
    expect(() => parseAndValidateSeedData(raw2)).toThrow(/durationMinutes/);
  });

  it('keeps seed-data.schema.json valid JSON', () => {
    const schemaPath = new URL('./seed-data.schema.json', import.meta.url);
    const schema = JSON.parse(readFileSync(schemaPath, 'utf8'));
    expect(schema.required).toEqual([
      'users',
      'categories',
      'products',
      'auctions',
    ]);
  });
});

describe('buildAuctionSchedule', () => {
  it('computes exact UTC startTime and endTime offsets from baseUtcDate', () => {
    const parsed = parseAndValidateSeedData(makeBaseRaw());
    const base = new Date('2026-12-27T10:00:00.000Z');
    const [scheduled] = buildAuctionSchedule(parsed.auctions, base);

    expect(scheduled.startTime.toISOString()).toBe('2026-12-27T10:05:00.000Z');
    expect(scheduled.endTime.toISOString()).toBe('2026-12-27T11:05:00.000Z');
  });

  it('rejects an invalid baseUtcDate', () => {
    const parsed = parseAndValidateSeedData(makeBaseRaw());
    expect(() =>
      buildAuctionSchedule(parsed.auctions, new Date('invalid')),
    ).toThrow(/valid Date/);
  });
});
