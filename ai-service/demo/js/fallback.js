import { ApiError, isUuid } from './api.js';

export const DEFAULT_AI_TIMEOUT_MS = 3000;
export const AUCTION_PAGE_SIZE = 100;
export const PENDING_WINDOW_MS = 24 * 60 * 60 * 1000;
export const BID_CHECK_CONCURRENCY = 8;

function normalizeUuid(value) {
  return isUuid(value) ? value.trim().toLowerCase() : null;
}

/**
 * Propagate client/auth/permission/not-found responses; fallback only on timeout,
 * network failures, or 5xx upstream errors.
 * @param {unknown} error
 * @returns {boolean}
 */
export function shouldFallbackOnAiError(error) {
  if (!error || typeof error !== 'object') {
    return true;
  }
  const err = /** @type {{ status?: number; isTimeout?: boolean; isNetworkError?: boolean }} */ (
    error
  );
  if (err.isTimeout || err.isNetworkError || err.status === 0) {
    return true;
  }
  if (
    err.status === 400 ||
    err.status === 401 ||
    err.status === 403 ||
    err.status === 404
  ) {
    return false;
  }
  if (typeof err.status === 'number') {
    return err.status >= 500;
  }
  return true;
}

/**
 * Determine whether an auction satisfies D01 eligibility criteria.
 * @param {Record<string, any>} auction
 * @param {{ currentUserId: string; nowMs: number; sourceAuctionId?: string | null }} options
 * @returns {boolean}
 */
export function isCandidateEligible(
  auction,
  { currentUserId, nowMs, sourceAuctionId = null },
) {
  if (!auction || typeof auction !== 'object') {
    return false;
  }
  if (
    !isUuid(auction.id) ||
    !isUuid(auction.productId) ||
    !isUuid(auction.sellerId)
  ) {
    return false;
  }
  if (!isUuid(currentUserId) || normalizeUuid(auction.sellerId) === normalizeUuid(currentUserId)) {
    return false;
  }
  if (sourceAuctionId && normalizeUuid(auction.id) === normalizeUuid(sourceAuctionId)) {
    return false;
  }

  const startMs = Date.parse(auction.startTime);
  const endMs = Date.parse(auction.endTime);
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) {
    return false;
  }

  if (auction.status === 'ACTIVE') {
    return endMs > nowMs;
  }
  if (auction.status === 'PENDING') {
    return startMs > nowMs && startMs <= nowMs + PENDING_WINDOW_MS;
  }
  return false;
}

/**
 * Traverse all pages of GET /api/auctions for a given status & sort.
 * @param {ReturnType<import('./api.js').createGatewayClient>} client
 * @param {{ status: 'ACTIVE' | 'PENDING'; sort: 'ending_soon' | 'starting_soon'; categoryId?: string | null }} params
 */
export async function fetchAllAuctionPages(
  client,
  { status, sort, categoryId = null },
) {
  let page = 1;
  let expectedTotal = null;
  const seen = new Set();
  const items = [];

  while (true) {
    const res = await client.listAuctions({
      status,
      sort,
      page,
      pageSize: AUCTION_PAGE_SIZE,
      ...(categoryId ? { categoryId } : {}),
    });
    const body = res?.data;
    const rows = body?.items;
    const total = body?.total;
    if (
      !body ||
      !Array.isArray(rows) ||
      !Number.isSafeInteger(total) ||
      total < 0 ||
      body.page !== page ||
      body.pageSize !== AUCTION_PAGE_SIZE ||
      rows.length !== Math.min(AUCTION_PAGE_SIZE, total - (page - 1) * AUCTION_PAGE_SIZE) ||
      (expectedTotal !== null && total !== expectedTotal)
    ) {
      throw new Error(`Invalid auction listing page (${status}, page ${page})`);
    }
    expectedTotal = total;

    for (const row of rows) {
      if (!row || typeof row !== 'object' || !isUuid(row.id) || row.status !== status) {
        throw new Error(`Invalid auction row in ${status} listing`);
      }
      const id = normalizeUuid(row.id);
      if (seen.has(id)) {
        throw new Error(`Duplicate auction row in ${status} listing`);
      }
      seen.add(id);
      items.push(row);
    }

    if (seen.size === total) {
      return items;
    }
    page += 1;
  }
}

/**
 * Verify across all pages of GET /api/auctions/{id}/bids that currentUserId has NOT bid.
 * Fail-closed: returns false if any page fails to load or has malformed data.
 * @param {ReturnType<import('./api.js').createGatewayClient>} client
 * @param {string} auctionId
 * @param {string} currentUserId
 * @returns {Promise<boolean>}
 */
export async function confirmUserHasNotBid(client, auctionId, currentUserId) {
  if (!isUuid(auctionId) || !isUuid(currentUserId)) {
    return false;
  }
  let page = 1;
  let expectedTotal = null;
  const seenBids = new Set();

  try {
    while (true) {
      const res = await client.listAuctionBids(auctionId, {
        page,
        pageSize: AUCTION_PAGE_SIZE,
      });
      const body = res?.data;
      const rows = body?.items;
      const total = body?.total;

      if (
        !body ||
        !Array.isArray(rows) ||
        !Number.isSafeInteger(total) ||
        total < 0 ||
        body.page !== page ||
        body.pageSize !== AUCTION_PAGE_SIZE ||
        rows.length !== Math.min(AUCTION_PAGE_SIZE, total - (page - 1) * AUCTION_PAGE_SIZE) ||
        (expectedTotal !== null && total !== expectedTotal)
      ) {
        return false;
      }
      expectedTotal = total;

      for (const bid of rows) {
        if (
          !bid || typeof bid !== 'object' ||
          !isUuid(bid.id) || !isUuid(bid.bidderId) || !isUuid(bid.auctionId) ||
          normalizeUuid(bid.auctionId) !== normalizeUuid(auctionId) ||
          normalizeUuid(bid.bidderId) === normalizeUuid(currentUserId)
        ) {
          return false;
        }
        const bidId = normalizeUuid(bid.id);
        if (seenBids.has(bidId)) {
          return false;
        }
        seenBids.add(bidId);
      }

      if (seenBids.size === total) {
        return true;
      }
      page += 1;
    }
  } catch {
    return false;
  }
}

/**
 * Resolve product categoryId from GET /api/products/{id} with a per-run cache.
 * @param {ReturnType<import('./api.js').createGatewayClient>} client
 * @param {string} productId
 * @param {Map<string, string | null>} categoryCache
 * @returns {Promise<string | null>}
 */
export async function resolveProductCategoryId(client, productId, categoryCache) {
  if (!isUuid(productId)) {
    return null;
  }
  productId = normalizeUuid(productId);
  if (categoryCache.has(productId)) {
    return categoryCache.get(productId) ?? null;
  }
  try {
    const res = await client.getProduct(productId);
    const product = res?.data;
    const rawCategoryId =
      product && typeof product === 'object'
        ? product.categoryId ?? product.category?.id ?? null
        : null;
    const categoryId = normalizeUuid(rawCategoryId);
    categoryCache.set(productId, categoryId);
    return categoryId;
  } catch {
    categoryCache.set(productId, null);
    return null;
  }
}

async function mapWithConcurrency(items, concurrency, worker) {
  const results = new Array(items.length);
  for (let start = 0; start < items.length; start += concurrency) {
    const slice = items.slice(start, start + concurrency);
    const batch = await Promise.all(
      slice.map((item, offset) => worker(item, start + offset)),
    );
    for (let offset = 0; offset < batch.length; offset += 1) {
      results[start + offset] = batch[offset];
    }
  }
  return results;
}

/**
 * Deduplicate and sort candidates by:
 * 1. Matching categoryId (if targetCategoryId is known)
 * 2. Earliest endTime ascending
 * 3. UUID ascending
 * @param {Array<Record<string, any>>} candidates
 * @param {string | null} targetCategoryId
 * @param {number} limit
 */
export function rankFallbackCandidates(candidates, targetCategoryId, limit) {
  const unique = new Map();
  for (const item of candidates) {
    if (item && isUuid(item.id) && !unique.has(normalizeUuid(item.id))) {
      unique.set(normalizeUuid(item.id), item);
    }
  }
  const ordered = Array.from(unique.values()).sort((a, b) => {
    const aMatch = Boolean(targetCategoryId && normalizeUuid(a.categoryId) === normalizeUuid(targetCategoryId));
    const bMatch = Boolean(targetCategoryId && normalizeUuid(b.categoryId) === normalizeUuid(targetCategoryId));
    if (aMatch !== bMatch) {
      return aMatch ? -1 : 1;
    }
    const aEnd = Date.parse(a.endTime);
    const bEnd = Date.parse(b.endTime);
    if (aEnd !== bEnd) {
      return aEnd - bEnd;
    }
    return normalizeUuid(a.id).localeCompare(normalizeUuid(b.id));
  });

  const sliced = ordered.slice(0, Math.max(0, limit));
  const total = ordered.length;
  return sliced.map((auction, index) => ({
    auctionId: auction.id,
    score: total > 0 ? Number((1 - index / total).toFixed(6)) : 0,
    auction,
  }));
}

/**
 * Execute client-side Auction/Product REST fallback per D01 & R16 P08 guide.
 * @param {ReturnType<import('./api.js').createGatewayClient>} client
 * @param {{
 *   currentUserId: string;
 *   limit?: number;
 *   targetCategoryId?: string | null;
 *   sourceAuctionId?: string | null;
 *   now?: () => number;
 *   categoryCache?: Map<string, string | null>;
 * }} options
 */
export async function runRestFallback(
  client,
  {
    currentUserId,
    limit = 10,
    targetCategoryId = null,
    sourceAuctionId = null,
    now = () => Date.now(),
    categoryCache = new Map(),
  },
) {
  if (!isUuid(currentUserId)) {
    return {
      items: [],
      source: 'fallback',
      fallbackUsed: true,
      fallbackReason: 'missing_user_id',
    };
  }

  const jobs = [];
  if (targetCategoryId) {
    jobs.push(
      { status: 'ACTIVE', sort: 'ending_soon', categoryId: targetCategoryId },
      { status: 'PENDING', sort: 'starting_soon', categoryId: targetCategoryId },
    );
  }
  // Always supplement with unfiltered pages so legacy auctions with categoryId=null are included.
  jobs.push(
    { status: 'ACTIVE', sort: 'ending_soon', categoryId: null },
    { status: 'PENDING', sort: 'starting_soon', categoryId: null },
  );

  const settled = await Promise.allSettled(
    jobs.map((job) => fetchAllAuctionPages(client, job)),
  );

  const merged = new Map();
  let successfulListings = 0;
  for (const result of settled) {
    if (result.status === 'fulfilled') {
      successfulListings += 1;
      for (const auction of result.value) {
        if (!merged.has(normalizeUuid(auction.id))) {
          merged.set(normalizeUuid(auction.id), auction);
        }
      }
    }
  }

  if (successfulListings === 0) {
    return {
      items: [],
      source: 'fallback',
      fallbackUsed: true,
      fallbackReason: 'upstream_unavailable',
    };
  }

  const initialNow = now();
  const initialEligible = Array.from(merged.values()).filter((auction) =>
    isCandidateEligible(auction, {
      currentUserId,
      nowMs: initialNow,
      sourceAuctionId,
    }),
  );

  const enriched = targetCategoryId
    ? await mapWithConcurrency(
        initialEligible,
        BID_CHECK_CONCURRENCY,
        async (auction) => {
          if (isUuid(auction.categoryId)) {
            return auction;
          }
          const resolvedCategory = await resolveProductCategoryId(
            client,
            auction.productId,
            categoryCache,
          );
          return resolvedCategory
            ? { ...auction, categoryId: resolvedCategory }
            : auction;
        },
      )
    : initialEligible;

  const bidChecks = await mapWithConcurrency(
    enriched,
    BID_CHECK_CONCURRENCY,
    async (auction) => confirmUserHasNotBid(client, auction.id, currentUserId),
  );

  const postBidNow = now();
  const verified = enriched.filter(
    (auction, index) =>
      bidChecks[index] === true &&
      isCandidateEligible(auction, {
        currentUserId,
        nowMs: postBidNow,
        sourceAuctionId,
      }),
  );

  const ranked = rankFallbackCandidates(verified, targetCategoryId, limit);
  return {
    items: ranked,
    source: 'fallback',
    fallbackUsed: true,
  };
}

function describeFallbackReason(error) {
  if (!error || typeof error !== 'object') {
    return 'ai_error';
  }
  const err = /** @type {{ isTimeout?: boolean; isNetworkError?: boolean; status?: number; code?: string }} */ (
    error
  );
  if (err.isTimeout) return 'ai_timeout_800ms';
  if (err.isNetworkError || err.status === 0) return 'ai_network_error';
  return `ai_http_${err.status || err.code || 'error'}`;
}

/**
 * Load "Dành cho bạn" recommendations with 800ms AI budget and REST fallback.
 */
export async function loadForMeRecommendations(
  client,
  {
    token,
    currentUserId,
    limit = 10,
    preferredCategoryId = null,
    timeoutMs = DEFAULT_AI_TIMEOUT_MS,
    simulateAiFailure = false,
    now = () => Date.now(),
    categoryCache = new Map(),
  },
) {
  const startedAt = Date.now();
  try {
    if (simulateAiFailure) {
      throw new ApiError({
        status: 503,
        code: 'SIMULATED_AI_OUTAGE',
        message: 'Simulated AI outage for fallback testing',
      });
    }
    const res = await client.getForMeFromAi(token, { limit, timeoutMs });
    return {
      items: Array.isArray(res.data?.items) ? res.data.items : [],
      source: res.data?.source || 'hybrid',
      fallbackUsed: false,
      fallbackReason: null,
      durationMs: res.durationMs,
      requestId: res.requestId,
    };
  } catch (error) {
    if (!shouldFallbackOnAiError(error)) {
      throw error;
    }
    const fallback = await runRestFallback(client, {
      currentUserId,
      limit,
      targetCategoryId: preferredCategoryId,
      sourceAuctionId: null,
      now,
      categoryCache,
    });
    return {
      ...fallback,
      fallbackReason: fallback.fallbackReason || describeFallbackReason(error),
      durationMs: Date.now() - startedAt,
      requestId: error instanceof ApiError ? error.requestId : null,
    };
  }
}

/**
 * Load "Phiên tương tự" recommendations with 800ms AI budget, confirmed 404 propagation,
 * and Auction/Product REST fallback.
 */
export async function loadSimilarRecommendations(
  client,
  {
    token,
    currentUserId,
    sourceAuctionId,
    limit = 10,
    timeoutMs = DEFAULT_AI_TIMEOUT_MS,
    simulateAiFailure = false,
    now = () => Date.now(),
    categoryCache = new Map(),
  },
) {
  const startedAt = Date.now();
  try {
    if (simulateAiFailure) {
      throw new ApiError({
        status: 503,
        code: 'SIMULATED_AI_OUTAGE',
        message: 'Simulated AI outage for fallback testing',
      });
    }
    const res = await client.getSimilarFromAi(token, sourceAuctionId, {
      limit,
      timeoutMs,
    });
    return {
      items: Array.isArray(res.data?.items) ? res.data.items : [],
      source: res.data?.source || 'content',
      fallbackUsed: false,
      fallbackReason: null,
      durationMs: res.durationMs,
      requestId: res.requestId,
    };
  } catch (error) {
    if (!shouldFallbackOnAiError(error)) {
      throw error;
    }

    let sourceAuction = null;
    try {
      const sourceRes = await client.getAuction(sourceAuctionId);
      sourceAuction = sourceRes.data;
    } catch (sourceError) {
      if (sourceError instanceof ApiError && sourceError.status === 404) {
        throw sourceError;
      }
      return {
        items: [],
        source: 'fallback',
        fallbackUsed: true,
        fallbackReason: 'source_lookup_unavailable',
        durationMs: Date.now() - startedAt,
        requestId: error instanceof ApiError ? error.requestId : null,
      };
    }

    const targetCategoryId = isUuid(sourceAuction?.categoryId)
      ? sourceAuction.categoryId
      : await resolveProductCategoryId(
          client,
          sourceAuction?.productId,
          categoryCache,
        );

    const fallback = await runRestFallback(client, {
      currentUserId,
      limit,
      targetCategoryId,
      sourceAuctionId,
      now,
      categoryCache,
    });
    return {
      ...fallback,
      sourceAuction,
      fallbackReason: fallback.fallbackReason || describeFallbackReason(error),
      durationMs: Date.now() - startedAt,
      requestId: error instanceof ApiError ? error.requestId : null,
    };
  }
}
