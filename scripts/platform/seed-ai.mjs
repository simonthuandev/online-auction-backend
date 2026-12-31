import amqp from 'amqplib';
import pg from 'pg';
import { dbUrl, loadEnv } from './env.mjs';

const { Client } = pg;

const AI_UUID_PREFIX = 'a1000000-0000-4000-8000-00000000';
const aiId = (suffix) => `${AI_UUID_PREFIX}${String(suffix).padStart(4, '0')}`;

const PREF_AUCTION_IDS = [aiId('0011'), aiId('0012'), aiId('0013'), aiId('0014')];
const SHILL_HISTORY_AUCTION_IDS = [
  aiId('0101'),
  aiId('0102'),
  aiId('0103'),
  aiId('0104'),
  aiId('0105'),
];
const TARGET_SHILL_AUCTION_ID = aiId('0201');
const TARGET_ENDED_EVENT_ID = aiId('0901');
const TARGET_CORRELATION_ID = aiId('0902');
const ALL_AI_AUCTION_IDS = [
  ...PREF_AUCTION_IDS,
  ...SHILL_HISTORY_AUCTION_IDS,
  TARGET_SHILL_AUCTION_ID,
];

function printHelp() {
  console.log(`Usage: node scripts/platform/seed-ai.mjs [options]

Adds additive AI demo data (hybrid recommendation interactions + live shill-bidding
scenario scored by Random Forest & SHAP) on top of existing db:seed:demo accounts.

Options:
  --clean       Remove only records created by db:seed:ai (keeps db:seed:demo intact)
  --help, -h    Show this help message
`);
}

function getAiDbUrl() {
  const raw = process.env.AI_DATABASE_URL || '';
  if (!raw) {
    throw new Error('AI_DATABASE_URL is missing. Run npm run setup:dev or check .env.');
  }
  return raw.replace(/^postgresql\+psycopg:\/\//, 'postgresql://');
}

function getRabbitUrl() {
  if (process.env.RABBITMQ_URL) return process.env.RABBITMQ_URL;
  const user = encodeURIComponent(process.env.RABBITMQ_USER || 'auction');
  const pass = encodeURIComponent(process.env.RABBITMQ_PASSWORD || '');
  const host = process.env.RABBITMQ_HOST || 'localhost';
  const port = process.env.RABBITMQ_PORT || '5672';
  return `amqp://${user}:${pass}@${host}:${port}`;
}

async function withClients(fn) {
  const auth = new Client({ connectionString: dbUrl('auth') });
  const product = new Client({ connectionString: dbUrl('product') });
  const auction = new Client({ connectionString: dbUrl('auction') });
  const notification = new Client({ connectionString: dbUrl('notification') });
  const ai = new Client({ connectionString: getAiDbUrl() });

  await Promise.all([
    auth.connect(),
    product.connect(),
    auction.connect(),
    notification.connect(),
    ai.connect(),
  ]);

  try {
    return await fn({ auth, product, auction, notification, ai });
  } finally {
    await Promise.allSettled([
      auth.end(),
      product.end(),
      auction.end(),
      notification.end(),
      ai.end(),
    ]);
  }
}

async function cleanAiSeed({ auction, notification, ai }) {
  console.log('\n=== AuctionHub AI Seed [--clean] ===');

  const caseRes = await ai.query(
    `SELECT id FROM "FraudCase" WHERE "auctionId" = $1`,
    [TARGET_SHILL_AUCTION_ID],
  );
  const caseIds = caseRes.rows.map((r) => r.id);

  if (caseIds.length > 0) {
    const delNotif = await notification.query(
      `DELETE FROM "Notification"
       WHERE type = 'FRAUD_ALERT'
         AND metadata->>'caseId' = ANY($1::text[])`,
      [caseIds],
    );
    console.log(`Removed FRAUD_ALERT notifications : ${delNotif.rowCount}`);

    await ai.query(
      `DELETE FROM "OutboxEvent" WHERE "aggregateId" = ANY($1::uuid[])`,
      [caseIds],
    );
  }

  await ai.query(
    `DELETE FROM "FraudCase" WHERE "auctionId" = ANY($1::uuid[])`,
    [ALL_AI_AUCTION_IDS],
  );
  await ai.query(
    `DELETE FROM "FraudScore" WHERE "auctionId" = ANY($1::uuid[])`,
    [ALL_AI_AUCTION_IDS],
  );
  await ai.query(
    `DELETE FROM "ProcessedEvent" WHERE "eventId" = $1::uuid`,
    [TARGET_ENDED_EVENT_ID],
  );
  const delInt = await ai.query(
    `DELETE FROM "Interaction"
     WHERE "eventId"::text LIKE $1
        OR "auctionId" = ANY($2::uuid[])`,
    [`${AI_UUID_PREFIX}%`, ALL_AI_AUCTION_IDS],
  );
  const delBidProj = await ai.query(
    `DELETE FROM "BidProjection"
     WHERE "bidId"::text LIKE $1
        OR "auctionId" = ANY($2::uuid[])`,
    [`${AI_UUID_PREFIX}%`, ALL_AI_AUCTION_IDS],
  );
  const delAucProj = await ai.query(
    `DELETE FROM "AuctionProjection" WHERE "auctionId" = ANY($1::uuid[])`,
    [ALL_AI_AUCTION_IDS],
  );

  const delBids = await auction.query(
    `DELETE FROM "Bid" WHERE id LIKE $1 OR "auctionId" = $2`,
    [`${AI_UUID_PREFIX}%`, TARGET_SHILL_AUCTION_ID],
  );
  const delAuc = await auction.query(
    `DELETE FROM "Auction" WHERE id = $1`,
    [TARGET_SHILL_AUCTION_ID],
  );

  console.log(`Removed AI interactions         : ${delInt.rowCount}`);
  console.log(`Removed AI BidProjection rows   : ${delBidProj.rowCount}`);
  console.log(`Removed AI AuctionProjection    : ${delAucProj.rowCount}`);
  console.log(`Removed auction_db shill bids   : ${delBids.rowCount}`);
  console.log(`Removed auction_db shill auc    : ${delAuc.rowCount}`);
  console.log('AI demo seed cleaned cleanly (db:seed:demo data untouched).\n');
}

async function publishAuctionEndedEvent(payload, occurredAtIso) {
  const conn = await amqp.connect(getRabbitUrl());
  try {
    const ch = await conn.createConfirmChannel();
    const envelope = {
      eventId: TARGET_ENDED_EVENT_ID,
      eventName: 'auction.ended',
      schemaVersion: 1,
      occurredAt: occurredAtIso,
      producer: 'auction',
      aggregateId: TARGET_SHILL_AUCTION_ID,
      aggregateVersion: 9,
      correlationId: TARGET_CORRELATION_ID,
      payload,
    };
    ch.sendToQueue(
      'queue.ai.events',
      Buffer.from(JSON.stringify(envelope), 'utf8'),
      {
        persistent: true,
        contentType: 'application/json',
      },
    );
    await ch.waitForConfirms();
    await ch.close();
  } finally {
    await conn.close();
  }
}

async function pollUntil(fn, { timeoutMs, intervalMs = 500 }) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const value = await fn();
    if (value) return value;
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  return null;
}

async function runSeed({ auth, product, auction, notification, ai }) {
  console.log('\n=== AuctionHub AI Seed [seed] ===');

  // 1. Pre-flight check required demo accounts
  const userRows = await auth.query(
    `SELECT id, email, role, name
     FROM "User"
     WHERE email = ANY($1::text[])`,
    [
      [
        'admin@auction.test',
        'seller@auction.test',
        'bidder@auction.test',
        'bidder2@auction.test',
      ],
    ],
  );
  const byEmail = new Map(userRows.rows.map((u) => [u.email, u]));
  for (const email of [
    'admin@auction.test',
    'seller@auction.test',
    'bidder@auction.test',
    'bidder2@auction.test',
  ]) {
    if (!byEmail.has(email)) {
      throw new Error(
        `Missing required account "${email}". Please run "npm run db:seed:demo" first.`,
      );
    }
  }
  const admin = byEmail.get('admin@auction.test');
  const seller = byEmail.get('seller@auction.test');
  const bidder1 = byEmail.get('bidder@auction.test');
  const bidder2 = byEmail.get('bidder2@auction.test');

  // 2. Load open demo auctions & products (format UTC naive timestamps explicitly to avoid host TZ shift)
  const openRes = await auction.query(
    `SELECT id, "productId", "sellerId", "categoryId", status,
            to_char("startTime", 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "startTime",
            to_char("endTime", 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "endTime",
            "startingPrice", "currentPrice",
            "bidIncrement", currency, version, "productTitle", "productThumbnail"
     FROM "Auction"
     WHERE status IN ('PENDING', 'ACTIVE')
     ORDER BY "startTime" ASC, id ASC`,
  );
  if (openRes.rows.length === 0) {
    throw new Error(
      'No open (PENDING/ACTIVE) auctions found. Please run "npm run db:seed:demo" first so recommendations have active candidates.',
    );
  }

  // Upsert open demo auctions into ai_db AuctionProjection immediately
  for (const row of openRes.rows) {
    await ai.query(
      `INSERT INTO "AuctionProjection" (
         "auctionId", "productId", "sellerId", "categoryId", status,
         "startTime", "endTime", "startingPrice", "currentPrice",
         "bidIncrement", currency, "lastAggregateVersion", "needsEnrichment",
         "createdAt", "updatedAt"
       ) VALUES ($1,$2,$3,$4,$5,$6::timestamptz,$7::timestamptz,$8,$9,$10,$11,$12,$13,now(),now())
       ON CONFLICT ("auctionId") DO UPDATE SET
         status = EXCLUDED.status,
         "categoryId" = COALESCE(EXCLUDED."categoryId", "AuctionProjection"."categoryId"),
         "startTime" = EXCLUDED."startTime",
         "endTime" = EXCLUDED."endTime",
         "startingPrice" = EXCLUDED."startingPrice",
         "currentPrice" = EXCLUDED."currentPrice",
         "bidIncrement" = EXCLUDED."bidIncrement",
         "lastAggregateVersion" = GREATEST("AuctionProjection"."lastAggregateVersion", EXCLUDED."lastAggregateVersion"),
         "updatedAt" = now()`,
      [
        row.id,
        row.productId,
        row.sellerId,
        row.categoryId,
        row.status,
        row.startTime,
        row.endTime,
        row.startingPrice,
        row.currentPrice,
        row.bidIncrement,
        row.currency || 'VND',
        row.version,
        row.categoryId === null,
      ],
    );
  }
  console.log(`Synced open AuctionProjections  : ${openRes.rows.length}`);

  // Load products + primary thumbnail
  const prodRes = await product.query(
    `SELECT p.id, p.title, p."categoryId", p."sellerId", p.status,
            (SELECT pi.url FROM "ProductImage" pi
             WHERE pi."productId" = p.id
             ORDER BY pi."isPrimary" DESC, pi."createdAt" ASC
             LIMIT 1) AS thumbnail
     FROM "Product" p
     ORDER BY p.status DESC, p.title ASC`,
  );
  if (prodRes.rows.length === 0) {
    throw new Error('No products found in product_db. Run "npm run db:seed:demo" first.');
  }

  // Group open auctions by categoryId to craft distinct user taste profiles
  const openCategories = [];
  const openByCategory = new Map();
  for (const row of openRes.rows) {
    if (!row.categoryId) continue;
    if (!openByCategory.has(row.categoryId)) {
      openByCategory.set(row.categoryId, []);
      openCategories.push(row.categoryId);
    }
    openByCategory.get(row.categoryId).push(row);
  }

  const pickCategory = (idx) =>
    openCategories.length > 0 ? openCategories[idx % openCategories.length] : null;
  const pickProductForCategory = (catId, fallbackIdx) => {
    const match = prodRes.rows.find((p) => p.categoryId === catId);
    return match || prodRes.rows[fallbackIdx % prodRes.rows.length];
  };

  // 3. Part 1 — Seed Recommendation Personalization (4 past ENDED preference auctions + Interactions)
  const now = new Date();
  const daysAgo = (d, hoursOffset = 0) =>
    new Date(now.getTime() - (d * 24 + hoursOffset) * 3600 * 1000);

  const prefPlans = [
    { id: PREF_AUCTION_IDS[0], catId: pickCategory(0), buyer: bidder1, startDays: 5, durH: 4, price: '12000000' },
    { id: PREF_AUCTION_IDS[1], catId: pickCategory(1), buyer: bidder1, startDays: 3, durH: 4, price: '18000000' },
    { id: PREF_AUCTION_IDS[2], catId: pickCategory(2), buyer: bidder2, startDays: 4, durH: 4, price: '65000000' },
    { id: PREF_AUCTION_IDS[3], catId: pickCategory(3), buyer: bidder2, startDays: 2, durH: 4, price: '95000000' },
  ];

  for (let i = 0; i < prefPlans.length; i += 1) {
    const p = prefPlans[i];
    const prod = pickProductForCategory(p.catId, i);
    const startT = daysAgo(p.startDays, 4);
    const endT = new Date(startT.getTime() + p.durH * 3600 * 1000);

    await ai.query(
      `INSERT INTO "AuctionProjection" (
         "auctionId", "productId", "sellerId", "categoryId", status,
         "startTime", "endTime", "startingPrice", "currentPrice",
         "bidIncrement", currency, "leadingBidderId", "winnerId", "finalPrice",
         "endedAt", "lastAggregateVersion", "needsEnrichment", "createdAt", "updatedAt"
       ) VALUES ($1,$2,$3,$4,'ENDED',$5,$6,$7,$7,500000,'VND',$8,$8,$7,$6,10,false,now(),now())
       ON CONFLICT ("auctionId") DO NOTHING`,
      [
        p.id,
        prod.id,
        prod.sellerId,
        prod.categoryId || p.catId,
        startT,
        endT,
        p.price,
        p.buyer.id,
      ],
    );

    const interactions = [
      { eid: aiId(`03${i}1`), uid: p.buyer.id, type: 'view', at: new Date(startT.getTime() + 10 * 60_000), src: 'api' },
      { eid: aiId(`03${i}2`), uid: p.buyer.id, type: 'watch', at: new Date(startT.getTime() + 20 * 60_000), src: 'api' },
      { eid: aiId(`03${i}3`), uid: p.buyer.id, type: 'bid', at: new Date(startT.getTime() + 60 * 60_000), src: 'broker' },
      { eid: aiId(`03${i}4`), uid: p.buyer.id, type: 'won', at: endT, src: 'broker' },
    ];
    for (const it of interactions) {
      await ai.query(
        `INSERT INTO "Interaction" ("eventId", "userId", "auctionId", type, "occurredAt", source)
         VALUES ($1,$2,$3,$4,$5,$6)
         ON CONFLICT DO NOTHING`,
        [it.eid, it.uid, p.id, it.type, it.at, it.src],
      );
    }
  }

  // Add subtle cross-user view signals so collaborative filtering has shared overlap
  await ai.query(
    `INSERT INTO "Interaction" ("eventId", "userId", "auctionId", type, "occurredAt", source)
     VALUES ($1,$2,$3,'view',$4,'api'), ($5,$6,$7,'view',$8,'api')
     ON CONFLICT DO NOTHING`,
    [
      aiId('0391'), bidder1.id, PREF_AUCTION_IDS[2], daysAgo(1, 2),
      aiId('0392'), bidder2.id, PREF_AUCTION_IDS[0], daysAgo(1, 1),
    ],
  );
  console.log(`Seeded preference history       : 4 past ENDED auctions + 18 interactions`);

  // 4. Part 2 — Shill Bidding History (5 ENDED auctions in ai_db) + Target ENDED auction
  const sellerProd =
    prodRes.rows.find((p) => p.sellerId === seller.id) || prodRes.rows[0];
  const shillCategory = sellerProd.categoryId;

  for (let idx = 0; idx < SHILL_HISTORY_AUCTION_IDS.length; idx += 1) {
    const hId = SHILL_HISTORY_AUCTION_IDS[idx];
    const hStart = daysAgo(10 - idx * 1.5, 6);
    const hEnd = new Date(hStart.getTime() + 4 * 3600 * 1000);
    await ai.query(
      `INSERT INTO "AuctionProjection" (
         "auctionId", "productId", "sellerId", "categoryId", status,
         "startTime", "endTime", "startingPrice", "currentPrice",
         "bidIncrement", currency, "leadingBidderId", "winnerId", "finalPrice",
         "endedAt", "lastAggregateVersion", "needsEnrichment", "createdAt", "updatedAt"
       ) VALUES ($1,$2,$3,$4,'ENDED',$5,$6,5000000,6200000,200000,'VND',$7,$7,6200000,$6,6,false,now(),now())
       ON CONFLICT ("auctionId") DO NOTHING`,
      [hId, sellerProd.id, seller.id, shillCategory, hStart, hEnd, bidder1.id],
    );

    const hBids = [
      { bidder: bidder2.id, pct: 0.05, amount: 5200000, v: 1 },
      { bidder: bidder1.id, pct: 0.20, amount: 5400000, v: 2 },
      { bidder: bidder2.id, pct: 0.40, amount: 5600000, v: 3 },
      { bidder: bidder2.id, pct: 0.65, amount: 5800000, v: 4 },
      { bidder: bidder1.id, pct: 0.90, amount: 6200000, v: 5 },
    ];
    for (const b of hBids) {
      const bidId = aiId(`04${idx}${b.v}`);
      const occurredAt = new Date(hStart.getTime() + b.pct * 4 * 3600 * 1000);
      await ai.query(
        `INSERT INTO "BidProjection" ("bidId", "auctionId", "bidderId", amount, "occurredAt", "aggregateVersion", "createdAt")
         VALUES ($1,$2,$3,$4,$5,$6,$5)
         ON CONFLICT ("bidId") DO NOTHING`,
        [bidId, hId, b.bidder, b.amount, occurredAt, b.v],
      );
    }
  }
  console.log(`Seeded shill history            : 5 ENDED auctions (bidder2 tendency=1.0, winning=0.0)`);

  // Target shill auction (real row in auction_db so UI "Mở phòng đấu giá" works!)
  const tStart = new Date(now.getTime() - 4 * 3600 * 1000);
  const tEnd = new Date(now.getTime() - 5 * 60 * 1000);
  const targetBids = [
    { id: aiId('0501'), bidder: bidder2.id, pct: 0.05, amount: '5200000', v: 1 },
    { id: aiId('0502'), bidder: bidder1.id, pct: 0.15, amount: '5400000', v: 2 },
    { id: aiId('0503'), bidder: bidder2.id, pct: 0.25, amount: '5600000', v: 3 },
    { id: aiId('0504'), bidder: bidder2.id, pct: 0.45, amount: '5800000', v: 4 },
    { id: aiId('0505'), bidder: bidder1.id, pct: 0.55, amount: '6000000', v: 5 },
    { id: aiId('0506'), bidder: bidder2.id, pct: 0.65, amount: '6200000', v: 6 },
    { id: aiId('0507'), bidder: bidder2.id, pct: 0.80, amount: '6400000', v: 7 },
    { id: aiId('0508'), bidder: bidder1.id, pct: 0.95, amount: '6600000', v: 8 },
  ];

  // Insert ENDED target auction in auction_db (store UTC explicitly in timestamp without time zone)
  await auction.query(
    `INSERT INTO "Auction" (
       id, "productId", "sellerId", "categoryId", "productTitle", "productThumbnail",
       "startingPrice", "currentPrice", "bidIncrement", currency,
       "startTime", "endTime", status, "leadingBidderId", "winnerId", "finalPrice",
       version, "initializationRequest", "createdAt", "updatedAt"
     ) VALUES ($1,$2,$3,$4,$5,$6,5000000,6600000,200000,'VND',($7::timestamptz AT TIME ZONE 'UTC'),($8::timestamptz AT TIME ZONE 'UTC'),'ENDED',$9,$9,6600000,9,'{"seededBy":"seed-ai"}'::jsonb,($7::timestamptz AT TIME ZONE 'UTC'),($8::timestamptz AT TIME ZONE 'UTC'))
     ON CONFLICT (id) DO NOTHING`,
    [
      TARGET_SHILL_AUCTION_ID,
      sellerProd.id,
      seller.id,
      shillCategory,
      sellerProd.title,
      sellerProd.thumbnail || null,
      tStart.toISOString(),
      tEnd.toISOString(),
      bidder1.id,
    ],
  );
  for (const b of targetBids) {
    const at = new Date(tStart.getTime() + b.pct * (tEnd.getTime() - tStart.getTime()));
    await auction.query(
      `INSERT INTO "Bid" (id, "auctionId", "bidderId", amount, "createdAt")
       VALUES ($1,$2,$3,$4,($5::timestamptz AT TIME ZONE 'UTC'))
       ON CONFLICT (id) DO NOTHING`,
      [b.id, TARGET_SHILL_AUCTION_ID, b.bidder, b.amount, at.toISOString()],
    );
  }

  // Check if FraudCase already exists (idempotent rerun)
  const existingCase = await ai.query(
    `SELECT id, status, score, reasons, "modelVersion"
     FROM "FraudCase"
     WHERE "auctionId" = $1 AND "bidderId" = $2`,
    [TARGET_SHILL_AUCTION_ID, bidder2.id],
  );

  if (existingCase.rows.length > 0) {
    const c = existingCase.rows[0];
    console.log(
      `Target FraudCase already exists : ${c.id} (status=${c.status}, score=${c.score}, model=${c.modelVersion})`,
    );
    console.log('Re-run complete (idempotent).\n');
    return;
  }

  // Prepare ACTIVE projection in ai_db at version 8, then trigger REAL auction.ended scoring!
  await ai.query(
    `INSERT INTO "AuctionProjection" (
       "auctionId", "productId", "sellerId", "categoryId", status,
       "startTime", "endTime", "startingPrice", "currentPrice",
       "bidIncrement", currency, "leadingBidderId",
       "lastAggregateVersion", "needsEnrichment", "createdAt", "updatedAt"
     ) VALUES ($1,$2,$3,$4,'ACTIVE',$5,$6,5000000,6600000,200000,'VND',$7,8,false,now(),now())
     ON CONFLICT ("auctionId") DO NOTHING`,
    [TARGET_SHILL_AUCTION_ID, sellerProd.id, seller.id, shillCategory, tStart, tEnd, bidder1.id],
  );
  for (const b of targetBids) {
    const at = new Date(tStart.getTime() + b.pct * (tEnd.getTime() - tStart.getTime()));
    await ai.query(
      `INSERT INTO "BidProjection" ("bidId", "auctionId", "bidderId", amount, "occurredAt", "aggregateVersion", "createdAt")
       VALUES ($1,$2,$3,$4,$5,$6,$5)
       ON CONFLICT ("bidId") DO NOTHING`,
      [b.id, TARGET_SHILL_AUCTION_ID, b.bidder, b.amount, at, b.v],
    );
  }

  const endedAtIso = tEnd.toISOString();
  await publishAuctionEndedEvent(
    {
      auctionId: TARGET_SHILL_AUCTION_ID,
      productId: sellerProd.id,
      productTitle: sellerProd.title,
      productThumbnail: sellerProd.thumbnail || null,
      sellerId: seller.id,
      winnerId: bidder1.id,
      finalPrice: '6600000',
      currency: 'VND',
      endedAt: endedAtIso,
    },
    endedAtIso,
  );
  console.log(`Published auction.ended event   : ${TARGET_ENDED_EVENT_ID} -> queue.ai.events`);

  // Poll FraudCase created by live ai-service Random Forest scorer
  const fraudCase = await pollUntil(
    async () => {
      const r = await ai.query(
        `SELECT id, status, score, reasons, "modelVersion"
         FROM "FraudCase"
         WHERE "auctionId" = $1 AND "bidderId" = $2`,
        [TARGET_SHILL_AUCTION_ID, bidder2.id],
      );
      return r.rows[0] || null;
    },
    { timeoutMs: 15_000, intervalMs: 500 },
  );

  if (!fraudCase) {
    const scoreRes = await ai.query(
      `SELECT "bidderId", score, flagged, mode, "modelVersion", reasons
       FROM "FraudScore"
       WHERE "auctionId" = $1 AND stage = 'post_auction'`,
      [TARGET_SHILL_AUCTION_ID],
    );
    console.warn('WARNING: FraudCase not created within 15s. Post-auction scores:', scoreRes.rows);
    process.exitCode = 1;
    return;
  }

  console.log(
    `FraudCase created (LIVE RF)     : ${fraudCase.id} | status=${fraudCase.status} | score=${fraudCase.score} | model=${fraudCase.modelVersion}`,
  );
  console.log(`SHAP/Rule reasons               : ${JSON.stringify(fraudCase.reasons)}`);

  // Poll FRAUD_ALERT notification delivered to Admin
  const notif = await pollUntil(
    async () => {
      const r = await notification.query(
        `SELECT id, type, title, metadata
         FROM "Notification"
         WHERE "userId" = $1 AND type = 'FRAUD_ALERT' AND metadata->>'caseId' = $2`,
        [admin.id, fraudCase.id],
      );
      return r.rows[0] || null;
    },
    { timeoutMs: 10_000, intervalMs: 500 },
  );

  if (notif) {
    console.log(`FRAUD_ALERT delivered to Admin  : ${notif.id} (${notif.title})`);
  } else {
    console.warn('WARNING: FRAUD_ALERT notification did not arrive within 10s (check relay/notification-service).');
  }
  console.log('\nAI demo seed completed successfully!\n');
}

async function main() {
  const args = process.argv.slice(2);
  if (args.includes('--help') || args.includes('-h')) {
    printHelp();
    return;
  }
  const clean = args.includes('--clean');
  loadEnv();
  await withClients((clients) => (clean ? cleanAiSeed(clients) : runSeed(clients)));
}

main().catch((err) => {
  console.error('\n[db:seed:ai ERROR]', err.message || err);
  process.exit(1);
});
