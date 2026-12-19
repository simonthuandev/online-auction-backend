import assert from 'node:assert/strict';
import { createHmac, randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { mkdirSync, writeFileSync } from 'node:fs';
import { io } from 'socket.io-client';
import amqp from 'amqplib';
import { loadEnv, services } from './env.mjs';

loadEnv();

const gatewayBase = `http://localhost:${process.env.API_GATEWAY_PORT || 8080}`;
const direct = (s) =>
  `http://localhost:${process.env[s.toUpperCase() + '_PORT']}`;

const dlqQueues = [
  'queue.product.auction-events.dlq',
  'queue.order.events.dlq',
  'queue.notification.events.dlq',
];

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function until(fn, label, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const value = await fn();
      if (value) return value;
    } catch (err) {
      lastError = err;
    }
    await sleep(250);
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
    // Non-JSON response preserved as text
  }
  return { status: response.status, data, headers: response.headers };
}

async function connectSocket(namespaceUrl, auth) {
  const socket = io(namespaceUrl, {
    transports: ['websocket'],
    auth,
    reconnection: false,
  });
  await Promise.race([
    once(socket, 'connect'),
    once(socket, 'connect_error').then(([err]) => Promise.reject(err)),
    sleep(6000).then(() => {
      throw new Error(`Socket connect timeout for ${namespaceUrl}`);
    }),
  ]);
  return socket;
}

const report = [];
async function step(name, fn) {
  const start = Date.now();
  await fn();
  const durationMs = Date.now() - start;
  report.push({ name, status: 'PASS', durationMs });
  console.log(`PASS [${durationMs}ms] ${name}`);
}

const sockets = [];
let amqpConnection;
let amqpChannel;

try {
  await step('services and gateway health ready', async () => {
    for (const s of services) {
      await until(async () => {
        const res = await request(`${direct(s)}/health/ready`);
        return res.status === 200;
      }, `${s} health`);
      await until(async () => {
        const res = await request(`${gatewayBase}/api/${s}/health`);
        return res.status === 200;
      }, `gateway ${s} health`);
    }
  });

  const initialDlqCounts = new Map();
  await step('snapshot initial RabbitMQ DLQ counts', async () => {
    amqpConnection = await amqp.connect(process.env.RABBITMQ_URL);
    amqpChannel = await amqpConnection.createChannel();
    for (const queue of dlqQueues) {
      const info = await amqpChannel.checkQueue(queue);
      initialDlqCounts.set(queue, info.messageCount);
    }
  });

  const password = process.env.SEED_PASSWORD;
  assert(password, 'SEED_PASSWORD must be configured in env');

  const actors = {};
  await step('login seeded admin, seller, bidder, bidder2 via KrakenD', async () => {
    for (const [key, email] of [
      ['admin', 'admin@auction.test'],
      ['seller', 'seller@auction.test'],
      ['bidder1', 'bidder@auction.test'],
      ['bidder2', 'bidder2@auction.test'],
    ]) {
      const res = await request(`${gatewayBase}/api/auth/login`, 'POST', {
        email,
        password,
      });
      assert.equal(res.status, 200, `${email} login failed: ${JSON.stringify(res.data)}`);
      const headers = { Authorization: `Bearer ${res.data.accessToken}` };
      const meRes = await request(
        `${gatewayBase}/api/auth/me`,
        'GET',
        undefined,
        headers,
      );
      assert.equal(meRes.status, 200, `${email} /me failed: ${JSON.stringify(meRes.data)}`);
      actors[key] = {
        email,
        user: meRes.data,
        token: res.data.accessToken,
        headers,
      };
    }
  });

  const auctionGuestMessages = [];
  const auctionBidderMessages = [];
  const notifEvents = {
    seller: [],
    bidder1: [],
    bidder2: [],
  };
  let guestAuctionSocket;
  let bidderAuctionSocket;

  await step('connect guest/auth /auctions and auth /notifications sockets', async () => {
    guestAuctionSocket = await connectSocket(`${direct('auction')}/auctions`);
    sockets.push(guestAuctionSocket);
    guestAuctionSocket.onAny((name, payload) =>
      auctionGuestMessages.push({ name, payload }),
    );

    bidderAuctionSocket = await connectSocket(`${direct('auction')}/auctions`, {
      token: actors.bidder1.token,
    });
    sockets.push(bidderAuctionSocket);
    bidderAuctionSocket.onAny((name, payload) =>
      auctionBidderMessages.push({ name, payload }),
    );

    const invalidAuctionSocket = io(`${direct('auction')}/auctions`, {
      transports: ['websocket'],
      auth: { token: 'invalid-token' },
      reconnection: false,
    });
    sockets.push(invalidAuctionSocket);
    await once(invalidAuctionSocket, 'connect_error');
    assert.equal(invalidAuctionSocket.connected, false);

    for (const key of ['seller', 'bidder1', 'bidder2']) {
      const sock = await connectSocket(
        `${direct('notification')}/notifications`,
        { token: actors[key].token },
      );
      sockets.push(sock);
      sock.on('notification:new', (payload) => notifEvents[key].push(payload));
    }
  });

  const runTag = randomUUID().slice(0, 8);
  let categoryId;
  let productId;
  let auctionId;

  await step('admin creates category and seller creates/readies product', async () => {
    const catRes = await request(
      `${gatewayBase}/api/categories`,
      'POST',
      { name: `E2E Category ${runTag}`, description: 'Golden E2E category' },
      actors.admin.headers,
    );
    assert.equal(catRes.status, 201, JSON.stringify(catRes.data));
    categoryId = catRes.data.id;

    const createProdRes = await request(
      `${gatewayBase}/api/products`,
      'POST',
      {
        categoryId,
        title: `E2E Leica M6 ${runTag}`,
        description: 'Film rangefinder camera for E2E verification',
        condition: 'LIKE_NEW',
      },
      actors.seller.headers,
    );
    assert.equal(createProdRes.status, 201, JSON.stringify(createProdRes.data));
    assert.equal(createProdRes.data.status, 'DRAFT');
    productId = createProdRes.data.id;

    const readyRes = await request(
      `${gatewayBase}/api/products/${productId}`,
      'PATCH',
      {
        images: [
          {
            url: `https://cdn.example.test/${runTag}/leica-m6.jpg`,
            isPrimary: true,
          },
        ],
        status: 'READY',
      },
      actors.seller.headers,
    );
    assert.equal(readyRes.status, 200, JSON.stringify(readyRes.data));
    assert.equal(readyRes.data.status, 'READY');
  });

  await step('seller creates auction (202 + idempotency replay) and transitions PENDING -> ACTIVE', async () => {
    const idempKey = randomUUID();
    const startTime = new Date(Date.now() + 4000).toISOString();
    const endTime = new Date(Date.now() + 20000).toISOString();
    const body = {
      productId,
      startingPrice: '100000',
      bidIncrement: '10000',
      startTime,
      endTime,
    };

    const createAucRes = await request(
      `${gatewayBase}/api/auctions`,
      'POST',
      body,
      { ...actors.seller.headers, 'Idempotency-Key': idempKey },
    );
    assert.equal(createAucRes.status, 202, JSON.stringify(createAucRes.data));
    auctionId = createAucRes.data.id;
    assert.equal(createAucRes.data.status, 'INITIALIZING');

    const replayRes = await request(
      `${gatewayBase}/api/auctions`,
      'POST',
      body,
      { ...actors.seller.headers, 'Idempotency-Key': idempKey },
    );
    assert.equal(replayRes.status, 202, JSON.stringify(replayRes.data));
    assert.equal(replayRes.data.id, auctionId);

    const guestAck = await guestAuctionSocket
      .timeout(4000)
      .emitWithAck('auction:subscribe', { auctionId });
    assert.equal(guestAck.ok, true);

    const bidderAck = await bidderAuctionSocket
      .timeout(4000)
      .emitWithAck('auction:subscribe', { auctionId });
    assert.equal(bidderAck.ok, true);

    await until(async () => {
      const res = await request(`${gatewayBase}/api/auctions/${auctionId}`);
      return res.status === 200 && res.data.status === 'ACTIVE' ? res.data : false;
    }, 'auction becomes ACTIVE');

    await until(
      () =>
        auctionGuestMessages.some(
          (m) =>
            m.name === 'auction:status_changed' &&
            m.payload?.auctionId === auctionId &&
            m.payload?.status === 'ACTIVE',
        ),
      'guest socket receives ACTIVE status',
    );
  });

  await step('bidder1 places bid and bidder2 outbids with socket & OUTBID notification', async () => {
    const bid1Res = await request(
      `${gatewayBase}/api/auctions/${auctionId}/bids`,
      'POST',
      { amount: '100000' },
      { ...actors.bidder1.headers, 'Idempotency-Key': randomUUID() },
    );
    assert.equal(bid1Res.status, 201, JSON.stringify(bid1Res.data));
    assert.equal(bid1Res.data.amount, '100000');

    await until(
      () =>
        auctionGuestMessages.some(
          (m) =>
            m.name === 'auction:bid_updated' &&
            m.payload?.currentPrice === '100000' &&
            m.payload?.newBidderId === actors.bidder1.user.id,
        ),
      'guest socket receives bid1 update',
    );

    const bid2Res = await request(
      `${gatewayBase}/api/auctions/${auctionId}/bids`,
      'POST',
      { amount: '110000' },
      { ...actors.bidder2.headers, 'Idempotency-Key': randomUUID() },
    );
    assert.equal(bid2Res.status, 201, JSON.stringify(bid2Res.data));
    assert.equal(bid2Res.data.amount, '110000');

    await until(
      () =>
        auctionBidderMessages.some(
          (m) =>
            m.name === 'auction:bid_updated' &&
            m.payload?.currentPrice === '110000' &&
            m.payload?.newBidderId === actors.bidder2.user.id,
        ),
      'bidder1 socket receives bid2 update',
    );

    await until(
      () =>
        notifEvents.bidder1.some(
          (n) =>
            n.type === 'OUTBID' &&
            n.metadata?.auctionId === auctionId,
        ),
      'bidder1 receives OUTBID realtime notification',
    );
  });

  let orderId;
  await step('auction ends -> product SOLD, single order PENDING_PAYMENT, AUCTION_WON & AUCTION_ENDED notifications', async () => {
    const endedAuction = await until(async () => {
      const res = await request(`${gatewayBase}/api/auctions/${auctionId}`);
      return res.status === 200 && res.data.status === 'ENDED' ? res.data : false;
    }, 'auction becomes ENDED');

    assert.equal(endedAuction.winnerId, actors.bidder2.user.id);
    assert.equal(endedAuction.finalPrice, '110000');

    await until(async () => {
      const res = await request(`${gatewayBase}/api/products/${productId}`);
      return res.status === 200 && res.data.status === 'SOLD';
    }, 'product becomes SOLD');

    const winnerOrder = await until(async () => {
      const res = await request(
        `${gatewayBase}/api/orders?page=1&pageSize=20&status=PENDING_PAYMENT`,
        'GET',
        undefined,
        actors.bidder2.headers,
      );
      if (res.status !== 200) return false;
      const matches = (res.data.items || []).filter(
        (item) => item.auctionId === auctionId,
      );
      assert(matches.length <= 1, `Duplicate orders created for ${auctionId}`);
      return matches[0] || false;
    }, 'order created for winner');

    orderId = winnerOrder.id;
    assert.equal(winnerOrder.totalAmount, '110000');
    assert.equal(winnerOrder.buyerId, actors.bidder2.user.id);
    assert.equal(winnerOrder.status, 'PENDING_PAYMENT');

    await until(
      () =>
        notifEvents.bidder2.some(
          (n) =>
            n.type === 'AUCTION_WON' && n.metadata?.auctionId === auctionId,
        ) &&
        notifEvents.seller.some(
          (n) =>
            n.type === 'AUCTION_ENDED' && n.metadata?.auctionId === auctionId,
        ),
      'AUCTION_WON & AUCTION_ENDED notifications',
    );
  });

  let paymentId;
  await step('winner creates COD payment -> admin confirms COD -> order PAID & PAYMENT_SUCCESS notification', async () => {
    const createPayRes = await request(
      `${gatewayBase}/api/payments`,
      'POST',
      { orderId, paymentMethod: 'COD' },
      { ...actors.bidder2.headers, 'Idempotency-Key': randomUUID() },
    );
    assert.equal(createPayRes.status, 201, JSON.stringify(createPayRes.data));
    assert.equal(createPayRes.data.status, 'PENDING');
    assert.equal(createPayRes.data.amount, '110000');
    paymentId = createPayRes.data.id;

    const confirmRes = await request(
      `${gatewayBase}/api/payments/${paymentId}/cod/confirm`,
      'POST',
      {},
      actors.admin.headers,
    );
    assert.equal(confirmRes.status, 200, JSON.stringify(confirmRes.data));
    assert.equal(confirmRes.data.status, 'SUCCESS');

    const paidOrder = await until(async () => {
      const res = await request(
        `${gatewayBase}/api/orders/${orderId}`,
        'GET',
        undefined,
        actors.bidder2.headers,
      );
      return res.status === 200 && res.data.status === 'PAID' ? res.data : false;
    }, 'order becomes PAID');
    const payLookupRes = await request(
      `${gatewayBase}/api/payments/order/${orderId}`,
      'GET',
      undefined,
      actors.bidder2.headers,
    );
    assert.equal(payLookupRes.status, 200, JSON.stringify(payLookupRes.data));
    assert.equal(payLookupRes.data.status, 'SUCCESS');
    assert.equal(paidOrder.status, 'PAID');

    await until(
      () =>
        notifEvents.bidder2.some(
          (n) =>
            n.type === 'PAYMENT_SUCCESS' &&
            n.metadata?.orderId === orderId,
        ),
      'winner receives PAYMENT_SUCCESS notification',
    );
  });

  await step('verify VNPay IPN & Return handlers are registered (not 501)', async () => {
    const tmnCode = (process.env.VNPAY_TMN_CODE || '').trim();
    const hashSecret = (process.env.VNPAY_HASH_SECRET || '').trim();

    if (tmnCode && hashSecret) {
      const sampleParams = {
        vnp_Amount: '10000000',
        vnp_PayDate: '20261111173000',
        vnp_ResponseCode: '00',
        vnp_TmnCode: tmnCode,
        vnp_TransactionNo: '14000001',
        vnp_TransactionStatus: '00',
        vnp_TxnRef: 'nonexistentref123456',
      };
      const signData = Object.keys(sampleParams)
        .sort()
        .map((k) => `${k}=${encodeURIComponent(sampleParams[k]).replace(/%20/g, '+')}`)
        .join('&');
      const secureHash = createHmac('sha512', hashSecret)
        .update(Buffer.from(signData, 'utf8'))
        .digest('hex');

      const okReturn = await request(
        `${gatewayBase}/api/payments/vnpay/return?${signData}&vnp_SecureHash=${secureHash}`,
      );
      assert.equal(okReturn.status, 200, JSON.stringify(okReturn.data));
      assert.equal(okReturn.data.RspCode, '00');

      const badReturn = await request(
        `${gatewayBase}/api/payments/vnpay/return?${signData}&vnp_SecureHash=${'0'.repeat(128)}`,
      );
      assert.equal(badReturn.status, 200, JSON.stringify(badReturn.data));
      assert.equal(badReturn.data.RspCode, '97');

      const unknownIpn = await request(
        `${gatewayBase}/api/payments/vnpay/ipn?${signData}&vnp_SecureHash=${secureHash}`,
      );
      assert.equal(unknownIpn.status, 200, JSON.stringify(unknownIpn.data));
      assert.equal(unknownIpn.data.RspCode, '01');
    } else {
      const retRes = await request(
        `${gatewayBase}/api/payments/vnpay/return?vnp_TxnRef=check`,
      );
      assert.equal(retRes.status, 200, JSON.stringify(retRes.data));
      assert.equal(retRes.data.RspCode, '99');

      const ipnRes = await request(
        `${gatewayBase}/api/payments/vnpay/ipn?vnp_TxnRef=check`,
      );
      assert.equal(ipnRes.status, 200, JSON.stringify(ipnRes.data));
      assert.equal(ipnRes.data.RspCode, '99');
    }
  });

  await step('verify 0 new messages in RabbitMQ DLQs', async () => {
    for (const queue of dlqQueues) {
      const info = await amqpChannel.checkQueue(queue);
      assert.equal(
        info.messageCount,
        initialDlqCounts.get(queue),
        `Unexpected DLQ message in ${queue}`,
      );
    }
  });
} finally {
  for (const sock of sockets) sock.close();
  await amqpChannel?.close().catch(() => {});
  await amqpConnection?.close().catch(() => {});
  mkdirSync('.local', { recursive: true });
  writeFileSync(
    '.local/e2e-report.json',
    JSON.stringify(
      {
        at: new Date().toISOString(),
        scope: 'INT-01 Golden Business E2E through KrakenD, RMQ Outbox, Redis, Socket.IO',
        steps: report,
      },
      null,
      2,
    ) + '\n',
  );
}

console.log(`Completed ${report.length} golden E2E steps cleanly.`);
