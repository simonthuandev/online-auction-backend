import { randomUUID, generateKeyPairSync } from 'node:crypto';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { JwtService } from '@nestjs/jwt';
import {
  document,
  validator,
  validateEvent,
} from '../libs/common/src/platform/contracts.js';
import {
  AccessTokens,
  constantEqual,
  requireServiceKey,
} from '../libs/common/src/platform/security.js';
import { resolveInternalServiceKey } from '../libs/common/src/platform/http.js';
import {
  InternalHttp,
  InternalResponseError,
} from '../libs/common/src/platform/internal-http.js';
import { RMQ_BINDINGS } from '../libs/common/src/constants/rmq.constant.js';
import {
  EventHandlers,
  Messaging,
} from '../libs/common/src/platform/messaging.js';
import type { Database } from '../libs/common/src/platform/database.js';
import type { RmqService } from '../libs/common/src/rmq/rmq.service.js';
import type { Realtime } from '../libs/common/src/platform/realtime.js';
import { afterEach, describe, it, expect, vi } from 'vitest';
const keys = generateKeyPairSync('rsa', {
  modulusLength: 2048,
  publicKeyEncoding: { type: 'spki', format: 'pem' },
  privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
});
import {
  services,
  gatewayServices,
  gateway,
  isImplementedRoute,
  isStubRoute,
} from '../scripts/platform/catalog.mjs';

const path = mkdtempSync(join(tmpdir(), 'auction-keys-'));
writeFileSync(join(path, 'public.pem'), keys.publicKey);
process.env.JWT_PUBLIC_KEY_PATH = join(path, 'public.pem');
process.env.JWT_ISSUER = 'online-auction';
process.env.JWT_AUDIENCE = 'online-auction-api';
const jwt = new JwtService();
const sign = (payload: object, expiresIn: number = 60) =>
  jwt.sign(payload, {
    privateKey: keys.privateKey,
    algorithm: 'RS256',
    issuer: process.env.JWT_ISSUER,
    audience: process.env.JWT_AUDIENCE,
    expiresIn,
  });
afterEach(() => vi.unstubAllGlobals());
describe('access-token trust boundary', () => {
  it('rejects forged identity headers and wrong roles', () => {
    const tokens = new AccessTokens();
    expect(() => tokens.authorize(undefined)).toThrow();
    const token = sign({ sub: randomUUID(), type: 'access', role: 'USER' });
    expect(() => tokens.authorize('Bearer ' + token, ['ADMIN'])).toThrow();
    expect(tokens.authorize('Bearer ' + token).role).toBe('USER');
  });
  it('rejects wrong token type, expired token and HMAC substitution', () => {
    const t = new AccessTokens();
    for (const token of [
      sign({ sub: randomUUID(), type: 'refresh', role: 'ADMIN' }),
      sign({ sub: randomUUID(), type: 'access', role: 'ADMIN' }, -1),
      jwt.sign(
        { sub: randomUUID(), role: 'ADMIN', type: 'access' },
        { secret: 'forged', algorithm: 'HS256' },
      ),
    ])
      expect(() => t.verify(token)).toThrow();
  });
  it('requires a configured matching internal credential', () => {
    expect(constantEqual('x', undefined)).toBe(false);
    expect(constantEqual(['secret'], 'secret')).toBe(false);
    expect(constantEqual('wrong', 'secret')).toBe(false);
    expect(constantEqual('secret', 'secret')).toBe(true);
  });
  it('isolates internal service keys per service including auth INTERNAL_NOTIFICATION_KEY', () => {
    const env = {
      INTERNAL_AUCTION_KEY: 'auction-key',
      INTERNAL_PAYMENT_KEY: 'payment-key',
      INTERNAL_NOTIFICATION_KEY: 'notification-key',
    } as unknown as NodeJS.ProcessEnv;

    expect(resolveInternalServiceKey('product', env)).toBe('auction-key');
    expect(resolveInternalServiceKey('order', env)).toBe('payment-key');
    expect(resolveInternalServiceKey('auth', env)).toBe('notification-key');
    expect(resolveInternalServiceKey('auction', env)).toBeUndefined();

    expect(() =>
      requireServiceKey('notification-key', resolveInternalServiceKey('auth', env)),
    ).not.toThrow();
    expect(() =>
      requireServiceKey('payment-key', resolveInternalServiceKey('auth', env)),
    ).toThrow();
    expect(() =>
      requireServiceKey('notification-key', resolveInternalServiceKey('order', env)),
    ).toThrow();
  });
});
describe('contracts', () => {
  it('validates payment event methods, money and unknown fields', () => {
    const id = randomUUID();
    const event = {
      eventId: id,
      eventName: 'payment.succeeded',
      schemaVersion: 1,
      occurredAt: new Date().toISOString(),
      producer: 'payment',
      aggregateId: id,
      aggregateVersion: 1,
      correlationId: id,
      payload: {
        paymentId: id,
        orderId: id,
        userId: id,
        amount: '100000',
        currency: 'VND',
        paymentMethod: 'COD',
        transactionId: id,
        paidAt: new Date().toISOString(),
      },
    };
    expect(() => validateEvent(event)).not.toThrow();
    expect(() =>
      validateEvent({
        ...event,
        payload: { ...event.payload, paymentMethod: 'VNPAY' },
      }),
    ).not.toThrow();
    expect(() =>
      validateEvent({
        ...event,
        payload: { ...event.payload, amount: 100000 },
      }),
    ).toThrow();
    expect(() => validateEvent({ ...event, invented: true })).toThrow();
  });
  it('accepts only COD and VNPAY when requesting payment', () => {
    const doc = document('payment');
    const schema =
      doc.paths['/api/payments'].post.requestBody!.content['application/json']
        .schema;
    const check = validator(schema, doc);
    const orderId = randomUUID();
    for (const paymentMethod of ['COD', 'VNPAY'])
      expect(check({ orderId, paymentMethod })).toBe(true);
    // These are invalid inputs, not additional supported payment methods.
    for (const paymentMethod of ['CASH', '', null])
      expect(check({ orderId, paymentMethod })).toBe(false);
  });
  it('accepts idToken or authorization code payloads for Google OAuth', () => {
    const doc = document('auth');
    const schema =
      doc.paths['/api/auth/google'].post.requestBody!.content['application/json']
        .schema;
    const check = validator(schema, doc);
    expect(check({ idToken: 'eyJhbGciOiJSUzI1NiJ9.payload.sig' })).toBe(true);
    expect(
      check({
        code: '4/0AcvDMr...',
        redirectUri: 'http://localhost:3000/auth/google/callback',
      }),
    ).toBe(true);
    expect(check({ code: '4/0AcvDMr...' })).toBe(true);
    expect(check({})).toBe(false);
    expect(
      check({ redirectUri: 'http://localhost:3000/auth/google/callback' }),
    ).toBe(false);
    expect(check({ idToken: 'valid', unknownField: true })).toBe(false);
  });
  it('accepts product or avatar upload purposes for Cloudinary signature', () => {
    const doc = document('product');
    const schema =
      doc.paths['/api/uploads/cloudinary-signature'].post.requestBody!.content[
        'application/json'
      ].schema;
    const check = validator(schema, doc);
    expect(check({ purpose: 'product' })).toBe(true);
    expect(check({ purpose: 'avatar' })).toBe(true);
    expect(check({})).toBe(false);
    expect(check({ purpose: 'invalid' })).toBe(false);
    expect(check({ purpose: 'product', extra: true })).toBe(false);
  });
  it('defines internal auth user contact and admin recipients routes and excludes internal routes from KrakenD', () => {
    const doc = document('auth');
    const op = doc.paths['/internal/auth/users/{id}/contact']?.get;
    expect(op).toBeDefined();
    expect(op?.['x-auth']).toBe('internal');
    expect(op?.['x-backend-path']).toBe('/internal/users/{id}/contact');
    expect(op?.['x-implementation']).toBe('implemented');

    const adminRecipientsOp =
      doc.paths['/internal/auth/notification/admin-recipients']?.get;
    expect(adminRecipientsOp).toBeDefined();
    expect(adminRecipientsOp?.['x-auth']).toBe('internal');
    expect(adminRecipientsOp?.['x-backend-path']).toBe(
      '/internal/auth/notification/admin-recipients',
    );
    expect(adminRecipientsOp?.['x-implementation']).toBe('implemented');

    const gw = gateway('docker', {});
    expect(
      gw.endpoints.some((ep) => ep.endpoint.startsWith('/internal/')),
    ).toBe(false);
  });
  it('includes FRAUD_ALERT in notification schema and binds fraud.flagged to queue.notification.events', () => {
    const notifDoc = document('notification');
    const notifTypeProp = (
      notifDoc.components.schemas.Notification as {
        properties: { type: { enum: string[] } };
      }
    ).properties.type;
    expect(notifTypeProp.enum).toContain('FRAUD_ALERT');

    const notifBinding = RMQ_BINDINGS.find((b) => b.service === 'notification');
    expect(notifBinding?.queue).toBe('queue.notification.events');
    expect(notifBinding?.bindings).toContainEqual([
      'ai_exchange',
      'fraud.flagged',
    ]);
  });
  it('gives each consumer its own fan-out queue', () => {
    const queues = RMQ_BINDINGS.filter((x) =>
      x.bindings.some(
        ([exchange, key]) =>
          exchange === 'auction_exchange' && key === 'auction.ended',
      ),
    ).map((x) => x.queue);
    expect(new Set(queues).size).toBe(3);
  });
  it('defines validation, security and placeholder responses for every operation', () => {
    for (const service of [
      'auth',
      'product',
      'auction',
      'order',
      'payment',
      'notification',
      'ai',
    ]) {
      const doc = document(service);
      for (const ops of Object.values(doc.paths))
        for (const op of Object.values(ops)) {
          expect(op['x-auth']).toMatch(/^(public|internal|bearer)$/);
          expect(op['x-implementation']).toMatch(
            /^(completed|planned|demo|implemented)$/,
          );
          expect(op.responses['501']).toBeDefined();
          if (op.requestBody)
            expect(() =>
              validator(
                op.requestBody!.content['application/json'].schema,
                doc,
              ),
            ).not.toThrow();
        }
    }
  });
  it('keeps six NestJS services while exposing AI routes on KrakenD gateway', () => {
    expect(services).toEqual([
      'auth',
      'product',
      'auction',
      'order',
      'payment',
      'notification',
    ]);
    expect(gatewayServices).toEqual([...services, 'ai']);

    const aiDoc = document('ai');
    const postEventSchema =
      aiDoc.paths['/api/events'].post.requestBody!.content['application/json']
        .schema;
    const checkEvent = validator(postEventSchema, aiDoc);
    expect(
      checkEvent({
        auctionId: randomUUID(),
        type: 'view',
        occurredAt: new Date().toISOString(),
      }),
    ).toBe(true);
    expect(
      checkEvent({
        auctionId: randomUUID(),
        type: 'bid',
        occurredAt: new Date().toISOString(),
      }),
    ).toBe(false);
    expect(
      checkEvent({
        auctionId: randomUUID(),
        type: 'watch',
        occurredAt: new Date().toISOString(),
        extra: true,
      }),
    ).toBe(false);

    const patchCaseSchema =
      aiDoc.paths['/api/admin/fraud/cases/{id}'].patch.requestBody!.content[
        'application/json'
      ].schema;
    const checkCase = validator(patchCaseSchema, aiDoc);
    expect(checkCase({ status: 'CONFIRMED', note: 'Verified shill pair' })).toBe(
      true,
    );
    expect(checkCase({ status: 'PENDING', note: 'Cannot revert' })).toBe(false);
    expect(checkCase({ status: 'DISMISSED', note: '' })).toBe(false);

    const gwDocker = gateway('docker', {});
    const aiEndpoints = gwDocker.endpoints.filter((ep) =>
      ep.backend[0].host.includes('http://ai-service:8000'),
    );
    expect(aiEndpoints).toHaveLength(8);
    expect(
      aiEndpoints.find((ep) => ep.endpoint === '/api/ai/health')?.extra_config,
    ).toBeUndefined();
    expect(
      aiEndpoints.find((ep) => ep.endpoint === '/api/ai/health')?.backend[0]
        .url_pattern,
    ).toBe('/readyz');
    for (const protectedPath of [
      '/api/events',
      '/api/recommendations/for-me',
      '/api/auctions/{id}/similar',
      '/api/admin/fraud/cases',
      '/api/admin/fraud/cases/stats',
      '/api/admin/fraud/cases/{id}',
    ]) {
      const matches = aiEndpoints.filter((ep) => ep.endpoint === protectedPath);
      expect(matches.length).toBeGreaterThan(0);
      for (const ep of matches) {
        expect(ep.extra_config?.['auth/validator']).toBeDefined();
      }
    }

    const statsIndex = gwDocker.endpoints.findIndex(
      (ep) => ep.method === 'GET' && ep.endpoint === '/api/admin/fraud/cases/stats',
    );
    const byIdIndex = gwDocker.endpoints.findIndex(
      (ep) => ep.method === 'GET' && ep.endpoint === '/api/admin/fraud/cases/{id}',
    );
    expect(statsIndex).toBeGreaterThan(-1);
    expect(byIdIndex).toBeGreaterThan(statsIndex);

    const gwHost = gateway('host', { AI_PORT: '18000' });
    const hostAiHealth = gwHost.endpoints.find(
      (ep) => ep.endpoint === '/api/ai/health',
    );
    expect(hostAiHealth?.backend[0].host).toEqual([
      'http://host.docker.internal:18000',
    ]);
  });
});
describe('internal HTTP failure policy', () => {
  it('retries transient failures once with the same body and correlation ID', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(new Response('', { status: 503 }))
      .mockResolvedValueOnce(Response.json({ ok: true }));
    vi.stubGlobal('fetch', fetch);
    expect(
      await new InternalHttp().request(
        'http://product/internal',
        'PUT',
        'key',
        'correlation',
        { auctionId: 'a' },
      ),
    ).toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[0][0]).toEqual(fetch.mock.calls[1][0]);
    expect(fetch.mock.calls[0][1].headers).toEqual(
      fetch.mock.calls[1][1].headers,
    );
    expect(fetch.mock.calls[0][1].body).toEqual(fetch.mock.calls[1][1].body);
  });
  it('does not retry business conflicts', async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response('conflict', { status: 409 }));
    vi.stubGlobal('fetch', fetch);
    await expect(
      new InternalHttp().request(
        'http://product/internal',
        'PUT',
        'key',
        'correlation',
        {},
      ),
    ).rejects.toBeInstanceOf(InternalResponseError);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
  it('calls auth internal user contact endpoint with INTERNAL_NOTIFICATION_KEY and correlationId', async () => {
    const originalAuthUrl = process.env.AUTH_SERVICE_URL;
    const originalNotifKey = process.env.INTERNAL_NOTIFICATION_KEY;
    process.env.AUTH_SERVICE_URL = 'http://auth-service:3001';
    process.env.INTERNAL_NOTIFICATION_KEY = 'notif-internal-secret';

    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        id: '10000000-0000-4000-8000-000000000003',
        email: 'bidder@simonthuan.dev',
        name: 'Bidder',
        isActive: true,
      }),
    );
    vi.stubGlobal('fetch', fetchMock);

    try {
      const contact = await new InternalHttp().userContact(
        '10000000-0000-4000-8000-000000000003',
        'corr-123',
      );
      expect(contact.email).toBe('bidder@simonthuan.dev');
      expect(fetchMock).toHaveBeenCalledWith(
        'http://auth-service:3001/internal/users/10000000-0000-4000-8000-000000000003/contact',
        expect.objectContaining({
          method: 'GET',
          headers: expect.objectContaining({
            'x-service-key': 'notif-internal-secret',
            'x-correlation-id': 'corr-123',
          }),
        }),
      );
    } finally {
      if (originalAuthUrl === undefined) delete process.env.AUTH_SERVICE_URL;
      else process.env.AUTH_SERVICE_URL = originalAuthUrl;
      if (originalNotifKey === undefined)
        delete process.env.INTERNAL_NOTIFICATION_KEY;
      else process.env.INTERNAL_NOTIFICATION_KEY = originalNotifKey;
    }
  });
  it('calls auth internal admin recipients endpoint with INTERNAL_NOTIFICATION_KEY and correlationId', async () => {
    const originalAuthUrl = process.env.AUTH_SERVICE_URL;
    const originalNotifKey = process.env.INTERNAL_NOTIFICATION_KEY;
    process.env.AUTH_SERVICE_URL = 'http://auth-service:3001';
    process.env.INTERNAL_NOTIFICATION_KEY = 'notif-internal-secret';

    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        userIds: ['10000000-0000-4000-8000-000000000001'],
      }),
    );
    vi.stubGlobal('fetch', fetchMock);

    try {
      const res = await new InternalHttp().adminNotificationRecipients('corr-456');
      expect(res.userIds).toEqual(['10000000-0000-4000-8000-000000000001']);
      expect(fetchMock).toHaveBeenCalledWith(
        'http://auth-service:3001/internal/auth/notification/admin-recipients',
        expect.objectContaining({
          method: 'GET',
          headers: expect.objectContaining({
            'x-service-key': 'notif-internal-secret',
            'x-correlation-id': 'corr-456',
          }),
        }),
      );
    } finally {
      if (originalAuthUrl === undefined) delete process.env.AUTH_SERVICE_URL;
      else process.env.AUTH_SERVICE_URL = originalAuthUrl;
      if (originalNotifKey === undefined)
        delete process.env.INTERNAL_NOTIFICATION_KEY;
      else process.env.INTERNAL_NOTIFICATION_KEY = originalNotifKey;
    }
  });
});

describe('Messaging prepare hook', () => {
  it('runs prepare before db.transaction, skips prepare on duplicate ProcessedEvent, and propagates prepare failures', async () => {
    const order: string[] = [];
    const handlers = new EventHandlers();
    const prepare = vi.fn(async () => {
      order.push('prepare');
      return ['admin-1'];
    });
    const effect = vi.fn(() => {
      order.push('effect');
    });
    const handler = vi.fn(async (_tx, _ev, prepared) => {
      order.push(`handler:${JSON.stringify(prepared)}`);
      return effect;
    });
    handlers.register('fraud.flagged', handler, { prepare });

    const mockTx = {
      query: vi.fn(async () => [{ eventId: 'ev-1' }]),
      execute: vi.fn(async () => 1),
    };
    const mockDb: Database = {
      query: vi.fn(async () => []),
      execute: vi.fn(async () => 1),
      transaction: vi.fn(async (fn) => {
        order.push('tx-start');
        const res = await fn(mockTx);
        order.push('tx-end');
        return res;
      }),
    };

    const messaging = new Messaging(
      mockDb,
      {} as RmqService,
      handlers,
      {} as Realtime,
    );

    const event = {
      eventId: randomUUID(),
      eventName: 'fraud.flagged',
      schemaVersion: 1,
      occurredAt: new Date().toISOString(),
      producer: 'ai',
      aggregateId: randomUUID(),
      aggregateVersion: 1,
      correlationId: randomUUID(),
      payload: {
        caseId: randomUUID(),
        auctionId: randomUUID(),
        bidderId: randomUUID(),
        score: 0.9,
        reasons: ['bid_interval'],
        modelVersion: 'rules-v1',
        flaggedAt: new Date().toISOString(),
      },
    } as const;

    await messaging.handle('queue.notification.events', event);
    expect(order).toEqual([
      'prepare',
      'tx-start',
      'handler:["admin-1"]',
      'tx-end',
      'effect',
    ]);

    // Replay: already in ProcessedEvent -> skip prepare and transaction
    vi.clearAllMocks();
    vi.mocked(mockDb.query).mockResolvedValueOnce([{ '?column?': 1 }]);
    await messaging.handle('queue.notification.events', event);
    expect(prepare).not.toHaveBeenCalled();
    expect(mockDb.transaction).not.toHaveBeenCalled();

    // Transient error in prepare -> do not open transaction or write ProcessedEvent
    vi.clearAllMocks();
    vi.mocked(mockDb.query).mockResolvedValueOnce([]);
    prepare.mockRejectedValueOnce(new Error('Auth down'));
    await expect(
      messaging.handle('queue.notification.events', event),
    ).rejects.toThrow('Auth down');
    expect(mockDb.transaction).not.toHaveBeenCalled();
  });
});

describe('route classification helper', () => {
  it('identifies completed and implemented routes as real handlers', () => {
    expect(isImplementedRoute({ 'x-implementation': 'completed' })).toBe(true);
    expect(isImplementedRoute({ 'x-implementation': 'implemented' })).toBe(true);
    expect(isStubRoute({ 'x-implementation': 'completed' })).toBe(false);
    expect(isStubRoute({ 'x-implementation': 'implemented' })).toBe(false);
  });
  it('identifies planned, demo, and missing as stubs', () => {
    expect(isImplementedRoute({ 'x-implementation': 'planned' })).toBe(false);
    expect(isImplementedRoute({ 'x-implementation': 'demo' })).toBe(false);
    expect(isImplementedRoute({})).toBe(false);
    expect(isStubRoute({ 'x-implementation': 'planned' })).toBe(true);
    expect(isStubRoute({ 'x-implementation': 'demo' })).toBe(true);
    expect(isStubRoute({})).toBe(true);
  });
});
