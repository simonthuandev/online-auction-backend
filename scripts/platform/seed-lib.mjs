import { createHash } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export const DEFAULT_SEED_DATA_PATH = fileURLToPath(
  new URL('./seed-data.json', import.meta.url),
);

const SLUG_REGEX = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const INTEGER_VND_REGEX = /^(0|[1-9][0-9]{0,15})$/;
const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const USER_ROLES = new Set(['ADMIN', 'SELLER', 'USER']);
const PRODUCT_CONDITIONS = new Set(['NEW', 'LIKE_NEW', 'USED']);
const STANDALONE_PRODUCT_STATUSES = new Set(['DRAFT', 'READY']);

export const DEFAULT_USERS = [
  {
    key: 'admin',
    id: '10000000-0000-4000-8000-000000000001',
    email: 'admin@auction.test',
    name: 'Admin Hệ thống',
    role: 'ADMIN',
    avatarUrl: null,
  },
  {
    key: 'seller',
    id: '10000000-0000-4000-8000-000000000002',
    email: 'seller@auction.test',
    name: 'Minh Khoa Vintage',
    role: 'SELLER',
    avatarUrl: null,
  },
  {
    key: 'bidder',
    id: '10000000-0000-4000-8000-000000000003',
    email: 'bidder@auction.test',
    name: 'Nguyễn Hoàng Nam',
    role: 'USER',
    avatarUrl: null,
  },
  {
    key: 'bidder2',
    id: '10000000-0000-4000-8000-000000000004',
    email: 'bidder2@auction.test',
    name: 'Trần Thảo Vy',
    role: 'USER',
    avatarUrl: null,
  },
  {
    key: 'seller2',
    id: '10000000-0000-4000-8000-000000000005',
    email: 'seller2@auction.test',
    name: 'Lan Anh Luxury',
    role: 'SELLER',
    avatarUrl: null,
  },
  {
    key: 'seller3',
    id: '10000000-0000-4000-8000-000000000006',
    email: 'seller3@auction.test',
    name: 'Tuấn Hải Tech',
    role: 'SELLER',
    avatarUrl: null,
  },
];

/**
 * Generates a deterministic RFC 4122 UUIDv5-formatted identifier from namespace + key.
 * Allows editing seed-data.json with human-readable keys while keeping upserts idempotent.
 */
export function deterministicUuid(namespace, key) {
  if (typeof namespace !== 'string' || !namespace.trim()) {
    throw new Error('deterministicUuid requires a non-empty namespace');
  }
  if (typeof key !== 'string' || !key.trim()) {
    throw new Error('deterministicUuid requires a non-empty key');
  }
  const digest = createHash('sha256')
    .update(`auctionhub-seed:v1:${namespace}:${key}`)
    .digest();
  const bytes = Buffer.from(digest.subarray(0, 16));
  bytes[6] = (bytes[6] & 0x0f) | 0x50; // version 5
  bytes[8] = (bytes[8] & 0x3f) | 0x80; // RFC 4122 variant
  const hex = bytes.toString('hex');
  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20, 32),
  ].join('-');
}

function assertSlug(value, label) {
  if (typeof value !== 'string' || !SLUG_REGEX.test(value)) {
    throw new Error(
      `${label} must match ${SLUG_REGEX} (received: ${JSON.stringify(value)})`,
    );
  }
  return value;
}

function assertHttpUrl(value, label) {
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error(`${label} must be a valid URL (received: ${value})`);
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error(`${label} must use http:// or https:// (received: ${value})`);
  }
  return value;
}

function assertPositiveVnd(value, label) {
  if (typeof value !== 'string' || !INTEGER_VND_REGEX.test(value)) {
    throw new Error(
      `${label} must be a BigInt-safe VND integer string matching ${INTEGER_VND_REGEX} (received: ${JSON.stringify(value)})`,
    );
  }
  if (BigInt(value) <= 0n) {
    throw new Error(`${label} must be greater than 0 (received: ${value})`);
  }
  return value;
}

function assertOptionalIntRange(value, min, max, defaultValue, label) {
  if (value === undefined || value === null) return defaultValue;
  if (typeof value !== 'number' || !Number.isInteger(value) || value < min || value > max) {
    throw new Error(`${label} must be an integer between ${min} and ${max}`);
  }
  return value;
}

export function computeTieredDeposit(startingPriceStr, requireDeposit = false) {
  if (!requireDeposit) {
    return { depositRateBps: 0, depositAmount: '0' };
  }
  const price = BigInt(startingPriceStr);
  let rateBps;
  if (price < 10_000_000n) {
    rateBps = 500;
  } else if (price < 50_000_000n) {
    rateBps = 1000;
  } else if (price < 150_000_000n) {
    rateBps = 1500;
  } else {
    rateBps = 2000;
  }
  const amount = (price * BigInt(rateBps) + 9999n) / 10000n;
  return {
    depositRateBps: rateBps,
    depositAmount: amount.toString(),
  };
}

export function normalizeImages(rawImages, contextLabel) {
  if (rawImages === undefined || rawImages === null) return [];
  if (!Array.isArray(rawImages)) {
    throw new Error(`${contextLabel}.images must be an array`);
  }

  const normalized = [];
  for (let i = 0; i < rawImages.length; i += 1) {
    const entry = rawImages[i];
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
      throw new Error(`${contextLabel}.images[${i}] must be an object`);
    }
    if (typeof entry.url !== 'string') {
      throw new Error(`${contextLabel}.images[${i}].url must be a string`);
    }
    const url = entry.url.trim();
    if (!url) continue; // Placeholder slot left blank intentionally
    assertHttpUrl(url, `${contextLabel}.images[${i}].url`);
    normalized.push({
      url,
      isPrimary: Boolean(entry.isPrimary),
    });
  }

  const primaryCount = normalized.filter((img) => img.isPrimary).length;
  if (primaryCount > 1) {
    throw new Error(
      `${contextLabel}.images has ${primaryCount} primary images; at most 1 is allowed`,
    );
  }
  if (normalized.length > 0 && primaryCount === 0) {
    normalized[0].isPrimary = true;
  }

  return normalized;
}

export function normalizeSpecifications(rawSpecs, contextLabel) {
  if (rawSpecs === undefined || rawSpecs === null) return [];
  if (!Array.isArray(rawSpecs)) {
    throw new Error(`${contextLabel}.specifications must be an array`);
  }
  if (rawSpecs.length > 30) {
    throw new Error(`${contextLabel}.specifications allows at most 30 items`);
  }
  return rawSpecs.map((item, idx) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) {
      throw new Error(`${contextLabel}.specifications[${idx}] must be an object`);
    }
    const label = typeof item.label === 'string' ? item.label.trim() : '';
    const value = typeof item.value === 'string' ? item.value.trim() : '';
    if (!label || label.length > 100) {
      throw new Error(
        `${contextLabel}.specifications[${idx}].label must be 1..100 characters`,
      );
    }
    if (!value || value.length > 300) {
      throw new Error(
        `${contextLabel}.specifications[${idx}].value must be 1..300 characters`,
      );
    }
    return { label, value };
  });
}

export function normalizeAppraisal(rawAppraisal, contextLabel) {
  if (rawAppraisal === undefined || rawAppraisal === null) return null;
  if (typeof rawAppraisal !== 'object' || Array.isArray(rawAppraisal)) {
    throw new Error(`${contextLabel}.appraisal must be an object or null`);
  }
  const documentUrl =
    typeof rawAppraisal.documentUrl === 'string'
      ? rawAppraisal.documentUrl.trim()
      : '';
  if (!documentUrl || documentUrl.length > 2048) {
    throw new Error(
      `${contextLabel}.appraisal.documentUrl must be a non-empty URL (<= 2048 chars)`,
    );
  }
  assertHttpUrl(documentUrl, `${contextLabel}.appraisal.documentUrl`);

  const normalizeOpt = (val, field, maxLen) => {
    if (val === undefined || val === null) return null;
    if (typeof val !== 'string') {
      throw new Error(`${contextLabel}.appraisal.${field} must be a string`);
    }
    const trimmed = val.trim();
    if (!trimmed) return null;
    if (trimmed.length > maxLen) {
      throw new Error(
        `${contextLabel}.appraisal.${field} must be <= ${maxLen} characters`,
      );
    }
    return trimmed;
  };

  return {
    documentUrl,
    title: normalizeOpt(rawAppraisal.title, 'title', 150),
    issuer: normalizeOpt(rawAppraisal.issuer, 'issuer', 150),
    issuedAt: normalizeOpt(rawAppraisal.issuedAt, 'issuedAt', 50),
  };
}

export function validateUsers(rawUsers) {
  if (!Array.isArray(rawUsers) || rawUsers.length === 0) {
    throw new Error('users must be a non-empty array');
  }

  const seenKeys = new Set();
  const seenEmails = new Set();
  const seenIds = new Set();

  return rawUsers.map((raw, idx) => {
    const label = `users[${idx}]`;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new Error(`${label} must be an object`);
    }
    const key = assertSlug(raw.key, `${label}.key`);
    if (seenKeys.has(key)) throw new Error(`Duplicate user key: ${key}`);
    seenKeys.add(key);

    const email = typeof raw.email === 'string' ? raw.email.trim().toLowerCase() : '';
    if (!EMAIL_REGEX.test(email)) {
      throw new Error(`${label}.email is invalid: ${JSON.stringify(raw.email)}`);
    }
    if (seenEmails.has(email)) throw new Error(`Duplicate user email: ${email}`);
    seenEmails.add(email);

    const name = typeof raw.name === 'string' ? raw.name.trim() : '';
    if (!name || name.length > 120) {
      throw new Error(`${label}.name must be 1..120 characters`);
    }

    if (!USER_ROLES.has(raw.role)) {
      throw new Error(`${label}.role must be ADMIN, SELLER, or USER`);
    }

    let id;
    if (raw.id !== undefined && raw.id !== null) {
      if (typeof raw.id !== 'string' || !UUID_REGEX.test(raw.id)) {
        throw new Error(`${label}.id must be a valid UUID`);
      }
      id = raw.id.toLowerCase();
    } else {
      id = deterministicUuid('user', key);
    }
    if (seenIds.has(id)) throw new Error(`Duplicate user id: ${id}`);
    seenIds.add(id);

    let avatarUrl = null;
    if (typeof raw.avatarUrl === 'string' && raw.avatarUrl.trim()) {
      avatarUrl = assertHttpUrl(raw.avatarUrl.trim(), `${label}.avatarUrl`);
    }

    return { key, id, email, name, role: raw.role, avatarUrl };
  });
}

export function parseAndValidateSeedData(rawJson) {
  if (!rawJson || typeof rawJson !== 'object' || Array.isArray(rawJson)) {
    throw new Error('Seed JSON root must be an object');
  }

  const users = validateUsers(rawJson.users);
  const userByKey = new Map(users.map((u) => [u.key, u]));

  if (!Array.isArray(rawJson.categories)) {
    throw new Error('categories must be an array');
  }
  const seenCatKeys = new Set();
  const seenCatNames = new Set();
  const categories = rawJson.categories.map((raw, idx) => {
    const label = `categories[${idx}]`;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new Error(`${label} must be an object`);
    }
    const key = assertSlug(raw.key, `${label}.key`);
    if (seenCatKeys.has(key)) throw new Error(`Duplicate category key: ${key}`);
    seenCatKeys.add(key);

    const name = typeof raw.name === 'string' ? raw.name.trim() : '';
    if (!name || name.length > 120) {
      throw new Error(`${label}.name must be 1..120 characters`);
    }
    const lowerName = name.toLowerCase();
    if (seenCatNames.has(lowerName)) {
      throw new Error(`Duplicate category name: ${name}`);
    }
    seenCatNames.add(lowerName);

    const description =
      typeof raw.description === 'string' && raw.description.trim()
        ? raw.description.trim()
        : null;

    return {
      key,
      id: deterministicUuid('category', key),
      name,
      description,
    };
  });
  const categoryByKey = new Map(categories.map((c) => [c.key, c]));

  if (!Array.isArray(rawJson.products)) {
    throw new Error('products must be an array');
  }
  const seenProdKeys = new Set();
  const products = rawJson.products.map((raw, idx) => {
    const label = `products[${idx}]`;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new Error(`${label} must be an object`);
    }
    const key = assertSlug(raw.key, `${label}.key`);
    if (seenProdKeys.has(key)) throw new Error(`Duplicate product key: ${key}`);
    seenProdKeys.add(key);

    const sellerKey = assertSlug(raw.sellerKey, `${label}.sellerKey`);
    const seller = userByKey.get(sellerKey);
    if (!seller) {
      throw new Error(`${label}.sellerKey references unknown user: ${sellerKey}`);
    }
    if (seller.role !== 'SELLER') {
      throw new Error(
        `${label}.sellerKey (${sellerKey}) must have role SELLER (got ${seller.role})`,
      );
    }

    const categoryKey = assertSlug(raw.categoryKey, `${label}.categoryKey`);
    const category = categoryByKey.get(categoryKey);
    if (!category) {
      throw new Error(
        `${label}.categoryKey references unknown category: ${categoryKey}`,
      );
    }

    const title = typeof raw.title === 'string' ? raw.title.trim() : '';
    if (!title || title.length > 200) {
      throw new Error(`${label}.title must be 1..200 characters`);
    }
    const description =
      typeof raw.description === 'string' ? raw.description.trim() : '';
    if (!description) {
      throw new Error(`${label}.description must not be empty`);
    }

    const condition = raw.condition ?? 'NEW';
    if (!PRODUCT_CONDITIONS.has(condition)) {
      throw new Error(`${label}.condition must be NEW, LIKE_NEW, or USED`);
    }

    const configuredStatus = raw.status ?? 'READY';
    if (!STANDALONE_PRODUCT_STATUSES.has(configuredStatus)) {
      throw new Error(`${label}.status must be DRAFT or READY`);
    }

    const images = normalizeImages(raw.images, label);
    const specifications = normalizeSpecifications(raw.specifications, label);
    const appraisal = normalizeAppraisal(raw.appraisal, label);
    const primaryImageUrl = images.find((img) => img.isPrimary)?.url ?? null;

    return {
      key,
      id: deterministicUuid('product', key),
      sellerKey,
      sellerId: seller.id,
      categoryKey,
      categoryId: category.id,
      title,
      description,
      condition,
      configuredStatus,
      effectiveStatus: configuredStatus,
      images,
      primaryImageUrl,
      specifications,
      appraisal,
      auctionId: null,
    };
  });
  const productByKey = new Map(products.map((p) => [p.key, p]));

  if (!Array.isArray(rawJson.auctions)) {
    throw new Error('auctions must be an array');
  }
  const seenAuctionKeys = new Set();
  const seenAuctionProductKeys = new Set();
  const auctions = rawJson.auctions.map((raw, idx) => {
    const label = `auctions[${idx}]`;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
      throw new Error(`${label} must be an object`);
    }
    const productKey = assertSlug(raw.productKey, `${label}.productKey`);
    if (seenAuctionProductKeys.has(productKey)) {
      throw new Error(`Duplicate auction for productKey: ${productKey}`);
    }
    seenAuctionProductKeys.add(productKey);

    const product = productByKey.get(productKey);
    if (!product) {
      throw new Error(
        `${label}.productKey references unknown product: ${productKey}`,
      );
    }

    const key = assertSlug(raw.key ?? `auction-${productKey}`, `${label}.key`);
    if (seenAuctionKeys.has(key)) throw new Error(`Duplicate auction key: ${key}`);
    seenAuctionKeys.add(key);

    const startingPrice = assertPositiveVnd(
      raw.startingPrice,
      `${label}.startingPrice`,
    );
    const bidIncrement = assertPositiveVnd(
      raw.bidIncrement,
      `${label}.bidIncrement`,
    );

    if (
      typeof raw.startOffsetMinutes !== 'number' ||
      !Number.isFinite(raw.startOffsetMinutes) ||
      raw.startOffsetMinutes <= 0
    ) {
      throw new Error(`${label}.startOffsetMinutes must be a positive number`);
    }
    if (
      typeof raw.durationMinutes !== 'number' ||
      !Number.isFinite(raw.durationMinutes) ||
      raw.durationMinutes <= 0
    ) {
      throw new Error(`${label}.durationMinutes must be a positive number`);
    }

    if (raw.requireDeposit !== undefined && typeof raw.requireDeposit !== 'boolean') {
      throw new Error(`${label}.requireDeposit must be a boolean`);
    }
    const requireDeposit = raw.requireDeposit === true;
    const { depositRateBps, depositAmount } = computeTieredDeposit(
      startingPrice,
      requireDeposit,
    );

    const softCloseWindowSeconds = assertOptionalIntRange(
      raw.softCloseWindowSeconds,
      0,
      600,
      0,
      `${label}.softCloseWindowSeconds`,
    );
    const softCloseExtendSeconds = assertOptionalIntRange(
      raw.softCloseExtendSeconds,
      0,
      600,
      softCloseWindowSeconds > 0 ? softCloseWindowSeconds : 0,
      `${label}.softCloseExtendSeconds`,
    );
    const maxExtensions = assertOptionalIntRange(
      raw.maxExtensions,
      0,
      50,
      10,
      `${label}.maxExtensions`,
    );

    const id = deterministicUuid('auction', key);
    product.effectiveStatus = 'RESERVED';
    product.auctionId = id;

    return {
      key,
      id,
      productKey,
      productId: product.id,
      sellerKey: product.sellerKey,
      sellerId: product.sellerId,
      categoryKey: product.categoryKey,
      categoryId: product.categoryId,
      productTitle: product.title,
      productThumbnail: product.primaryImageUrl,
      startingPrice,
      bidIncrement,
      requireDeposit,
      depositRateBps,
      depositAmount,
      softCloseWindowSeconds,
      softCloseExtendSeconds,
      maxExtensions,
      startOffsetMinutes: raw.startOffsetMinutes,
      durationMinutes: raw.durationMinutes,
    };
  });

  const roleCounts = { ADMIN: 0, SELLER: 0, USER: 0 };
  for (const u of users) roleCounts[u.role] += 1;

  const productStatusCounts = { RESERVED: 0, READY: 0, DRAFT: 0 };
  let productsWithImages = 0;
  for (const p of products) {
    productStatusCounts[p.effectiveStatus] += 1;
    if (p.images.length > 0) productsWithImages += 1;
  }

  const auctionOffsetCounts = {};
  for (const a of auctions) {
    const bucket = `+${a.startOffsetMinutes}m`;
    auctionOffsetCounts[bucket] = (auctionOffsetCounts[bucket] || 0) + 1;
  }

  return {
    users,
    categories,
    products,
    auctions,
    summary: {
      userCount: users.length,
      roleCounts,
      categoryCount: categories.length,
      productCount: products.length,
      productStatusCounts,
      productsWithImages,
      productsWithoutImages: products.length - productsWithImages,
      auctionCount: auctions.length,
      auctionOffsetCounts,
    },
  };
}

export function buildAuctionSchedule(auctions, baseUtcDate) {
  const baseMs = baseUtcDate.getTime();
  if (!Number.isFinite(baseMs)) {
    throw new Error('baseUtcDate must be a valid Date');
  }
  return auctions.map((auction) => {
    const startTime = new Date(
      baseMs + Math.round(auction.startOffsetMinutes * 60_000),
    );
    const endTime = new Date(
      startTime.getTime() + Math.round(auction.durationMinutes * 60_000),
    );
    return {
      ...auction,
      startTime,
      endTime,
    };
  });
}

export function readSeedJsonFile(filePath = DEFAULT_SEED_DATA_PATH) {
  if (!existsSync(filePath)) {
    throw new Error(`Seed data file not found: ${filePath}`);
  }
  const text = readFileSync(filePath, 'utf8');
  return JSON.parse(text);
}

export function loadSeedUsers(filePath = DEFAULT_SEED_DATA_PATH) {
  if (!existsSync(filePath)) {
    return validateUsers(DEFAULT_USERS);
  }
  const raw = readSeedJsonFile(filePath);
  return validateUsers(raw.users);
}
