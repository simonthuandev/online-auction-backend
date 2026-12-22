import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'node:http';

import { ApiError, createGatewayClient } from '../js/api.js';
import {
  AUCTION_PAGE_SIZE,
  confirmUserHasNotBid,
  isCandidateEligible,
  loadForMeRecommendations,
  loadSimilarRecommendations,
  rankFallbackCandidates,
  runRestFallback,
  shouldFallbackOnAiError,
} from '../js/fallback.js';

const USER_ID = '11111111-1111-4111-8111-111111111111';
const SELLER_A = '22222222-2222-4222-8222-222222222222';
const CAT_MATCH = '33333333-3333-4333-8333-333333333333';
const CAT_OTHER = '44444444-4444-4444-8444-444444444444';
const PROD_1 = '55555555-5555-4555-8555-555555555551';
const PROD_2 = '55555555-5555-4555-8555-555555555552';
const PROD_3 = '55555555-5555-4555-8555-555555555553';
const SOURCE_AUCTION = '66666666-6666-4666-8666-666666666660';
const AUCTION_ACTIVE_SAME = '66666666-6666-4666-8666-666666666661';
const AUCTION_PENDING_SOON = '66666666-6666-4666-8666-666666666662';
const AUCTION_LEGACY_NULL_CAT = '66666666-6666-4666-8666-666666666663';
const AUCTION_OWN_SELLER = '66666666-6666-4666-8666-666666666664';
const AUCTION_USER_BID = '66666666-6666-4666-8666-666666666665';
const AUCTION_PENDING_FAR = '66666666-6666-4666-8666-666666666666';
const AUCTION_EXPIRED = '66666666-6666-4666-8666-666666666667';
const AUCTION_BID_ERROR = '66666666-6666-4666-8666-666666666668';
const CASE_ID = '77777777-7777-4777-8777-777777777777';

const FIXED_NOW_MS = Date.parse('2026-04-01T12:00:00.000Z');
const FIXED_NOW = () => FIXED_NOW_MS;

function isoOffset(hoursOffset) {
  return new Date(FIXED_NOW_MS + hoursOffset * 3600 * 1000).toISOString();
}

function jsonResponse(status, body, headers = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json',
      ...headers,
    },
  });
}

function createMockFetch(routes) {
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    const parsed = new URL(String(url));
    const method = (init.method || 'GET').toUpperCase();
    calls.push({
      method,
      pathname: parsed.pathname,
      searchParams: parsed.searchParams,
      headers: init.headers || {},
      body: typeof init.body === 'string' ? JSON.parse(init.body) : null,
      signal: init.signal,
    });
    return routes(parsed, { method, init, calls });
  };
  return { fetchImpl, calls };
}

function makeAuction({
  id,
  productId = PROD_1,
  sellerId = SELLER_A,
  categoryId = CAT_MATCH,
  status = 'ACTIVE',
  startOffsetHours = -2,
  endOffsetHours = 4,
  title = 'Sample Auction',
}) {
  return {
    id,
    productId,
    sellerId,
    categoryId,
    status,
    startTime: isoOffset(startOffsetHours),
    endTime: isoOffset(endOffsetHours),
    startingPrice: 100000,
    currentPrice: 120000,
    minIncrement: 10000,
    productTitle: title,
  };
}

test('shouldFallbackOnAiError propagates 4xx and triggers on timeout/network/5xx', () => {
  assert.equal(shouldFallbackOnAiError({ isTimeout: true }), true);
  assert.equal(shouldFallbackOnAiError({ isNetworkError: true, status: 0 }), true);
  assert.equal(shouldFallbackOnAiError(new ApiError({ status: 503, code: 'UPSTREAM', message: 'down' })), true);
  assert.equal(shouldFallbackOnAiError(new ApiError({ status: 500, code: 'ERR', message: 'boom' })), true);

  assert.equal(shouldFallbackOnAiError(new ApiError({ status: 400, code: 'BAD', message: 'bad' })), false);
  assert.equal(shouldFallbackOnAiError(new ApiError({ status: 401, code: 'UNAUTH', message: 'auth' })), false);
  assert.equal(shouldFallbackOnAiError(new ApiError({ status: 403, code: 'FORBIDDEN', message: 'nope' })), false);
  assert.equal(shouldFallbackOnAiError(new ApiError({ status: 404, code: 'NOT_FOUND', message: 'missing' })), false);
});

test('loadForMeRecommendations accepts AI hybrid/cold_start and empty responses without fallback', async () => {
  const { fetchImpl, calls } = createMockFetch(async (url) => {
    if (url.pathname === '/api/recommendations/for-me') {
      return jsonResponse(
        200,
        {
          items: [],
          source: 'cold_start',
          fallbackUsed: false,
        },
        { 'X-Request-Id': 'req-ai-1' },
      );
    }
    throw new Error(`Unexpected request: ${url.pathname}`);
  });

  const client = createGatewayClient({ baseUrl: 'http://localhost:8080', fetchImpl });
  const result = await loadForMeRecommendations(client, {
    token: 'user-jwt',
    currentUserId: USER_ID,
    limit: 5,
  });

  assert.equal(result.fallbackUsed, false);
  assert.equal(result.source, 'cold_start');
  assert.deepEqual(result.items, []);
  assert.equal(result.requestId, 'req-ai-1');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].searchParams.get('limit'), '5');
});

test('loadForMeRecommendations propagates 401/400 without calling Auction REST fallback', async () => {
  const { fetchImpl, calls } = createMockFetch(async () =>
    jsonResponse(401, { code: 'UNAUTHORIZED', message: 'Token expired' }),
  );
  const client = createGatewayClient({ baseUrl: 'http://localhost:8080', fetchImpl });

  await assert.rejects(
    () =>
      loadForMeRecommendations(client, {
        token: 'bad-jwt',
        currentUserId: USER_ID,
      }),
    (err) => err instanceof ApiError && err.status === 401 && err.code === 'UNAUTHORIZED',
  );
  assert.equal(calls.length, 1);
});

test('loadForMeRecommendations triggers REST fallback on 800ms AbortController timeout', async () => {
  const { fetchImpl, calls } = createMockFetch(async (url, { init }) => {
    if (url.pathname === '/api/recommendations/for-me') {
      return new Promise((_, reject) => {
        init.signal.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted', 'AbortError'));
        });
      });
    }
    if (url.pathname === '/api/auctions') {
      const status = url.searchParams.get('status');
      const items =
        status === 'ACTIVE'
          ? [
              makeAuction({
                id: AUCTION_ACTIVE_SAME,
                endOffsetHours: 3,
              }),
            ]
          : [];
      return jsonResponse(200, {
        items,
        total: items.length,
        page: Number(url.searchParams.get('page') || 1),
        pageSize: AUCTION_PAGE_SIZE,
      });
    }
    if (url.pathname === `/api/auctions/${AUCTION_ACTIVE_SAME}/bids`) {
      return jsonResponse(200, {
        items: [],
        total: 0,
        page: 1,
        pageSize: AUCTION_PAGE_SIZE,
      });
    }
    throw new Error(`Unexpected path ${url.pathname}`);
  });

  const client = createGatewayClient({
    baseUrl: 'http://localhost:8080',
    fetchImpl,
    aiTimeoutMs: 40,
  });

  const result = await loadForMeRecommendations(client, {
    token: 'user-jwt',
    currentUserId: USER_ID,
    limit: 5,
    timeoutMs: 40,
    now: FIXED_NOW,
  });

  assert.equal(result.fallbackUsed, true);
  assert.equal(result.source, 'fallback');
  assert.equal(result.fallbackReason, 'ai_timeout_800ms');
  assert.equal(result.items.length, 1);
  assert.equal(result.items[0].auctionId, AUCTION_ACTIVE_SAME);
  assert.ok(calls.some((c) => c.pathname === '/api/auctions'));
});

test('loadSimilarRecommendations preserves confirmed 404 from Auction REST on AI failure', async () => {
  const { fetchImpl } = createMockFetch(async (url) => {
    if (url.pathname === `/api/auctions/${SOURCE_AUCTION}/similar`) {
      return jsonResponse(503, { code: 'AI_UNAVAILABLE', message: 'AI down' });
    }
    if (url.pathname === `/api/auctions/${SOURCE_AUCTION}`) {
      return jsonResponse(404, { code: 'NOT_FOUND', message: 'Auction not found' });
    }
    throw new Error(`Unexpected fallback listing call: ${url.pathname}`);
  });

  const client = createGatewayClient({ baseUrl: 'http://localhost:8080', fetchImpl });
  await assert.rejects(
    () =>
      loadSimilarRecommendations(client, {
        token: 'user-jwt',
        currentUserId: USER_ID,
        sourceAuctionId: SOURCE_AUCTION,
      }),
    (err) => err instanceof ApiError && err.status === 404,
  );
});

test('loadSimilarRecommendations enriches legacy null categories, filters ineligible/bidded auctions, and ranks deterministically', async () => {
  const activeFiltered = makeAuction({
    id: AUCTION_ACTIVE_SAME,
    productId: PROD_1,
    categoryId: CAT_MATCH,
    status: 'ACTIVE',
    endOffsetHours: 5,
  });
  const pendingFiltered = makeAuction({
    id: AUCTION_PENDING_SOON,
    productId: PROD_2,
    categoryId: CAT_OTHER,
    status: 'PENDING',
    startOffsetHours: 2,
    endOffsetHours: 4,
  });
  const legacyNullCat = makeAuction({
    id: AUCTION_LEGACY_NULL_CAT,
    productId: PROD_3,
    categoryId: null,
    status: 'ACTIVE',
    endOffsetHours: 2,
  });
  const ownAuction = makeAuction({
    id: AUCTION_OWN_SELLER,
    sellerId: USER_ID,
    categoryId: CAT_MATCH,
    status: 'ACTIVE',
    endOffsetHours: 1,
  });
  const userBidAuction = makeAuction({
    id: AUCTION_USER_BID,
    categoryId: CAT_MATCH,
    status: 'ACTIVE',
    endOffsetHours: 1,
  });
  const pendingTooFar = makeAuction({
    id: AUCTION_PENDING_FAR,
    categoryId: CAT_MATCH,
    status: 'PENDING',
    startOffsetHours: 25,
    endOffsetHours: 30,
  });
  const expiredActive = makeAuction({
    id: AUCTION_EXPIRED,
    categoryId: CAT_MATCH,
    status: 'ACTIVE',
    startOffsetHours: -5,
    endOffsetHours: -0.5,
  });
  const bidErrorAuction = makeAuction({
    id: AUCTION_BID_ERROR,
    categoryId: CAT_MATCH,
    status: 'ACTIVE',
    endOffsetHours: 1,
  });
  const sourceEcho = makeAuction({
    id: SOURCE_AUCTION,
    categoryId: null,
    productId: PROD_1,
    status: 'ACTIVE',
    endOffsetHours: 1,
  });

  const { fetchImpl, calls } = createMockFetch(async (url) => {
    if (url.pathname === `/api/auctions/${SOURCE_AUCTION}/similar`) {
      return jsonResponse(503, { code: 'AI_DOWN', message: 'Unavailable' });
    }
    if (url.pathname === `/api/auctions/${SOURCE_AUCTION}`) {
      return jsonResponse(200, sourceEcho);
    }
    if (url.pathname === `/api/products/${PROD_1}`) {
      return jsonResponse(200, { id: PROD_1, categoryId: CAT_MATCH });
    }
    if (url.pathname === `/api/products/${PROD_3}`) {
      return jsonResponse(200, { id: PROD_3, category: { id: CAT_MATCH } });
    }
    if (url.pathname === '/api/auctions') {
      const status = url.searchParams.get('status');
      const categoryId = url.searchParams.get('categoryId');
      const page = Number(url.searchParams.get('page') || 1);

      if (status === 'ACTIVE' && categoryId === CAT_MATCH) {
        return jsonResponse(200, {
          items: [activeFiltered, ownAuction, userBidAuction],
          total: 3,
          page,
          pageSize: AUCTION_PAGE_SIZE,
        });
      }
      if (status === 'PENDING' && categoryId === CAT_MATCH) {
        return jsonResponse(200, {
          items: [pendingTooFar],
          total: 1,
          page,
          pageSize: AUCTION_PAGE_SIZE,
        });
      }
      if (status === 'ACTIVE' && !categoryId) {
        const all = [sourceEcho, legacyNullCat, expiredActive, bidErrorAuction];
        return jsonResponse(200, {
          items: all,
          total: all.length,
          page,
          pageSize: AUCTION_PAGE_SIZE,
        });
      }
      if (status === 'PENDING' && !categoryId) {
        return jsonResponse(200, {
          items: [pendingFiltered],
          total: 1,
          page,
          pageSize: AUCTION_PAGE_SIZE,
        });
      }
    }
    if (url.pathname === `/api/auctions/${AUCTION_USER_BID}/bids`) {
      const page = Number(url.searchParams.get('page') || 1);
      const items = page === 1
        ? Array.from({ length: AUCTION_PAGE_SIZE }, (_, i) => makeBid(i, AUCTION_USER_BID))
        : [makeBid(AUCTION_PAGE_SIZE, AUCTION_USER_BID, USER_ID)];
      return jsonResponse(200, {
        items, total: AUCTION_PAGE_SIZE + 1, page, pageSize: AUCTION_PAGE_SIZE,
      });
    }
    if (url.pathname === `/api/auctions/${AUCTION_BID_ERROR}/bids`) {
      return jsonResponse(500, { code: 'DB_ERROR', message: 'fail-closed check' });
    }
    if (url.pathname.endsWith('/bids')) {
      return jsonResponse(200, {
        items: [],
        total: 0,
        page: 1,
        pageSize: AUCTION_PAGE_SIZE,
      });
    }
    throw new Error(`Unexpected request: ${url.pathname}?${url.searchParams}`);
  });

  const client = createGatewayClient({ baseUrl: 'http://localhost:8080', fetchImpl });
  const result = await loadSimilarRecommendations(client, {
    token: 'user-jwt',
    currentUserId: USER_ID,
    sourceAuctionId: SOURCE_AUCTION,
    limit: 10,
    now: FIXED_NOW,
  });

  assert.equal(result.fallbackUsed, true);
  assert.equal(result.source, 'fallback');
  assert.deepEqual(
    result.items.map((item) => item.auctionId),
    [AUCTION_LEGACY_NULL_CAT, AUCTION_ACTIVE_SAME, AUCTION_PENDING_SOON],
  );
  // Source product + legacy auction product should each only hit product endpoint once via cache.
  const prod3Calls = calls.filter((c) => c.pathname === `/api/products/${PROD_3}`);
  assert.equal(prod3Calls.length, 1);
});

test('confirmUserHasNotBid is fail-closed on malformed bid data or network errors', async () => {
  const { fetchImpl } = createMockFetch(async (url) => {
    if (url.pathname.includes(AUCTION_BID_ERROR)) {
      return jsonResponse(200, {
        items: [makeBid(1, AUCTION_BID_ERROR, 'not-a-uuid')],
        total: 1,
        page: 1,
        pageSize: AUCTION_PAGE_SIZE,
      });
    }
    return jsonResponse(200, {
      items: [makeBid(2, AUCTION_ACTIVE_SAME)],
      total: 1,
      page: 1,
      pageSize: AUCTION_PAGE_SIZE,
    });
  });

  const client = createGatewayClient({ baseUrl: 'http://localhost:8080', fetchImpl });
  assert.equal(await confirmUserHasNotBid(client, AUCTION_BID_ERROR, USER_ID), false);
  assert.equal(await confirmUserHasNotBid(client, AUCTION_ACTIVE_SAME, USER_ID), true);
  assert.equal(await confirmUserHasNotBid(client, 'bad-uuid', USER_ID), false);
});

test('isCandidateEligible & rankFallbackCandidates enforce D01 time windows and deterministic tie-break', () => {
  assert.equal(
    isCandidateEligible(
      makeAuction({ id: AUCTION_ACTIVE_SAME, status: 'PENDING', startOffsetHours: 0, endOffsetHours: 2 }),
      { currentUserId: USER_ID, nowMs: FIXED_NOW_MS },
    ),
    false, // PENDING starting <= now is excluded
  );
  assert.equal(
    isCandidateEligible(
      makeAuction({ id: AUCTION_ACTIVE_SAME, status: 'PENDING', startOffsetHours: 24, endOffsetHours: 26 }),
      { currentUserId: USER_ID, nowMs: FIXED_NOW_MS },
    ),
    true, // PENDING starting strictly after now within 24h inclusive
  );

  const uuidLow = '66666666-6666-4666-8666-666666666601';
  const uuidHigh = '66666666-6666-4666-8666-666666666602';
  const ranked = rankFallbackCandidates(
    [
      makeAuction({ id: uuidHigh, categoryId: CAT_MATCH, endOffsetHours: 2 }),
      makeAuction({ id: uuidLow, categoryId: CAT_MATCH, endOffsetHours: 2 }),
      makeAuction({ id: AUCTION_PENDING_SOON, categoryId: CAT_OTHER, endOffsetHours: 1 }),
    ],
    CAT_MATCH,
    3,
  );
  assert.deepEqual(
    ranked.map((r) => r.auctionId),
    [uuidLow, uuidHigh, AUCTION_PENDING_SOON],
  );
});

test('sendInteractionEvent sends POST /api/events with Idempotency-Key and validates inputs', async () => {
  const { fetchImpl, calls } = createMockFetch(async (url) => {
    if (url.pathname === '/api/events') {
      return jsonResponse(202, {
        eventId: '88888888-8888-4888-8888-888888888888',
        status: 'accepted',
      });
    }
    throw new Error(`Unexpected path ${url.pathname}`);
  });

  const client = createGatewayClient({ baseUrl: 'http://localhost:8080', fetchImpl });
  const res = await client.sendInteractionEvent('user-jwt', {
    auctionId: AUCTION_ACTIVE_SAME,
    type: 'watch',
    idempotencyKey: 'demo-key-123',
  });

  assert.equal(res.status, 202);
  assert.equal(res.data.status, 'accepted');
  assert.equal(calls[0].headers['Idempotency-Key'], 'demo-key-123');
  assert.deepEqual(calls[0].body.auctionId, AUCTION_ACTIVE_SAME);
  assert.deepEqual(calls[0].body.type, 'watch');

  await assert.rejects(
    () =>
      client.sendInteractionEvent('user-jwt', {
        auctionId: 'not-uuid',
        type: 'view',
      }),
    (err) => err instanceof ApiError && err.status === 400,
  );
  await assert.rejects(
    () =>
      client.sendInteractionEvent('user-jwt', {
        auctionId: AUCTION_ACTIVE_SAME,
        type: 'bid',
      }),
    (err) => err instanceof ApiError && err.status === 400,
  );
});

test('Admin fraud and notification client methods handle stats, cases, trimmed review note, and alerts', async () => {
  const { fetchImpl, calls } = createMockFetch(async (url, { method }) => {
    if (url.pathname === '/api/admin/fraud/cases/stats') {
      return jsonResponse(200, { open: 2, confirmed: 1, dismissed: 0, total: 3 });
    }
    if (url.pathname === '/api/admin/fraud/cases') {
      return jsonResponse(200, {
        items: [{ id: CASE_ID, status: 'OPEN', score: 0.91 }],
        total: 1,
        page: 1,
        pageSize: 20,
      });
    }
    if (url.pathname === `/api/admin/fraud/cases/${CASE_ID}` && method === 'GET') {
      return jsonResponse(200, { id: CASE_ID, status: 'OPEN', score: 0.91, reasons: [] });
    }
    if (url.pathname === `/api/admin/fraud/cases/${CASE_ID}` && method === 'PATCH') {
      return jsonResponse(200, { id: CASE_ID, status: 'CONFIRMED', note: 'Verified shill' });
    }
    if (url.pathname === '/api/notifications') {
      return jsonResponse(200, {
        items: [{ id: 'n1', type: 'FRAUD_ALERT', metadata: { caseId: CASE_ID } }],
        total: 1,
        page: 1,
        pageSize: 20,
      });
    }
    throw new Error(`Unexpected ${method} ${url.pathname}`);
  });

  const client = createGatewayClient({ baseUrl: 'http://localhost:8080', fetchImpl });
  const stats = await client.getFraudStats('admin-jwt');
  assert.equal(stats.data.open, 2);

  const cases = await client.listFraudCases('admin-jwt', { status: 'OPEN' });
  assert.equal(cases.data.items[0].id, CASE_ID);

  const detail = await client.getFraudCaseDetail('admin-jwt', CASE_ID);
  assert.equal(detail.data.score, 0.91);

  const reviewed = await client.reviewFraudCase('admin-jwt', CASE_ID, {
    status: 'CONFIRMED',
    note: '  Verified shill  ',
  });
  assert.equal(reviewed.data.status, 'CONFIRMED');
  const patchCall = calls.find((c) => c.method === 'PATCH');
  assert.equal(patchCall.body.note, 'Verified shill');

  const alerts = await client.listNotifications('admin-jwt', { pageSize: 10 });
  assert.equal(alerts.data.items[0].type, 'FRAUD_ALERT');

  await assert.rejects(
    () =>
      client.reviewFraudCase('admin-jwt', CASE_ID, {
        status: 'DISMISSED',
        note: '   ',
      }),
    (err) => err instanceof ApiError && err.status === 400,
  );
});

test('AI timeout includes slow response body and caps custom budgets at 800ms', async (t) => {
  const server = createServer((req, res) => {
    if (req.url.startsWith('/api/recommendations/') || req.url.includes('/similar?')) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.flushHeaders();
      const timer = setTimeout(() => res.end('{"items":[],"source":"hybrid"}'), 1500);
      res.on('close', () => clearTimeout(timer));
      return;
    }
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ items: [], total: 0, page: 1, pageSize: AUCTION_PAGE_SIZE }));
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => {
    server.closeAllConnections();
    return new Promise((resolve) => server.close(resolve));
  });
  const client = createGatewayClient({
    baseUrl: 'http://127.0.0.1:' + server.address().port,
    aiTimeoutMs: 5000,
  });
  assert.equal(client.aiTimeoutMs, 800);
  const [result] = await Promise.all([
    loadForMeRecommendations(client, {
      token: 'user-jwt', currentUserId: USER_ID, timeoutMs: 5000, now: FIXED_NOW,
    }),
    assert.rejects(
      client.getSimilarFromAi('user-jwt', SOURCE_AUCTION, { timeoutMs: 5000 }),
      (error) => error.isTimeout && error.message.includes('800ms'),
    ),
  ]);
  assert.equal(result.fallbackUsed, true);
  assert.equal(result.fallbackReason, 'ai_timeout_800ms');
  assert.deepEqual(result.items, []);
});

function makeBid(index, auctionId = AUCTION_ACTIVE_SAME, bidderId = SELLER_A) {
  return {
    id: 'aaaaaaaa-aaaa-4aaa-8aaa-' + index.toString(16).padStart(12, '0'),
    auctionId, bidderId, amount: '120000', createdAt: isoOffset(-1),
  };
}

test('bid verification rejects truncated pages, duplicates, and wrong auction IDs', async () => {
  const first = makeBid(1);
  const invalidPages = [
    { items: [], total: 2 },
    { items: [first], total: 2 },
    { items: [first, { ...first, id: first.id.toUpperCase() }], total: 2 },
    { items: [makeBid(1, AUCTION_USER_BID)], total: 1 },
    { items: [{ ...first, id: undefined }], total: 1 },
    { items: [first], total: 1, pageSize: 1 },
  ];
  for (const body of invalidPages) {
    const client = { listAuctionBids: async () => ({ data: {
      page: 1, pageSize: AUCTION_PAGE_SIZE, ...body,
    } }) };
    assert.equal(await confirmUserHasNotBid(client, AUCTION_ACTIVE_SAME, USER_ID), false);
  }
});

test('bid verification requires all pages and rejects case-insensitive bidder matches', async () => {
  const userId = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
  const firstPage = Array.from({ length: AUCTION_PAGE_SIZE }, (_, i) => makeBid(i));
  const pages = [];
  const verify = (lastPage) => confirmUserHasNotBid({
    listAuctionBids: async (_, { page }) => {
      pages.push(page);
      return { data: {
        page, pageSize: AUCTION_PAGE_SIZE, total: AUCTION_PAGE_SIZE + 1,
        items: page === 1 ? firstPage : lastPage,
      } };
    },
  }, AUCTION_ACTIVE_SAME, userId);
  assert.equal(await verify([makeBid(AUCTION_PAGE_SIZE)]), true);
  assert.deepEqual(pages, [1, 2]);
  assert.equal(await verify([]), false);
  assert.equal(await verify([makeBid(AUCTION_PAGE_SIZE, AUCTION_ACTIVE_SAME, userId.toUpperCase())]), false);
  assert.equal(await verify([firstPage[0]]), false);
  assert.equal(await confirmUserHasNotBid({
    listAuctionBids: async () => ({ data: { items: [], total: 0, page: 1, pageSize: AUCTION_PAGE_SIZE } }),
  }, AUCTION_ACTIVE_SAME, userId), true);
});

test('fallback handles UUID casing for ownership, source exclusion, ranking and deduplication', () => {
  const userId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
  const sourceId = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
  const categoryId = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
  const options = { currentUserId: userId.toUpperCase(), nowMs: FIXED_NOW_MS,
    sourceAuctionId: sourceId.toUpperCase() };
  assert.equal(isCandidateEligible(makeAuction({ id: sourceId }), options), false);
  assert.equal(isCandidateEligible(makeAuction({
    id: AUCTION_ACTIVE_SAME, sellerId: userId,
  }), options), false);
  const ranked = rankFallbackCandidates([
    makeAuction({ id: sourceId, categoryId }),
    makeAuction({ id: sourceId.toUpperCase(), categoryId }),
    makeAuction({ id: AUCTION_ACTIVE_SAME, categoryId: CAT_OTHER, endOffsetHours: 1 }),
  ], categoryId.toUpperCase(), 10);
  assert.deepEqual(ranked.map((row) => row.auctionId), [sourceId, AUCTION_ACTIVE_SAME]);
});

test('fallback returns empty when auction listings fail or are incomplete', async () => {
  const auction = makeAuction({ id: AUCTION_ACTIVE_SAME });
  let bidCalls = 0;
  const client = {
    listAuctions: async ({ status }) => {
      if (status === 'PENDING') throw new Error('Auction unavailable');
      return { data: { items: [auction], total: 2, page: 1, pageSize: AUCTION_PAGE_SIZE } };
    },
    listAuctionBids: async () => { bidCalls += 1; },
  };
  const result = await runRestFallback(client, { currentUserId: USER_ID, now: FIXED_NOW });
  assert.deepEqual(result.items, []);
  assert.equal(result.fallbackReason, 'upstream_unavailable');
  assert.equal(bidCalls, 0);
});
