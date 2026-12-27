import {
  ApiError,
  createGatewayClient,
  createUuid,
  isUuid,
} from './api.js';
import {
  DEFAULT_AI_TIMEOUT_MS,
  loadForMeRecommendations,
  loadSimilarRecommendations,
} from './fallback.js';

const STORAGE_KEY_TOKEN = 'auction_ai_demo_access_token';
const STORAGE_KEY_GATEWAY = 'auction_ai_demo_gateway_url';

const state = {
  token: null,
  principal: null,
  preferredCategoryId: null,
  auctionCache: new Map(),
  categoryCache: new Map(),
  fraudPage: 1,
  fraudPageSize: 10,
  fraudTotal: 0,
  selectedCaseId: null,
  logs: [],
};

const el = {
  gatewayUrl: document.getElementById('gatewayUrl'),
  loginForm: document.getElementById('loginForm'),
  loginEmail: document.getElementById('loginEmail'),
  loginPassword: document.getElementById('loginPassword'),
  logoutBtn: document.getElementById('logoutBtn'),
  tokenForm: document.getElementById('tokenForm'),
  manualTokenInput: document.getElementById('manualTokenInput'),
  authFeedback: document.getElementById('authFeedback'),
  principalRole: document.getElementById('principalRole'),
  principalSub: document.getElementById('principalSub'),

  tabRecommendBtn: document.getElementById('tabRecommendBtn'),
  tabAdminBtn: document.getElementById('tabAdminBtn'),
  tabRecommend: document.getElementById('tabRecommend'),
  tabAdmin: document.getElementById('tabAdmin'),

  recLimit: document.getElementById('recLimit'),
  recTimeoutMs: document.getElementById('recTimeoutMs'),
  preferredCategoryInput: document.getElementById('preferredCategoryInput'),
  simulateAiOutage: document.getElementById('simulateAiOutage'),

  loadForMeBtn: document.getElementById('loadForMeBtn'),
  forMeSourceBadge: document.getElementById('forMeSourceBadge'),
  forMeBanner: document.getElementById('forMeBanner'),
  forMeList: document.getElementById('forMeList'),

  refreshCatalogBtn: document.getElementById('refreshCatalogBtn'),
  similarForm: document.getElementById('similarForm'),
  similarAuctionSelect: document.getElementById('similarAuctionSelect'),
  similarAuctionIdInput: document.getElementById('similarAuctionIdInput'),
  similarSourceBadge: document.getElementById('similarSourceBadge'),
  similarSourceSummary: document.getElementById('similarSourceSummary'),
  similarBanner: document.getElementById('similarBanner'),
  similarList: document.getElementById('similarList'),

  eventForm: document.getElementById('eventForm'),
  eventAuctionId: document.getElementById('eventAuctionId'),
  eventType: document.getElementById('eventType'),
  eventIdempotencyKey: document.getElementById('eventIdempotencyKey'),
  regenIdempKeyBtn: document.getElementById('regenIdempKeyBtn'),
  eventFeedback: document.getElementById('eventFeedback'),

  refreshAdminBtn: document.getElementById('refreshAdminBtn'),
  adminBanner: document.getElementById('adminBanner'),
  statPending: document.getElementById('statPending'),
  statConfirmed: document.getElementById('statConfirmed'),
  statDismissed: document.getElementById('statDismissed'),
  fraudStatusFilter: document.getElementById('fraudStatusFilter'),
  fraudCaseTableBody: document.getElementById('fraudCaseTableBody'),
  fraudPrevPageBtn: document.getElementById('fraudPrevPageBtn'),
  fraudNextPageBtn: document.getElementById('fraudNextPageBtn'),
  fraudPageInfo: document.getElementById('fraudPageInfo'),

  refreshNotifBtn: document.getElementById('refreshNotifBtn'),
  fraudAlertList: document.getElementById('fraudAlertList'),

  caseDetailStatusBadge: document.getElementById('caseDetailStatusBadge'),
  caseDetailEmpty: document.getElementById('caseDetailEmpty'),
  caseDetailContent: document.getElementById('caseDetailContent'),
  caseDetailMeta: document.getElementById('caseDetailMeta'),
  caseReasonsList: document.getElementById('caseReasonsList'),
  caseFeaturesBody: document.getElementById('caseFeaturesBody'),
  reviewCaseForm: document.getElementById('reviewCaseForm'),
  reviewStatusSelect: document.getElementById('reviewStatusSelect'),
  reviewNoteInput: document.getElementById('reviewNoteInput'),
  reviewNoteCounter: document.getElementById('reviewNoteCounter'),
  reviewFeedback: document.getElementById('reviewFeedback'),

  activityLog: document.getElementById('activityLog'),
  clearLogBtn: document.getElementById('clearLogBtn'),
};

function getClient() {
  const rawUrl = el.gatewayUrl.value.trim() || 'http://localhost:8080';
  const timeoutValue = Number.parseInt(el.recTimeoutMs.value, 10);
  const aiTimeoutMs =
    Number.isFinite(timeoutValue) && timeoutValue >= 100
      ? Math.min(timeoutValue, DEFAULT_AI_TIMEOUT_MS)
      : DEFAULT_AI_TIMEOUT_MS;
  return createGatewayClient({
    baseUrl: rawUrl,
    aiTimeoutMs,
    onLog: (entry) => appendLog(entry),
  });
}

function appendLog(entry) {
  state.logs.unshift({
    at: new Date().toISOString(),
    ...entry,
  });
  if (state.logs.length > 50) {
    state.logs.length = 50;
  }
  renderLogs();
}

function renderLogs() {
  el.activityLog.replaceChildren();
  if (state.logs.length === 0) {
    const empty = document.createElement('p');
    empty.className = 'empty-state';
    empty.textContent = 'Chưa có request nào.';
    el.activityLog.appendChild(empty);
    return;
  }
  for (const item of state.logs) {
    const row = document.createElement('div');
    row.className = 'log-entry';

    const left = document.createElement('span');
    left.className = 'mono';
    left.textContent = `[${item.at.slice(11, 19)}] ${item.method} ${item.path}`;

    const right = document.createElement('span');
    right.className = item.ok ? 'badge badge-ok' : 'badge badge-danger';
    const metaParts = [
      item.status ? `HTTP ${item.status}` : item.code || 'ERROR',
      typeof item.durationMs === 'number' ? `${item.durationMs}ms` : null,
      item.requestId ? `req=${item.requestId}` : null,
    ].filter(Boolean);
    right.textContent = metaParts.join(' · ');

    row.append(left, right);
    el.activityLog.appendChild(row);
  }
}

function showFeedback(target, kind, text) {
  target.hidden = false;
  target.className = `feedback feedback-${kind}`;
  target.textContent = text;
}

function hideFeedback(target) {
  target.hidden = true;
  target.textContent = '';
}

function formatError(error) {
  if (error instanceof ApiError) {
    const reqPart = error.requestId ? ` (requestId: ${error.requestId})` : '';
    return `HTTP ${error.status || 0} [${error.code}]: ${error.message}${reqPart}`;
  }
  return error instanceof Error ? error.message : String(error);
}

function formatVnd(amount) {
  if (typeof amount !== 'string' || !/^\d+$/.test(amount)) {
    return String(amount ?? '-');
  }
  return `${amount.replace(/\B(?=(\d{3})+(?!\d))/g, '.')} VND`;
}

function formatIso(value) {
  if (!value) return '-';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  return parsed.toISOString().replace('T', ' ').slice(0, 19) + ' UTC';
}

function setSourceBadge(target, source, fallbackUsed) {
  target.textContent = fallbackUsed ? `${source} (REST)` : source;
  if (source === 'fallback') {
    target.className = 'badge badge-warn';
  } else if (source === 'hybrid' || source === 'content' || source === 'cold_start') {
    target.className = 'badge badge-ok';
  } else {
    target.className = 'badge badge-muted';
  }
}

function updatePrincipalUi() {
  if (!state.principal) {
    el.principalRole.textContent = 'Chưa đăng nhập';
    el.principalRole.className = 'badge badge-muted';
    el.principalSub.textContent = 'Chỉ dùng JWT sub từ /api/auth/me';
    el.logoutBtn.hidden = true;
    return;
  }
  el.principalRole.textContent = state.principal.role;
  el.principalRole.className =
    state.principal.role === 'ADMIN' ? 'badge badge-warn' : 'badge badge-ok';
  el.principalSub.textContent = `${state.principal.email} · sub=${state.principal.sub || state.principal.id}`;
  el.logoutBtn.hidden = false;
}

function switchTab(name) {
  const isAdmin = name === 'admin';
  el.tabRecommend.hidden = isAdmin;
  el.tabAdmin.hidden = !isAdmin;
  el.tabRecommendBtn.classList.toggle('is-active', !isAdmin);
  el.tabAdminBtn.classList.toggle('is-active', isAdmin);
}

async function authenticateWithToken(token) {
  const trimmed = String(token || '').trim();
  if (!trimmed) {
    throw new Error('Access token không được để trống');
  }
  const client = getClient();
  const meRes = await client.getMe(trimmed);
  state.token = trimmed;
  state.principal = meRes.data;
  try {
    globalThis.localStorage?.setItem(STORAGE_KEY_TOKEN, trimmed);
  } catch {
    // Ignore storage quota / privacy errors
  }
  updatePrincipalUi();
  showFeedback(
    el.authFeedback,
    'ok',
    `Đã xác thực ${state.principal.email} (${state.principal.role}, sub=${state.principal.sub})`,
  );
  if (state.principal.role === 'ADMIN') {
    switchTab('admin');
    void loadAdminDashboard();
  }
}

function clearSession() {
  state.token = null;
  state.principal = null;
  state.selectedCaseId = null;
  try {
    globalThis.localStorage?.removeItem(STORAGE_KEY_TOKEN);
  } catch {
    // Ignore
  }
  updatePrincipalUi();
}

async function resolveAuctionSummary(client, item) {
  if (item.auction && typeof item.auction === 'object') {
    state.auctionCache.set(item.auctionId, item.auction);
    return item.auction;
  }
  if (state.auctionCache.has(item.auctionId)) {
    return state.auctionCache.get(item.auctionId);
  }
  try {
    const res = await client.getAuction(item.auctionId);
    state.auctionCache.set(item.auctionId, res.data);
    return res.data;
  } catch {
    return null;
  }
}

function renderRecommendationCards(target, items, client) {
  target.replaceChildren();
  if (!items || items.length === 0) {
    const empty = document.createElement('p');
    empty.className = 'empty-state';
    empty.textContent = 'Không có phiên đấu giá phù hợp.';
    target.appendChild(empty);
    return;
  }

  for (const item of items) {
    const card = document.createElement('article');
    card.className = 'rec-item';

    const top = document.createElement('div');
    top.className = 'rec-item-top';

    const title = document.createElement('h3');
    title.className = 'rec-title';
    title.textContent = item.auction?.productTitle || `Phiên ${item.auctionId}`;

    const scoreBadge = document.createElement('span');
    scoreBadge.className = 'badge badge-ok';
    scoreBadge.textContent = `score ${Number(item.score).toFixed(3)}`;
    top.append(title, scoreBadge);

    const meta = document.createElement('div');
    meta.className = 'rec-meta';
    const metaFields = [
      `ID: ${item.auctionId}`,
      item.auction ? `Trạng thái: ${item.auction.status}` : null,
      item.auction ? `Giá: ${formatVnd(item.auction.currentPrice)}` : null,
      item.auction ? `Kết thúc: ${formatIso(item.auction.endTime)}` : null,
      item.auction?.categoryId ? `Category: ${item.auction.categoryId}` : null,
    ].filter(Boolean);
    meta.textContent = metaFields.join(' · ');

    const actions = document.createElement('div');
    actions.className = 'rec-actions';

    const viewBtn = document.createElement('button');
    viewBtn.type = 'button';
    viewBtn.className = 'btn btn-ghost btn-sm';
    viewBtn.textContent = 'Gửi view';
    viewBtn.addEventListener('click', () => {
      void quickSendInteraction(item.auctionId, 'view');
    });

    const watchBtn = document.createElement('button');
    watchBtn.type = 'button';
    watchBtn.className = 'btn btn-ghost btn-sm';
    watchBtn.textContent = 'Gửi watch';
    watchBtn.addEventListener('click', () => {
      void quickSendInteraction(item.auctionId, 'watch');
    });

    const similarBtn = document.createElement('button');
    similarBtn.type = 'button';
    similarBtn.className = 'btn btn-secondary btn-sm';
    similarBtn.textContent = 'Tìm tương tự';
    similarBtn.addEventListener('click', () => {
      el.similarAuctionIdInput.value = item.auctionId;
      void handleLoadSimilar();
    });

    actions.append(viewBtn, watchBtn, similarBtn);
    card.append(top, meta, actions);
    target.appendChild(card);

    if (!item.auction) {
      void resolveAuctionSummary(client, item).then((auction) => {
        if (!auction) return;
        title.textContent = auction.productTitle || `Phiên ${item.auctionId}`;
        meta.textContent = [
          `ID: ${auction.id}`,
          `Trạng thái: ${auction.status}`,
          `Giá: ${formatVnd(auction.currentPrice)}`,
          `Kết thúc: ${formatIso(auction.endTime)}`,
          auction.categoryId ? `Category: ${auction.categoryId}` : 'Category: null',
        ].join(' · ');
      });
    }
  }
}

function getPreferredCategoryId() {
  const manual = el.preferredCategoryInput.value.trim();
  if (isUuid(manual)) {
    return manual;
  }
  return state.preferredCategoryId;
}

function getRecommendationOptions() {
  const rawLimit = Number.parseInt(el.recLimit.value, 10);
  const limit = Number.isFinite(rawLimit)
    ? Math.min(50, Math.max(1, rawLimit))
    : 10;
  el.recLimit.value = String(limit);

  const rawTimeout = Number.parseInt(el.recTimeoutMs.value, 10);
  const timeoutMs =
    Number.isFinite(rawTimeout) && rawTimeout >= 100
      ? Math.min(rawTimeout, DEFAULT_AI_TIMEOUT_MS)
      : DEFAULT_AI_TIMEOUT_MS;
  el.recTimeoutMs.value = String(timeoutMs);

  return {
    limit,
    timeoutMs,
    simulateAiFailure: el.simulateAiOutage.checked,
  };
}

async function handleLoadForMe() {
  if (!state.token || !state.principal) {
    showFeedback(el.forMeBanner, 'error', 'Vui lòng đăng nhập tài khoản USER trước.');
    return;
  }
  hideFeedback(el.forMeBanner);
  const client = getClient();
  const { limit, timeoutMs, simulateAiFailure } = getRecommendationOptions();

  try {
    const result = await loadForMeRecommendations(client, {
      token: state.token,
      currentUserId: state.principal.sub || state.principal.id,
      limit,
      preferredCategoryId: getPreferredCategoryId(),
      timeoutMs,
      simulateAiFailure,
      categoryCache: state.categoryCache,
    });
    setSourceBadge(el.forMeSourceBadge, result.source, result.fallbackUsed);
    if (result.fallbackUsed) {
      showFeedback(
        el.forMeBanner,
        'warn',
        `Đã chuyển sang Auction/Product REST fallback (${result.fallbackReason}) trong ${result.durationMs}ms.`,
      );
    } else {
      showFeedback(
        el.forMeBanner,
        'ok',
        `AI phản hồi source="${result.source}" (${result.items.length} phiên) trong ${result.durationMs}ms.`,
      );
    }
    renderRecommendationCards(el.forMeList, result.items, client);
  } catch (error) {
    setSourceBadge(el.forMeSourceBadge, 'error', false);
    showFeedback(el.forMeBanner, 'error', formatError(error));
  }
}

async function handleLoadSimilar() {
  if (!state.token || !state.principal) {
    showFeedback(el.similarBanner, 'error', 'Vui lòng đăng nhập tài khoản USER trước.');
    return;
  }
  const sourceAuctionId = el.similarAuctionIdInput.value.trim();
  if (!isUuid(sourceAuctionId)) {
    showFeedback(el.similarBanner, 'error', 'Source Auction UUID không hợp lệ.');
    return;
  }

  hideFeedback(el.similarBanner);
  el.similarSourceSummary.hidden = true;
  const client = getClient();
  const { limit, timeoutMs, simulateAiFailure } = getRecommendationOptions();

  try {
    const result = await loadSimilarRecommendations(client, {
      token: state.token,
      currentUserId: state.principal.sub || state.principal.id,
      sourceAuctionId,
      limit,
      timeoutMs,
      simulateAiFailure,
      categoryCache: state.categoryCache,
    });
    setSourceBadge(el.similarSourceBadge, result.source, result.fallbackUsed);

    const sourceAuction =
      result.sourceAuction ||
      (await resolveAuctionSummary(client, { auctionId: sourceAuctionId }));
    if (sourceAuction) {
      el.similarSourceSummary.hidden = false;
      el.similarSourceSummary.textContent = `Phiên nguồn: ${sourceAuction.productTitle || sourceAuction.id} · ${sourceAuction.status} · Giá ${formatVnd(sourceAuction.currentPrice)} · Category ${sourceAuction.categoryId || 'null'}`;
    }

    if (result.fallbackUsed) {
      showFeedback(
        el.similarBanner,
        'warn',
        `Đã chuyển sang Auction/Product REST fallback (${result.fallbackReason}) trong ${result.durationMs}ms.`,
      );
    } else {
      showFeedback(
        el.similarBanner,
        'ok',
        `AI phản hồi source="${result.source}" (${result.items.length} phiên) trong ${result.durationMs}ms.`,
      );
    }
    renderRecommendationCards(el.similarList, result.items, client);
  } catch (error) {
    setSourceBadge(el.similarSourceBadge, 'error', false);
    showFeedback(el.similarBanner, 'error', formatError(error));
    el.similarList.replaceChildren();
  }
}

async function refreshOpenCatalog() {
  const client = getClient();
  try {
    const [activeRes, pendingRes] = await Promise.all([
      client.listAuctions({ status: 'ACTIVE', sort: 'ending_soon', page: 1, pageSize: 50 }),
      client.listAuctions({ status: 'PENDING', sort: 'starting_soon', page: 1, pageSize: 50 }),
    ]);
    const combined = [
      ...(activeRes.data?.items || []),
      ...(pendingRes.data?.items || []),
    ];
    el.similarAuctionSelect.replaceChildren();
    const placeholder = document.createElement('option');
    placeholder.value = '';
    placeholder.textContent =
      combined.length > 0
        ? `-- Chọn phiên (${combined.length} phiên ACTIVE/PENDING) --`
        : '-- Không có phiên ACTIVE/PENDING --';
    el.similarAuctionSelect.appendChild(placeholder);

    for (const auction of combined) {
      state.auctionCache.set(auction.id, auction);
      const opt = document.createElement('option');
      opt.value = auction.id;
      opt.textContent = `[${auction.status}] ${auction.productTitle || auction.id} (${formatVnd(auction.currentPrice)})`;
      el.similarAuctionSelect.appendChild(opt);
    }
  } catch (error) {
    showFeedback(el.similarBanner, 'error', `Không tải được danh sách phiên: ${formatError(error)}`);
  }
}

async function trackPreferredCategoryFromAuction(client, auctionId) {
  try {
    const auction = await resolveAuctionSummary(client, { auctionId });
    if (!auction) return;
    let categoryId = isUuid(auction.categoryId) ? auction.categoryId : null;
    if (!categoryId && isUuid(auction.productId)) {
      const productRes = await client.getProduct(auction.productId);
      categoryId =
        productRes.data?.categoryId ?? productRes.data?.category?.id ?? null;
    }
    if (isUuid(categoryId)) {
      state.preferredCategoryId = categoryId;
      if (!el.preferredCategoryInput.value.trim()) {
        el.preferredCategoryInput.value = categoryId;
      }
    }
  } catch {
    // Non-critical enrichment
  }
}

async function quickSendInteraction(auctionId, type) {
  el.eventAuctionId.value = auctionId;
  el.eventType.value = type;
  el.eventIdempotencyKey.value = createUuid();
  await submitInteractionEvent();
}

async function submitInteractionEvent() {
  if (!state.token || !state.principal) {
    showFeedback(el.eventFeedback, 'error', 'Vui lòng đăng nhập tài khoản USER trước.');
    return;
  }
  const client = getClient();
  const auctionId = el.eventAuctionId.value.trim();
  const type = el.eventType.value;
  const idempotencyKey = el.eventIdempotencyKey.value.trim() || createUuid();
  el.eventIdempotencyKey.value = idempotencyKey;

  try {
    const res = await client.sendInteractionEvent(state.token, {
      auctionId,
      type,
      idempotencyKey,
    });
    showFeedback(
      el.eventFeedback,
      'ok',
      `HTTP ${res.status} · eventId=${res.data?.eventId} · status=${res.data?.status} · key=${idempotencyKey}`,
    );
    void trackPreferredCategoryFromAuction(client, auctionId);
  } catch (error) {
    showFeedback(el.eventFeedback, 'error', formatError(error));
  }
}

async function loadAdminDashboard() {
  if (!state.token || !state.principal) {
    showFeedback(el.adminBanner, 'error', 'Vui lòng đăng nhập tài khoản ADMIN.');
    return;
  }
  hideFeedback(el.adminBanner);
  await Promise.all([
    loadFraudStats(),
    loadFraudCases(),
    loadFraudAlertNotifications(),
  ]);
}

async function loadFraudStats() {
  const client = getClient();
  try {
    const res = await client.getFraudStats(state.token);
    el.statPending.textContent = String(res.data?.pending ?? 0);
    el.statConfirmed.textContent = String(res.data?.confirmed ?? 0);
    el.statDismissed.textContent = String(res.data?.dismissed ?? 0);
  } catch (error) {
    el.statPending.textContent = '-';
    el.statConfirmed.textContent = '-';
    el.statDismissed.textContent = '-';
    showFeedback(el.adminBanner, 'error', formatError(error));
  }
}

function statusBadgeClass(status) {
  if (status === 'CONFIRMED') return 'badge badge-danger';
  if (status === 'DISMISSED') return 'badge badge-ok';
  if (status === 'PENDING') return 'badge badge-warn';
  return 'badge badge-muted';
}

async function loadFraudCases() {
  const client = getClient();
  const status = el.fraudStatusFilter.value || undefined;
  try {
    const res = await client.listFraudCases(state.token, {
      status,
      page: state.fraudPage,
      pageSize: state.fraudPageSize,
    });
    const items = res.data?.items || [];
    state.fraudTotal = res.data?.total ?? 0;

    el.fraudCaseTableBody.replaceChildren();
    if (items.length === 0) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 6;
      td.className = 'empty-state';
      td.textContent = 'Không có fraud case nào khớp bộ lọc.';
      tr.appendChild(td);
      el.fraudCaseTableBody.appendChild(tr);
    } else {
      for (const item of items) {
        const tr = document.createElement('tr');

        const tdId = document.createElement('td');
        tdId.className = 'mono';
        tdId.textContent = `${item.id.slice(0, 8)}…`;
        tdId.title = item.id;

        const tdStatus = document.createElement('td');
        const badge = document.createElement('span');
        badge.className = statusBadgeClass(item.status);
        badge.textContent = item.status;
        tdStatus.appendChild(badge);

        const tdScore = document.createElement('td');
        tdScore.textContent = Number(item.score).toFixed(3);

        const tdModel = document.createElement('td');
        tdModel.className = 'mono';
        tdModel.textContent = item.modelVersion;

        const tdCreated = document.createElement('td');
        tdCreated.textContent = formatIso(item.createdAt);

        const tdAction = document.createElement('td');
        const openBtn = document.createElement('button');
        openBtn.type = 'button';
        openBtn.className = 'btn btn-secondary btn-sm';
        openBtn.textContent = 'Chi tiết';
        openBtn.addEventListener('click', () => {
          void openFraudCaseDetail(item.id);
        });
        tdAction.appendChild(openBtn);

        tr.append(tdId, tdStatus, tdScore, tdModel, tdCreated, tdAction);
        el.fraudCaseTableBody.appendChild(tr);
      }
    }

    const totalPages = Math.max(1, Math.ceil(state.fraudTotal / state.fraudPageSize));
    el.fraudPageInfo.textContent = `Trang ${state.fraudPage} / ${totalPages} (Tổng ${state.fraudTotal})`;
    el.fraudPrevPageBtn.disabled = state.fraudPage <= 1;
    el.fraudNextPageBtn.disabled = state.fraudPage >= totalPages;
  } catch (error) {
    showFeedback(el.adminBanner, 'error', formatError(error));
  }
}

async function loadFraudAlertNotifications() {
  if (!state.token) return;
  const client = getClient();
  try {
    const res = await client.listNotifications(state.token, { page: 1, pageSize: 50 });
    const alerts = (res.data?.items || []).filter(
      (item) => item.type === 'FRAUD_ALERT',
    );
    el.fraudAlertList.replaceChildren();
    if (alerts.length === 0) {
      const empty = document.createElement('p');
      empty.className = 'empty-state';
      empty.textContent = 'Chưa có thông báo FRAUD_ALERT nào.';
      el.fraudAlertList.appendChild(empty);
      return;
    }
    for (const alert of alerts) {
      const card = document.createElement('div');
      card.className = 'rec-item';

      const top = document.createElement('div');
      top.className = 'rec-item-top';
      const title = document.createElement('strong');
      title.textContent = alert.title;
      const readBadge = document.createElement('span');
      readBadge.className = alert.isRead ? 'badge badge-muted' : 'badge badge-warn';
      readBadge.textContent = alert.isRead ? 'Đã đọc' : 'Chưa đọc';
      top.append(title, readBadge);

      const msg = document.createElement('p');
      msg.className = 'empty-state';
      msg.textContent = alert.message;

      const meta = document.createElement('div');
      meta.className = 'rec-meta';
      const caseId = alert.metadata?.caseId;
      meta.textContent = `caseId=${caseId || 'N/A'} · ${formatIso(alert.createdAt)}`;

      card.append(top, msg, meta);
      if (isUuid(caseId)) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-secondary btn-sm';
        btn.textContent = 'Mở case từ thông báo';
        btn.addEventListener('click', () => {
          void openFraudCaseDetail(caseId);
        });
        card.appendChild(btn);
      }
      el.fraudAlertList.appendChild(card);
    }
  } catch (error) {
    showFeedback(el.adminBanner, 'error', `Lỗi tải thông báo: ${formatError(error)}`);
  }
}

function renderCaseDetail(detail) {
  state.selectedCaseId = detail.id;
  el.caseDetailEmpty.hidden = true;
  el.caseDetailContent.hidden = false;

  el.caseDetailStatusBadge.textContent = detail.status;
  el.caseDetailStatusBadge.className = statusBadgeClass(detail.status);

  const pairs = [
    ['Case ID', detail.id],
    ['Auction ID', detail.auctionId],
    ['Bidder ID', detail.bidderId],
    ['Score', String(detail.score)],
    ['Stage', detail.stage],
    ['Mode', detail.mode ?? 'null'],
    ['Threshold', detail.threshold !== undefined && detail.threshold !== null ? String(detail.threshold) : 'null'],
    ['Model Version', detail.modelVersion],
    ['Created At', formatIso(detail.createdAt)],
    ['Reviewed By', detail.reviewedBy ?? 'null'],
    ['Reviewed At', detail.reviewedAt ? formatIso(detail.reviewedAt) : 'null'],
    ['Note', detail.note ?? 'null'],
  ];

  el.caseDetailMeta.replaceChildren();
  for (const [label, value] of pairs) {
    const dt = document.createElement('dt');
    dt.textContent = label;
    const dd = document.createElement('dd');
    dd.className = 'mono';
    dd.textContent = value;
    el.caseDetailMeta.append(dt, dd);
  }

  el.caseReasonsList.replaceChildren();
  const reasons = Array.isArray(detail.reasons) ? detail.reasons : [];
  if (reasons.length === 0) {
    const li = document.createElement('li');
    li.textContent = 'Không có lý do được ghi nhận';
    el.caseReasonsList.appendChild(li);
  } else {
    for (const reason of reasons) {
      const li = document.createElement('li');
      li.className = 'mono';
      li.textContent = reason;
      el.caseReasonsList.appendChild(li);
    }
  }

  el.caseFeaturesBody.replaceChildren();
  const features = detail.features || {};
  for (const [key, value] of Object.entries(features)) {
    const tr = document.createElement('tr');
    const tdKey = document.createElement('td');
    tdKey.className = 'mono';
    tdKey.textContent = key;
    const tdVal = document.createElement('td');
    tdVal.className = 'mono';
    tdVal.textContent = value === null || value === undefined ? 'null' : String(value);
    tr.append(tdKey, tdVal);
    el.caseFeaturesBody.appendChild(tr);
  }

  if (detail.status === 'CONFIRMED' || detail.status === 'DISMISSED') {
    el.reviewStatusSelect.value = detail.status;
  }
  el.reviewNoteInput.value = detail.note || '';
  el.reviewNoteCounter.textContent = `${el.reviewNoteInput.value.length} / 500 ký tự`;
}

async function openFraudCaseDetail(caseId) {
  if (!state.token) {
    showFeedback(el.adminBanner, 'error', 'Vui lòng đăng nhập tài khoản ADMIN.');
    return;
  }
  hideFeedback(el.reviewFeedback);
  const client = getClient();
  try {
    const res = await client.getFraudCaseDetail(state.token, caseId);
    renderCaseDetail(res.data);
  } catch (error) {
    showFeedback(el.adminBanner, 'error', formatError(error));
  }
}

async function submitFraudReview() {
  if (!state.token || !state.selectedCaseId) {
    return;
  }
  hideFeedback(el.reviewFeedback);
  const client = getClient();
  try {
    const res = await client.reviewFraudCase(state.token, state.selectedCaseId, {
      status: el.reviewStatusSelect.value,
      note: el.reviewNoteInput.value,
    });
    renderCaseDetail(res.data);
    showFeedback(
      el.reviewFeedback,
      'ok',
      `Đã cập nhật case ${res.data.id} sang ${res.data.status}.`,
    );
    await Promise.all([loadFraudStats(), loadFraudCases()]);
  } catch (error) {
    showFeedback(el.reviewFeedback, 'error', formatError(error));
  }
}

function init() {
  el.eventIdempotencyKey.value = createUuid();

  try {
    const savedGateway = globalThis.localStorage?.getItem(STORAGE_KEY_GATEWAY);
    if (savedGateway) {
      el.gatewayUrl.value = savedGateway;
    }
    const savedToken = globalThis.localStorage?.getItem(STORAGE_KEY_TOKEN);
    if (savedToken) {
      void authenticateWithToken(savedToken).catch(() => {
        clearSession();
      });
    }
  } catch {
    // Ignore storage errors
  }

  el.gatewayUrl.addEventListener('change', () => {
    try {
      globalThis.localStorage?.setItem(STORAGE_KEY_GATEWAY, el.gatewayUrl.value.trim());
    } catch {
      // Ignore
    }
  });

  el.loginForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    hideFeedback(el.authFeedback);
    const client = getClient();
    try {
      const loginRes = await client.login(
        el.loginEmail.value.trim(),
        el.loginPassword.value,
      );
      el.loginPassword.value = '';
      await authenticateWithToken(loginRes.data.accessToken);
    } catch (error) {
      showFeedback(el.authFeedback, 'error', formatError(error));
    }
  });

  el.tokenForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    hideFeedback(el.authFeedback);
    try {
      await authenticateWithToken(el.manualTokenInput.value);
      el.manualTokenInput.value = '';
    } catch (error) {
      showFeedback(el.authFeedback, 'error', formatError(error));
    }
  });

  el.logoutBtn.addEventListener('click', () => {
    clearSession();
    showFeedback(el.authFeedback, 'ok', 'Đã đăng xuất khỏi phiên demo.');
  });

  el.tabRecommendBtn.addEventListener('click', () => switchTab('recommend'));
  el.tabAdminBtn.addEventListener('click', () => switchTab('admin'));

  el.loadForMeBtn.addEventListener('click', () => {
    void handleLoadForMe();
  });

  el.refreshCatalogBtn.addEventListener('click', () => {
    void refreshOpenCatalog();
  });

  el.similarAuctionSelect.addEventListener('change', () => {
    if (el.similarAuctionSelect.value) {
      el.similarAuctionIdInput.value = el.similarAuctionSelect.value;
    }
  });

  el.similarForm.addEventListener('submit', (event) => {
    event.preventDefault();
    void handleLoadSimilar();
  });

  el.regenIdempKeyBtn.addEventListener('click', () => {
    el.eventIdempotencyKey.value = createUuid();
  });

  el.eventForm.addEventListener('submit', (event) => {
    event.preventDefault();
    void submitInteractionEvent();
  });

  el.refreshAdminBtn.addEventListener('click', () => {
    void loadAdminDashboard();
  });

  el.refreshNotifBtn.addEventListener('click', () => {
    void loadFraudAlertNotifications();
  });

  el.fraudStatusFilter.addEventListener('change', () => {
    state.fraudPage = 1;
    void loadFraudCases();
  });

  el.fraudPrevPageBtn.addEventListener('click', () => {
    if (state.fraudPage > 1) {
      state.fraudPage -= 1;
      void loadFraudCases();
    }
  });

  el.fraudNextPageBtn.addEventListener('click', () => {
    state.fraudPage += 1;
    void loadFraudCases();
  });

  el.reviewNoteInput.addEventListener('input', () => {
    el.reviewNoteCounter.textContent = `${el.reviewNoteInput.value.length} / 500 ký tự`;
  });

  el.reviewCaseForm.addEventListener('submit', (event) => {
    event.preventDefault();
    void submitFraudReview();
  });

  el.clearLogBtn.addEventListener('click', () => {
    state.logs = [];
    renderLogs();
  });

  void refreshOpenCatalog();
}

init();
