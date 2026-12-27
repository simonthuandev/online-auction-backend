export class ApiError extends Error {
  /**
   * @param {{
   *   status?: number;
   *   code?: string;
   *   message?: string;
   *   requestId?: string | null;
   *   details?: unknown;
   *   isTimeout?: boolean;
   *   isNetworkError?: boolean;
   * }} options
   */
  constructor({
    status = 0,
    code = 'REQUEST_FAILED',
    message = 'Request failed',
    requestId = null,
    details = undefined,
    isTimeout = false,
    isNetworkError = false,
  } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
    this.isTimeout = isTimeout;
    this.isNetworkError = isNetworkError;
  }
}

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Validate standard UUID format.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isUuid(value) {
  return typeof value === 'string' && UUID_REGEX.test(value.trim());
}

/**
 * Generate a UUID v4 string for Idempotency-Key / X-Request-Id headers.
 * @returns {string}
 */
export function createUuid() {
  if (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function') {
    return globalThis.crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (globalThis.crypto && typeof globalThis.crypto.getRandomValues === 'function') {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < 16; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function defaultStatusMessage(status) {
  switch (status) {
    case 400:
      return 'Invalid request';
    case 401:
      return 'Unauthorized (missing or invalid access token)';
    case 403:
      return 'Forbidden (insufficient role)';
    case 404:
      return 'Resource not found';
    case 409:
      return 'Conflict';
    case 503:
      return 'Service unavailable';
    default:
      return status >= 500 ? 'Upstream server error' : `HTTP ${status}`;
  }
}

function defaultStatusCode(status) {
  switch (status) {
    case 400:
      return 'INVALID_REQUEST';
    case 401:
      return 'UNAUTHORIZED';
    case 403:
      return 'FORBIDDEN';
    case 404:
      return 'NOT_FOUND';
    case 409:
      return 'CONFLICT';
    case 503:
      return 'SERVICE_UNAVAILABLE';
    default:
      return status >= 500 ? 'UPSTREAM_UNAVAILABLE' : 'REQUEST_FAILED';
  }
}

/**
 * Execute an HTTP JSON request with optional AbortController timeout and envelope parsing.
 * @param {string} url
 * @param {{
 *   method?: string;
 *   token?: string | null;
 *   headers?: Record<string, string>;
 *   body?: unknown;
 *   timeoutMs?: number;
 *   fetchImpl?: typeof fetch;
 * }} [options]
 */
export async function requestJson(
  url,
  {
    method = 'GET',
    token = null,
    headers = {},
    body = undefined,
    timeoutMs = 5000,
    fetchImpl = globalThis.fetch,
  } = {},
) {
  if (typeof fetchImpl !== 'function') {
    throw new TypeError('fetch implementation is required');
  }

  const requestHeaders = { ...headers };
  if (token) {
    requestHeaders.Authorization = `Bearer ${token}`;
  }
  if (body !== undefined && !requestHeaders['Content-Type']) {
    requestHeaders['Content-Type'] = 'application/json';
  }

  const controller =
    typeof AbortController === 'function' && timeoutMs && timeoutMs > 0
      ? new AbortController()
      : null;
  let timerId = null;
  if (controller) {
    timerId = setTimeout(() => controller.abort(), timeoutMs);
  }

  const startedAt = Date.now();
  let response;
  let rawText;
  try {
    response = await fetchImpl(url, {
      method,
      headers: requestHeaders,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      ...(controller ? { signal: controller.signal } : {}),
    });
    rawText = await response.text();
  } catch (err) {
    const durationMs = Date.now() - startedAt;
    if (controller?.signal.aborted || err?.name === 'AbortError') {
      throw new ApiError({
        status: 0,
        code: 'TIMEOUT',
        message: `Request timed out after ${timeoutMs}ms (${durationMs}ms)`,
        isTimeout: true,
      });
    }
    throw new ApiError({
      status: 0,
      code: 'NETWORK_ERROR',
      message: err instanceof Error ? err.message : 'Network error',
      isNetworkError: true,
    });
  } finally {
    if (timerId !== null) {
      clearTimeout(timerId);
    }
  }

  const durationMs = Date.now() - startedAt;
  const headerRequestId =
    response.headers && typeof response.headers.get === 'function'
      ? response.headers.get('x-request-id')
      : null;

  let parsed = null;
  if (rawText) {
    try {
      parsed = JSON.parse(rawText);
    } catch {
      parsed = null;
    }
  }

  const requestId =
    (parsed && typeof parsed === 'object' && typeof parsed.requestId === 'string'
      ? parsed.requestId
      : headerRequestId) || null;

  if (!response.ok) {
    const code =
      parsed && typeof parsed === 'object' && typeof parsed.code === 'string'
        ? parsed.code
        : defaultStatusCode(response.status);
    const message =
      parsed && typeof parsed === 'object' && typeof parsed.message === 'string'
        ? parsed.message
        : defaultStatusMessage(response.status);
    const details =
      parsed && typeof parsed === 'object' && 'details' in parsed
        ? parsed.details
        : undefined;
    throw new ApiError({
      status: response.status,
      code,
      message,
      requestId,
      details,
    });
  }

  return {
    status: response.status,
    data: parsed,
    requestId,
    durationMs,
  };
}

/**
 * Create a client scoped to the KrakenD REST gateway.
 * @param {{
 *   baseUrl?: string;
 *   fetchImpl?: typeof fetch;
 *   aiTimeoutMs?: number;
 *   onLog?: (entry: Record<string, unknown>) => void;
 * }} [config]
 */
export function createGatewayClient({
  baseUrl = 'http://localhost:8080',
  fetchImpl = globalThis.fetch,
  aiTimeoutMs = 3000,
  onLog = null,
} = {}) {
  const boundedAiTimeout = (value) => Number.isFinite(value) && value > 0
    ? Math.min(value, 3000)
    : 3000;
  aiTimeoutMs = boundedAiTimeout(aiTimeoutMs);
  const normalizedBase = String(baseUrl).replace(/\/+$/, '');

  async function call(path, options = {}) {
    const method = options.method || 'GET';
    try {
      const result = await requestJson(`${normalizedBase}${path}`, {
        ...options,
        fetchImpl,
      });
      if (typeof onLog === 'function') {
        onLog({
          method,
          path,
          status: result.status,
          durationMs: result.durationMs,
          requestId: result.requestId,
          ok: true,
        });
      }
      return result;
    } catch (error) {
      if (typeof onLog === 'function') {
        onLog({
          method,
          path,
          status: error instanceof ApiError ? error.status : 0,
          code: error instanceof ApiError ? error.code : 'UNKNOWN',
          message: error instanceof Error ? error.message : String(error),
          requestId: error instanceof ApiError ? error.requestId : null,
          ok: false,
        });
      }
      throw error;
    }
  }

  return {
    baseUrl: normalizedBase,
    aiTimeoutMs,

    async login(email, password) {
      const res = await call('/api/auth/login', {
        method: 'POST',
        body: { email, password },
        timeoutMs: 5000,
      });
      return res;
    },

    async getMe(token) {
      return call('/api/auth/me', {
        method: 'GET',
        token,
        timeoutMs: 5000,
      });
    },

    async sendInteractionEvent(
      token,
      { auctionId, type, occurredAt = new Date().toISOString(), idempotencyKey },
    ) {
      if (!isUuid(auctionId)) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'auctionId must be a valid UUID',
        });
      }
      if (type !== 'view' && type !== 'watch') {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'type must be view or watch',
        });
      }
      const key =
        typeof idempotencyKey === 'string' && idempotencyKey.trim().length > 0
          ? idempotencyKey.trim()
          : createUuid();
      if (key.length > 128) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'Idempotency-Key must be between 1 and 128 characters',
        });
      }
      return call('/api/events', {
        method: 'POST',
        token,
        headers: {
          'Idempotency-Key': key,
        },
        body: {
          auctionId: auctionId.trim(),
          type,
          occurredAt,
        },
        timeoutMs: 5000,
      });
    },

    async getForMeFromAi(token, { limit = 10, timeoutMs = aiTimeoutMs } = {}) {
      const params = new URLSearchParams({ limit: String(limit) });
      return call(`/api/recommendations/for-me?${params.toString()}`, {
        method: 'GET',
        token,
        timeoutMs: boundedAiTimeout(timeoutMs),
      });
    },

    async getSimilarFromAi(
      token,
      auctionId,
      { limit = 10, timeoutMs = aiTimeoutMs } = {},
    ) {
      if (!isUuid(auctionId)) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'auctionId must be a valid UUID',
        });
      }
      const params = new URLSearchParams({ limit: String(limit) });
      return call(
        `/api/auctions/${encodeURIComponent(auctionId.trim())}/similar?${params.toString()}`,
        {
          method: 'GET',
          token,
          timeoutMs: boundedAiTimeout(timeoutMs),
        },
      );
    },

    async listAuctions({
      status,
      sort,
      page = 1,
      pageSize = 100,
      categoryId = undefined,
      search = undefined,
    } = {}) {
      const params = new URLSearchParams({
        page: String(page),
        pageSize: String(pageSize),
      });
      if (status) params.set('status', status);
      if (sort) params.set('sort', sort);
      if (categoryId) params.set('categoryId', categoryId);
      if (search) params.set('search', search);
      return call(`/api/auctions?${params.toString()}`, {
        method: 'GET',
        timeoutMs: 5000,
      });
    },

    async getAuction(auctionId) {
      if (!isUuid(auctionId)) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'auctionId must be a valid UUID',
        });
      }
      return call(`/api/auctions/${encodeURIComponent(auctionId.trim())}`, {
        method: 'GET',
        timeoutMs: 5000,
      });
    },

    async listAuctionBids(auctionId, { page = 1, pageSize = 100 } = {}) {
      if (!isUuid(auctionId)) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'auctionId must be a valid UUID',
        });
      }
      const params = new URLSearchParams({
        page: String(page),
        pageSize: String(pageSize),
      });
      return call(
        `/api/auctions/${encodeURIComponent(auctionId.trim())}/bids?${params.toString()}`,
        {
          method: 'GET',
          timeoutMs: 5000,
        },
      );
    },

    async getProduct(productId) {
      if (!isUuid(productId)) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'productId must be a valid UUID',
        });
      }
      return call(`/api/products/${encodeURIComponent(productId.trim())}`, {
        method: 'GET',
        timeoutMs: 5000,
      });
    },

    async getFraudStats(token) {
      return call('/api/admin/fraud/cases/stats', {
        method: 'GET',
        token,
        timeoutMs: 5000,
      });
    },

    async listFraudCases(token, { status = undefined, page = 1, pageSize = 20 } = {}) {
      const params = new URLSearchParams({
        page: String(page),
        pageSize: String(pageSize),
      });
      if (status) params.set('status', status);
      return call(`/api/admin/fraud/cases?${params.toString()}`, {
        method: 'GET',
        token,
        timeoutMs: 5000,
      });
    },

    async getFraudCaseDetail(token, caseId) {
      if (!isUuid(caseId)) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'caseId must be a valid UUID',
        });
      }
      return call(`/api/admin/fraud/cases/${encodeURIComponent(caseId.trim())}`, {
        method: 'GET',
        token,
        timeoutMs: 5000,
      });
    },

    async reviewFraudCase(token, caseId, { status, note }) {
      if (!isUuid(caseId)) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'caseId must be a valid UUID',
        });
      }
      if (status !== 'CONFIRMED' && status !== 'DISMISSED') {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'status must be CONFIRMED or DISMISSED',
        });
      }
      const trimmedNote = typeof note === 'string' ? note.trim() : '';
      if (trimmedNote.length < 1 || trimmedNote.length > 500) {
        throw new ApiError({
          status: 400,
          code: 'INVALID_REQUEST',
          message: 'note must be between 1 and 500 characters',
        });
      }
      return call(`/api/admin/fraud/cases/${encodeURIComponent(caseId.trim())}`, {
        method: 'PATCH',
        token,
        body: {
          status,
          note: trimmedNote,
        },
        timeoutMs: 5000,
      });
    },

    async listNotifications(token, { page = 1, pageSize = 20, status = undefined } = {}) {
      const params = new URLSearchParams({
        page: String(page),
        pageSize: String(pageSize),
      });
      if (status) params.set('status', status);
      return call(`/api/notifications?${params.toString()}`, {
        method: 'GET',
        token,
        timeoutMs: 5000,
      });
    },
  };
}
