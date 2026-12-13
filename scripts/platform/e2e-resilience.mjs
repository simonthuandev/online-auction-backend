import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdirSync, writeFileSync } from 'node:fs';
import amqp from 'amqplib';
import pg from 'pg';
import { loadEnv, services } from './env.mjs';

loadEnv();

const project = process.env.PLATFORM_TEST_PROJECT;
if (
  !project ||
  !/^[a-z0-9-]*(verify|test)[a-z0-9-]*$/.test(project) ||
  !process.env.PLATFORM_ENV_FILE
) {
  throw new Error(
    'Requires an explicitly isolated PLATFORM_TEST_PROJECT containing verify/test and PLATFORM_ENV_FILE. Never run against a personal database.',
  );
}

const compose = [
  'compose',
  '--env-file',
  process.env.PLATFORM_ENV_FILE,
  '-p',
  project,
];

function docker(args) {
  const result = spawnSync('docker', args, {
    stdio: ['ignore', 'pipe', 'pipe'],
    encoding: 'utf8',
  });
  if (result.status !== 0) {
    throw new Error(result.stderr || result.stdout || `docker ${args.join(' ')} failed`);
  }
  return result.stdout.trim();
}

const gatewayBase = `http://127.0.0.1:${process.env.API_GATEWAY_PORT || 8080}`;
const direct = (s) =>
  `http://127.0.0.1:${process.env[s.toUpperCase() + '_PORT']}`;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function until(fn, label, timeoutMs = 60000) {
  const deadline = Date.now() + timeoutMs;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const value = await fn();
      if (value) return value;
    } catch (err) {
      lastError = err;
    }
    await sleep(300);
  }
  throw new Error(
    `Timed out waiting for ${label}${lastError ? `: ${lastError.message}` : ''}`,
  );
}

async function request(url, method = 'GET', body, headers = {}) {
  const response = await fetch(url, {
    method,
    headers: { 'content-type': 'application/json', ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(8000),
  });
  const text = await response.text();
  let data = text;
  try {
    data = JSON.parse(text);
  } catch {
    // Non-JSON error/text preserved
  }
  return { status: response.status, data };
}

const checks = [];
async function step(name, fn) {
  const start = Date.now();
  await fn();
  const durationMs = Date.now() - start;
  checks.push({ name, status: 'PASS', durationMs });
  console.log(`PASS [${durationMs}ms] ${name}`);
}

let amqpConnection;
let amqpChannel;
let auctionPool;
let paymentPool;

try {
  await step('verify PLATFORM_DEMO_ENABLED=false and services ready', async () => {
    assert.equal(
      process.env.PLATFORM_DEMO_ENABLED,
      'false',
      'Resilience E2E requires PLATFORM_DEMO_ENABLED=false',
    );
    for (const s of services) {
      await until(async () => {
        const res = await request(`${direct(s)}/health/ready`);
        return res.status === 200;
      }, `${s} health`);
    }
    const probeRes = await request(
      `${direct('auction')}/_platform/probes/${randomUUID()}`,
      'GET',
      undefined,
      { 'x-service-key': process.env.PLATFORM_ADMIN_KEY },
    );
    assert.equal(
      probeRes.status,
      404,
      `Demo probe endpoint must be disabled (404), got ${probeRes.status}`,
    );
  });

  const password = process.env.SEED_PASSWORD;
  assert(password, 'SEED_PASSWORD must be configured');

  const actors = {};
  await step('login seeded accounts via KrakenD', async () => {
    for (const [key, email] of [
      ['admin', 'admin@auction.test'],
      ['seller', 'seller@auction.test'],
      ['bidder1', 'bidder@auction.test'],
    ]) {
      const res = await request(`${gatewayBase}/api/auth/login`, 'POST', {
        email,
        password,
      });
      assert.equal(res.status, 200, `${email} login failed`);
      const headers = { Authorization: `Bearer ${res.data.accessToken}` };
      const meRes = await request(
        `${gatewayBase}/api/auth/me`,
        'GET',
        undefined,
        headers,
      );
      assert.equal(meRes.status, 200);
      actors[key] = { user: meRes.data, headers };
    }
  });

  const runTag = randomUUID().slice(0, 8);
  let productId;
  let auctionId;

  await step('prepare READY product for resilience flow', async () => {
    const catRes = await request(
      `${gatewayBase}/api/categories`,
      'POST',
      { name: `Resilience Cat ${runTag}`, description: 'Resilience E2E' },
      actors.admin.headers,
    );
    assert.equal(catRes.status, 201, JSON.stringify(catRes.data));

    const prodRes = await request(
      `${gatewayBase}/api/products`,
      'POST',
      {
        categoryId: catRes.data.id,
        title: `Resilience Watch ${runTag}`,
        description: 'Real-business resilience verification product',
        condition: 'NEW',
      },
      actors.seller.headers,
    );
    assert.equal(prodRes.status, 201, JSON.stringify(prodRes.data));
    productId = prodRes.data.id;

    const patchRes = await request(
      `${gatewayBase}/api/products/${productId}`,
      'PATCH',
      {
        images: [
          {
            url: `https://cdn.example.test/${runTag}/watch.jpg`,
            isPrimary: true,
          },
        ],
        status: 'READY',
      },
      actors.seller.headers,
    );
    assert.equal(patchRes.status, 200, JSON.stringify(patchRes.data));
  });

  await step('HTTP Idempotency replay & 409 conflict on auction create and bid', async () => {
    const aucKey = randomUUID();
    const startTime = new Date(Date.now() + 3000).toISOString();
    const endTime = new Date(Date.now() + 20000).toISOString();
    const aucBody = {
      productId,
      startingPrice: '100000',
      bidIncrement: '10000',
      startTime,
      endTime,
    };

    const create1 = await request(
      `${gatewayBase}/api/auctions`,
      'POST',
      aucBody,
      { ...actors.seller.headers, 'Idempotency-Key': aucKey },
    );
    assert.equal(create1.status, 202, JSON.stringify(create1.data));
    auctionId = create1.data.id;

    const createReplay = await request(
      `${gatewayBase}/api/auctions`,
      'POST',
      aucBody,
      { ...actors.seller.headers, 'Idempotency-Key': aucKey },
    );
    assert.equal(createReplay.status, 202, JSON.stringify(createReplay.data));
    assert.equal(createReplay.data.id, auctionId);

    const createConflict = await request(
      `${gatewayBase}/api/auctions`,
      'POST',
      { ...aucBody, startingPrice: '200000' },
      { ...actors.seller.headers, 'Idempotency-Key': aucKey },
    );
    assert.equal(
      createConflict.status,
      409,
      JSON.stringify(createConflict.data),
    );

    await until(async () => {
      const res = await request(`${gatewayBase}/api/auctions/${auctionId}`);
      return res.status === 200 && res.data.status === 'ACTIVE';
    }, 'auction ACTIVE');

    const bidKey = randomUUID();
    const bid1 = await request(
      `${gatewayBase}/api/auctions/${auctionId}/bids`,
      'POST',
      { amount: '100000' },
      { ...actors.bidder1.headers, 'Idempotency-Key': bidKey },
    );
    assert.equal(bid1.status, 201, JSON.stringify(bid1.data));

    const aucBeforeReplay = await request(
      `${gatewayBase}/api/auctions/${auctionId}`,
    );
    const bidReplay = await request(
      `${gatewayBase}/api/auctions/${auctionId}/bids`,
      'POST',
      { amount: '100000' },
      { ...actors.bidder1.headers, 'Idempotency-Key': bidKey },
    );
    assert.equal(bidReplay.status, 201, JSON.stringify(bidReplay.data));
    assert.equal(bidReplay.data.id, bid1.data.id);

    const aucAfterReplay = await request(
      `${gatewayBase}/api/auctions/${auctionId}`,
    );
    assert.equal(aucAfterReplay.data.version, aucBeforeReplay.data.version);

    const bidConflict = await request(
      `${gatewayBase}/api/auctions/${auctionId}/bids`,
      'POST',
      { amount: '120000' },
      { ...actors.bidder1.headers, 'Idempotency-Key': bidKey },
    );
    assert.equal(bidConflict.status, 409, JSON.stringify(bidConflict.data));
  });

  let orderId;
  await step('consumer outage: stop order-service -> auction ends -> restart order-service creates exact 1 Order', async () => {
    docker([...compose, 'stop', 'order-service']);
    try {
      await until(async () => {
        const res = await request(`${gatewayBase}/api/auctions/${auctionId}`);
        return res.status === 200 && res.data.status === 'ENDED';
      }, 'auction ENDED while order-service stopped');

      await until(async () => {
        const res = await request(`${gatewayBase}/api/products/${productId}`);
        return res.status === 200 && res.data.status === 'SOLD';
      }, 'product SOLD while order-service stopped');
    } finally {
      docker([...compose, 'start', 'order-service']);
    }

    await until(async () => {
      const res = await request(`${direct('order')}/health/ready`);
      return res.status === 200;
    }, 'order-service recovered');

    const createdOrder = await until(async () => {
      const res = await request(
        `${gatewayBase}/api/orders?page=1&pageSize=20&status=PENDING_PAYMENT`,
        'GET',
        undefined,
        actors.bidder1.headers,
      );
      if (res.status !== 200) return false;
      const matches = (res.data.items || []).filter(
        (item) => item.auctionId === auctionId,
      );
      assert(matches.length <= 1, 'Duplicate order detected');
      return matches[0] || false;
    }, 'order-service caught up from queue');
    orderId = createdOrder.id;
  });

  let paymentId;
  await step('payment idempotency replay & broker outage during COD confirm -> outbox recovery', async () => {
    const payKey = randomUUID();
    const payBody = { orderId, paymentMethod: 'COD' };
    const pay1 = await request(
      `${gatewayBase}/api/payments`,
      'POST',
      payBody,
      { ...actors.bidder1.headers, 'Idempotency-Key': payKey },
    );
    assert.equal(pay1.status, 201, JSON.stringify(pay1.data));
    paymentId = pay1.data.id;

    const payReplay = await request(
      `${gatewayBase}/api/payments`,
      'POST',
      payBody,
      { ...actors.bidder1.headers, 'Idempotency-Key': payKey },
    );
    assert.equal(payReplay.status, 201, JSON.stringify(payReplay.data));
    assert.equal(payReplay.data.id, paymentId);

    docker([...compose, 'stop', 'rabbitmq']);
    try {
      await until(async () => {
        const h = await request(`${direct('payment')}/health/ready`);
        return h.data?.status === 'degraded';
      }, 'payment health degraded when rabbitmq stopped');

      const confirmRes = await request(
        `${gatewayBase}/api/payments/${paymentId}/cod/confirm`,
        'POST',
        {},
        actors.admin.headers,
      );
      assert.equal(confirmRes.status, 200, JSON.stringify(confirmRes.data));
      assert.equal(confirmRes.data.status, 'SUCCESS');
    } finally {
      docker([...compose, 'start', 'rabbitmq']);
    }

    await until(async () => {
      const res = await request(
        `${gatewayBase}/api/orders/${orderId}`,
        'GET',
        undefined,
        actors.bidder1.headers,
      );
      return res.status === 200 && res.data.status === 'PAID';
    }, 'order becomes PAID after RabbitMQ recovery');

    await until(async () => {
      const res = await request(
        `${gatewayBase}/api/notifications?page=1&pageSize=20`,
        'GET',
        undefined,
        actors.bidder1.headers,
      );
      if (res.status !== 200) return false;
      return (res.data.items || []).some(
        (n) =>
          n.type === 'PAYMENT_SUCCESS' && n.metadata?.orderId === orderId,
      );
    }, 'winner has PAYMENT_SUCCESS notification after broker recovery');
  });

  await step('real event replay dedupe & stale auction.started protection + poison DLQ test', async () => {
    auctionPool = new pg.Pool({
      connectionString: process.env.AUCTION_DATABASE_URL,
      max: 2,
    });
    paymentPool = new pg.Pool({
      connectionString: process.env.PAYMENT_DATABASE_URL,
      max: 2,
    });

    const aucOutbox = await auctionPool.query(
      'SELECT "routingKey", envelope FROM "OutboxEvent" WHERE "aggregateId" = $1 ORDER BY "aggregateVersion" ASC',
      [auctionId],
    );
    const payOutbox = await paymentPool.query(
      'SELECT "routingKey", envelope FROM "OutboxEvent" WHERE "aggregateId" = $1 ORDER BY "aggregateVersion" ASC',
      [paymentId],
    );

    const startedEvent = aucOutbox.rows.find(
      (r) => r.routingKey === 'auction.started',
    )?.envelope;
    const endedEvent = aucOutbox.rows.find(
      (r) => r.routingKey === 'auction.ended',
    )?.envelope;
    const paidEvent = payOutbox.rows.find(
      (r) => r.routingKey === 'payment.succeeded',
    )?.envelope;

    assert(startedEvent && endedEvent && paidEvent, 'Real outbox events must exist');

    const notifBefore = await request(
      `${gatewayBase}/api/notifications?page=1&pageSize=100`,
      'GET',
      undefined,
      actors.bidder1.headers,
    );
    const ordersBefore = await request(
      `${gatewayBase}/api/orders?page=1&pageSize=100`,
      'GET',
      undefined,
      actors.bidder1.headers,
    );

    amqpConnection = await amqp.connect(process.env.RABBITMQ_URL);
    amqpChannel = await amqpConnection.createConfirmChannel();

    // 1. Replay exact auction.ended and payment.succeeded (ProcessedEvent dedupe)
    for (const [queue, envelope] of [
      ['queue.order.events', endedEvent],
      ['queue.order.events', paidEvent],
      ['queue.notification.events', endedEvent],
      ['queue.notification.events', paidEvent],
    ]) {
      amqpChannel.sendToQueue(queue, Buffer.from(JSON.stringify(envelope)), {
        persistent: true,
        contentType: 'application/json',
      });
    }

    // 2. Stale auction.started (new eventId, old aggregateVersion=1) -> Product must stay SOLD
    const staleStarted = { ...startedEvent, eventId: randomUUID() };
    amqpChannel.sendToQueue(
      'queue.product.auction-events',
      Buffer.from(JSON.stringify(staleStarted)),
      { persistent: true, contentType: 'application/json' },
    );

    // 3. Poison payment.succeeded (mismatched amount -> PermanentMessageError -> DLQ)
    const poisonEventId = randomUUID();
    const poisonEvent = {
      ...paidEvent,
      eventId: poisonEventId,
      payload: {
        ...paidEvent.payload,
        amount: '999999999',
      },
    };
    amqpChannel.sendToQueue(
      'queue.order.events',
      Buffer.from(JSON.stringify(poisonEvent)),
      { persistent: true, contentType: 'application/json' },
    );
    await amqpChannel.waitForConfirms();

    // Wait for poison event to land in queue.order.events.dlq and clean up only that test message
    const held = [];
    let poisonMatch;
    try {
      await until(async () => {
        let msg;
        while ((msg = await amqpChannel.get('queue.order.events.dlq', { noAck: false }))) {
          let parsed;
          try {
            parsed = JSON.parse(msg.content.toString('utf8'));
          } catch {
            // Non-JSON DLQ entry
          }
          if (parsed?.eventId === poisonEventId) {
            poisonMatch = msg;
            return true;
          }
          held.push(msg);
        }
        return false;
      }, 'poison message reaches queue.order.events.dlq');
      amqpChannel.ack(poisonMatch);
    } finally {
      for (const m of held) {
        amqpChannel.nack(m, false, true);
      }
    }

    await sleep(1000);
    const prodAfter = await request(`${gatewayBase}/api/products/${productId}`);
    assert.equal(prodAfter.data.status, 'SOLD', 'Stale started event must not revert SOLD');

    const notifAfter = await request(
      `${gatewayBase}/api/notifications?page=1&pageSize=100`,
      'GET',
      undefined,
      actors.bidder1.headers,
    );
    const ordersAfter = await request(
      `${gatewayBase}/api/orders?page=1&pageSize=100`,
      'GET',
      undefined,
      actors.bidder1.headers,
    );

    assert.equal(
      notifAfter.data.total,
      notifBefore.data.total,
      'Replayed events must not duplicate notifications',
    );
    assert.equal(
      ordersAfter.data.total,
      ordersBefore.data.total,
      'Replayed events must not duplicate orders',
    );
  });
} finally {
  await amqpChannel?.close().catch(() => {});
  await amqpConnection?.close().catch(() => {});
  await auctionPool?.end().catch(() => {});
  await paymentPool?.end().catch(() => {});
  try {
    docker([...compose, 'start', 'rabbitmq', 'order-service']);
  } catch {
    // Best-effort restore
  }
  mkdirSync('.local', { recursive: true });
  writeFileSync(
    '.local/e2e-resilience-report.json',
    JSON.stringify(
      {
        at: new Date().toISOString(),
        project,
        demoEnabled: process.env.PLATFORM_DEMO_ENABLED,
        checks,
      },
      null,
      2,
    ) + '\n',
  );
}

console.log(`Completed ${checks.length} real-business resilience checks cleanly.`);
