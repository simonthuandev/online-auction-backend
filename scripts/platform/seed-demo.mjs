import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import bcrypt from 'bcryptjs';
import pg from 'pg';
import { loadEnv } from './env.mjs';
import {
  DEFAULT_SEED_DATA_PATH,
  buildAuctionSchedule,
  parseAndValidateSeedData,
  readSeedJsonFile,
} from './seed-lib.mjs';

function printHelp() {
  console.log(`Usage: node scripts/platform/seed-demo.mjs [options]

Options:
  --file <path>   Path to seed JSON file (default: scripts/platform/seed-data.json)
  --dry-run       Validate JSON and print planned summary without touching databases
  --reschedule    Update startTime/endTime of still-PENDING seeded auctions relative to now
  --clean         Remove only seeded demo auctions/products/categories (keeps users & E2E data)
  --force         With --clean, also delete seeded auctions that already have bids/non-PENDING status
  --help, -h      Show this help message
`);
}

function parseCliArgs(argv) {
  const opts = {
    file: DEFAULT_SEED_DATA_PATH,
    dryRun: false,
    reschedule: false,
    clean: false,
    force: false,
    help: false,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--help' || arg === '-h') {
      opts.help = true;
    } else if (arg === '--dry-run') {
      opts.dryRun = true;
    } else if (arg === '--reschedule') {
      opts.reschedule = true;
    } else if (arg === '--clean') {
      opts.clean = true;
    } else if (arg === '--force') {
      opts.force = true;
    } else if (arg === '--file') {
      const next = argv[i + 1];
      if (!next || next.startsWith('--')) {
        throw new Error('--file requires a file path argument');
      }
      opts.file = resolve(process.cwd(), next);
      i += 1;
    } else {
      throw new Error(`Unknown option: ${arg} (use --help for usage)`);
    }
  }
  return opts;
}

function formatVnd(amountStr) {
  return `${BigInt(amountStr).toLocaleString('en-US')} VND`;
}

function printSummary(seedData, scheduledAuctions, baseUtcDate, modeLabel) {
  const { summary, users } = seedData;
  console.log(`\n=== AuctionHub Demo Seed [${modeLabel}] ===`);
  console.log(`Reference UTC time : ${baseUtcDate.toISOString()}`);
  console.log(
    `Users              : ${summary.userCount} (ADMIN=${summary.roleCounts.ADMIN}, SELLER=${summary.roleCounts.SELLER}, USER=${summary.roleCounts.USER})`,
  );
  console.log(`Categories         : ${summary.categoryCount}`);
  console.log(
    `Products           : ${summary.productCount} (RESERVED=${summary.productStatusCounts.RESERVED}, READY=${summary.productStatusCounts.READY}, DRAFT=${summary.productStatusCounts.DRAFT}; withImages=${summary.productsWithImages}, emptyImages=${summary.productsWithoutImages})`,
  );
  const offsetSummary = Object.entries(summary.auctionOffsetCounts)
    .map(([k, v]) => `${k}: ${v}`)
    .join(', ');
  console.log(
    `Auctions           : ${summary.auctionCount} (all PENDING; ${offsetSummary || 'none'})`,
  );
  console.log(
    `Accounts           : ${users.map((u) => `${u.email} [${u.role}]`).join(' | ')}`,
  );

  if (scheduledAuctions.length > 0) {
    console.log('\nScheduled Auctions:');
    for (const a of scheduledAuctions) {
      const depLabel = a.requireDeposit
        ? `${a.depositRateBps / 100}% (${formatVnd(a.depositAmount)})`
        : 'none';
      const scLabel =
        a.softCloseWindowSeconds > 0
          ? `${a.softCloseWindowSeconds}s/+${a.softCloseExtendSeconds}s (max ${a.maxExtensions})`
          : 'off';
      console.log(
        `  - [${a.key}] +${a.startOffsetMinutes}m (${a.durationMinutes}m) | start=${a.startTime.toISOString()} | end=${a.endTime.toISOString()} | startPrice=${formatVnd(a.startingPrice)} (+${formatVnd(a.bidIncrement)}) | deposit=${depLabel} | softClose=${scLabel} | seller=${a.sellerKey} | img=${a.productThumbnail ? 'yes' : 'empty'}`,
      );
    }
  }
  console.log('');
}

async function runClean(seedData, { productDb, auctionDb }, force) {
  const auctionIds = seedData.auctions.map((a) => a.id);
  const productIds = seedData.products.map((p) => p.id);
  const categoryIds = seedData.categories.map((c) => c.id);

  let deletedAuctions = 0;
  let skippedAuctions = 0;
  let deletedOutboxEvents = 0;
  let deletedAiProjections = 0;
  const protectedProductIds = new Set();
  const skippedAuctionIds = new Set();

  for (const auctionId of auctionIds) {
    const existing = await auctionDb.auction.findUnique({
      where: { id: auctionId },
      select: {
        id: true,
        productId: true,
        status: true,
        _count: { select: { bids: true } },
      },
    });
    if (!existing) continue;

    const hasActivity =
      existing.status !== 'PENDING' || existing._count.bids > 0;
    if (hasActivity && !force) {
      skippedAuctions += 1;
      skippedAuctionIds.add(auctionId);
      protectedProductIds.add(existing.productId);
      continue;
    }

    await auctionDb.$transaction(async (tx) => {
      if (existing._count.bids > 0) {
        await tx.bid.deleteMany({ where: { auctionId } });
      }
      const outboxRes = await tx.outboxEvent.deleteMany({
        where: { aggregateId: auctionId },
      });
      deletedOutboxEvents += outboxRes.count;
      await tx.auction.delete({ where: { id: auctionId } });
    });
    deletedAuctions += 1;
  }

  // Also sweep any orphan OutboxEvent rows left behind from prior --clean runs
  const cleanableAuctionIds = auctionIds.filter(
    (id) => !skippedAuctionIds.has(id),
  );
  if (cleanableAuctionIds.length > 0) {
    const orphanRes = await auctionDb.outboxEvent.deleteMany({
      where: { aggregateId: { in: cleanableAuctionIds } },
    });
    deletedOutboxEvents += orphanRes.count;
  }

  // Clean matching stale projections in ai_db so lastAggregateVersion resets cleanly
  if (cleanableAuctionIds.length > 0 && process.env.AI_DATABASE_URL) {
    const aiUrl = process.env.AI_DATABASE_URL.replace(
      /^postgresql\+psycopg:\/\//,
      'postgresql://',
    );
    const aiClient = new pg.Client({ connectionString: aiUrl });
    try {
      await aiClient.connect();
      const caseRes = await aiClient.query(
        `SELECT id FROM "FraudCase" WHERE "auctionId" = ANY($1::uuid[])`,
        [cleanableAuctionIds],
      );
      const caseIds = caseRes.rows.map((r) => r.id);
      if (caseIds.length > 0) {
        await aiClient.query(
          `DELETE FROM "OutboxEvent" WHERE "aggregateId" = ANY($1::uuid[])`,
          [caseIds],
        );
      }
      await aiClient.query(
        `DELETE FROM "FraudCase" WHERE "auctionId" = ANY($1::uuid[])`,
        [cleanableAuctionIds],
      );
      await aiClient.query(
        `DELETE FROM "FraudScore" WHERE "auctionId" = ANY($1::uuid[])`,
        [cleanableAuctionIds],
      );
      await aiClient.query(
        `DELETE FROM "Interaction" WHERE "auctionId" = ANY($1::uuid[])`,
        [cleanableAuctionIds],
      );
      await aiClient.query(
        `DELETE FROM "BidProjection" WHERE "auctionId" = ANY($1::uuid[])`,
        [cleanableAuctionIds],
      );
      const projRes = await aiClient.query(
        `DELETE FROM "AuctionProjection" WHERE "auctionId" = ANY($1::uuid[])`,
        [cleanableAuctionIds],
      );
      deletedAiProjections = projRes.rowCount || 0;
    } catch (err) {
      console.warn(
        `Warning: skipped ai_db cleanup (${err?.message || err})`,
      );
    } finally {
      await aiClient.end().catch(() => {});
    }
  }

  let deletedProducts = 0;
  let skippedProducts = 0;
  for (const productId of productIds) {
    if (protectedProductIds.has(productId)) {
      skippedProducts += 1;
      continue;
    }
    const res = await productDb.product.deleteMany({
      where: { id: productId },
    });
    deletedProducts += res.count;
  }

  let deletedCategories = 0;
  let skippedCategories = 0;
  for (const categoryId of categoryIds) {
    const remainingProducts = await productDb.product.count({
      where: { categoryId },
    });
    if (remainingProducts > 0) {
      skippedCategories += 1;
      continue;
    }
    const res = await productDb.category.deleteMany({
      where: { id: categoryId },
    });
    deletedCategories += res.count;
  }

  console.log(
    `Clean completed. Deleted: auctions=${deletedAuctions}, outboxEvents=${deletedOutboxEvents}, aiProjections=${deletedAiProjections}, products=${deletedProducts}, categories=${deletedCategories}. Skipped (active/in-use): auctions=${skippedAuctions}, products=${skippedProducts}, categories=${skippedCategories}. Users preserved.`,
  );
}

async function main() {
  const opts = parseCliArgs(process.argv.slice(2));
  if (opts.help) {
    printHelp();
    return;
  }

  loadEnv();

  if (process.env.NODE_ENV === 'production') {
    throw new Error('Development demo seed is disabled in production');
  }

  const rawJson = readSeedJsonFile(opts.file);
  const seedData = parseAndValidateSeedData(rawJson);

  if (opts.dryRun) {
    const previewNow = new Date();
    const scheduled = buildAuctionSchedule(seedData.auctions, previewNow);
    printSummary(seedData, scheduled, previewNow, 'DRY-RUN');
    console.log('Dry-run validation passed. No database changes were made.');
    return;
  }

  if (!opts.clean && !process.env.SEED_PASSWORD) {
    throw new Error('SEED_PASSWORD must be configured in local env');
  }

  const require = createRequire(import.meta.url);
  const { PrismaClient: AuthPrismaClient } = require('@prisma/client/auth/index.js');
  const {
    PrismaClient: ProductPrismaClient,
    Prisma: ProductPrisma,
  } = require('@prisma/client/product/index.js');
  const {
    PrismaClient: AuctionPrismaClient,
    Prisma: AuctionPrisma,
  } = require('@prisma/client/auction/index.js');

  const authDb = new AuthPrismaClient();
  const productDb = new ProductPrismaClient();
  const auctionDb = new AuctionPrismaClient();

  try {
    if (opts.clean) {
      await runClean(seedData, { productDb, auctionDb }, opts.force);
      return;
    }

    // 1. Reference UTC clock from PostgreSQL to avoid host/container clock skew
    const timeRows = await auctionDb.$queryRaw`
      SELECT timezone('UTC', now()) AS "dbNow"
    `;
    const dbNow = new Date(timeRows[0].dbNow);
    const scheduledAuctions = buildAuctionSchedule(seedData.auctions, dbNow);
    const auctionByProductId = new Map(
      scheduledAuctions.map((a) => [a.productId, a]),
    );

    // 2. Upsert Users into auth_db
    const passwordHash = await bcrypt.hash(process.env.SEED_PASSWORD, 10);
    for (const user of seedData.users) {
      await authDb.user.upsert({
        where: { email: user.email },
        update: {
          name: user.name,
          role: user.role,
          ...(user.avatarUrl !== null ? { avatarUrl: user.avatarUrl } : {}),
        },
        create: {
          id: user.id,
          email: user.email,
          password: passwordHash,
          name: user.name,
          role: user.role,
          avatarUrl: user.avatarUrl,
          isActive: true,
          isEmailVerified: true,
        },
      });
    }

    // 3. Upsert Categories into product_db (reuse existing id if same name already exists)
    const resolvedCategoryIdByKey = new Map();
    for (const cat of seedData.categories) {
      const existingById = await productDb.category.findUnique({
        where: { id: cat.id },
        select: { id: true },
      });
      if (existingById) {
        await productDb.category.update({
          where: { id: cat.id },
          data: { name: cat.name, description: cat.description },
        });
        resolvedCategoryIdByKey.set(cat.key, cat.id);
        continue;
      }

      const existingByName = await productDb.category.findUnique({
        where: { name: cat.name },
        select: { id: true },
      });
      if (existingByName) {
        await productDb.category.update({
          where: { id: existingByName.id },
          data: { description: cat.description },
        });
        resolvedCategoryIdByKey.set(cat.key, existingByName.id);
        continue;
      }

      await productDb.category.create({
        data: {
          id: cat.id,
          name: cat.name,
          description: cat.description,
        },
      });
      resolvedCategoryIdByKey.set(cat.key, cat.id);
    }

    // 4. Upsert Products + ProductImages into product_db
    for (const prod of seedData.products) {
      const categoryId = resolvedCategoryIdByKey.get(prod.categoryKey) ?? prod.categoryId;
      const linkedAuction = auctionByProductId.get(prod.id) ?? null;
      const snapshot = linkedAuction
        ? {
            productTitle: prod.title,
            productThumbnail: prod.primaryImageUrl,
            categoryId,
          }
        : null;

      await productDb.$transaction(async (tx) => {
        const existing = await tx.product.findUnique({
          where: { id: prod.id },
          select: { id: true, status: true, reservedAuctionId: true },
        });

        const appraisalValue =
          prod.appraisal === null ? ProductPrisma.DbNull : prod.appraisal;
        const specsValue = prod.specifications;

        if (!existing) {
          await tx.product.create({
            data: {
              id: prod.id,
              sellerId: prod.sellerId,
              categoryId,
              title: prod.title,
              description: prod.description,
              condition: prod.condition,
              status: prod.effectiveStatus,
              specifications: specsValue,
              appraisal: appraisalValue,
              reservedAuctionId: linkedAuction ? linkedAuction.id : null,
              reservationSnapshot: snapshot ?? ProductPrisma.DbNull,
              lastAuctionVersion: 0,
              ...(prod.images.length > 0
                ? {
                    images: {
                      create: prod.images.map(({ url, isPrimary }) => ({
                        url,
                        isPrimary,
                      })),
                    },
                  }
                : {}),
            },
          });
          return;
        }

        const updateData = {
          sellerId: prod.sellerId,
          categoryId,
          title: prod.title,
          description: prod.description,
          condition: prod.condition,
          specifications: specsValue,
          appraisal: appraisalValue,
        };

        if (existing.status === 'DRAFT' || existing.status === 'READY') {
          updateData.status = prod.effectiveStatus;
          if (linkedAuction) {
            updateData.reservedAuctionId = linkedAuction.id;
            updateData.reservationSnapshot = snapshot;
            updateData.lastAuctionVersion = 0;
          }
        } else if (
          existing.status === 'RESERVED' &&
          linkedAuction &&
          existing.reservedAuctionId === linkedAuction.id
        ) {
          updateData.reservationSnapshot = snapshot;
        }

        await tx.product.update({
          where: { id: prod.id },
          data: updateData,
        });

        await tx.productImage.deleteMany({ where: { productId: prod.id } });
        if (prod.images.length > 0) {
          await tx.productImage.createMany({
            data: prod.images.map(({ url, isPrimary }) => ({
              productId: prod.id,
              url,
              isPrimary,
            })),
          });
        }
      });
    }

    // 5. Upsert Auctions into auction_db (all newly created as PENDING, version=0)
    let createdAuctions = 0;
    let updatedAuctions = 0;
    let preservedLiveAuctions = 0;

    for (const auc of scheduledAuctions) {
      const categoryId =
        resolvedCategoryIdByKey.get(auc.categoryKey) ?? auc.categoryId;
      const existing = await auctionDb.auction.findUnique({
        where: { id: auc.id },
        select: { id: true, status: true },
      });

      const initRequest = {
        productId: auc.productId,
        sellerId: auc.sellerId,
        startingPrice: auc.startingPrice,
        bidIncrement: auc.bidIncrement,
        requireDeposit: auc.requireDeposit,
        depositRateBps: auc.depositRateBps,
        depositAmount: auc.depositAmount,
        softCloseWindowSeconds: auc.softCloseWindowSeconds,
        softCloseExtendSeconds: auc.softCloseExtendSeconds,
        maxExtensions: auc.maxExtensions,
        startTime: auc.startTime.toISOString(),
        endTime: auc.endTime.toISOString(),
      };

      if (!existing) {
        const conflictingOpen = await auctionDb.auction.findFirst({
          where: {
            productId: auc.productId,
            status: { in: ['INITIALIZING', 'PENDING', 'ACTIVE'] },
          },
          select: { id: true, status: true },
        });
        if (conflictingOpen) {
          console.warn(
            `WARN: Skipping auction [${auc.key}] because product [${auc.productKey}] already has open auction ${conflictingOpen.id} (${conflictingOpen.status}).`,
          );
          preservedLiveAuctions += 1;
          continue;
        }

        await auctionDb.auction.create({
          data: {
            id: auc.id,
            productId: auc.productId,
            sellerId: auc.sellerId,
            categoryId,
            productTitle: auc.productTitle,
            productThumbnail: auc.productThumbnail,
            startingPrice: new AuctionPrisma.Decimal(auc.startingPrice),
            currentPrice: new AuctionPrisma.Decimal(auc.startingPrice),
            bidIncrement: new AuctionPrisma.Decimal(auc.bidIncrement),
            depositRateBps: auc.depositRateBps,
            depositAmount: new AuctionPrisma.Decimal(auc.depositAmount),
            softCloseWindowSeconds: auc.softCloseWindowSeconds,
            softCloseExtendSeconds: auc.softCloseExtendSeconds,
            maxExtensions: auc.maxExtensions,
            currency: 'VND',
            startTime: auc.startTime,
            endTime: auc.endTime,
            status: 'PENDING',
            version: 0,
            initializationRequest: initRequest,
          },
        });
        createdAuctions += 1;
        continue;
      }

      if (existing.status === 'PENDING') {
        await auctionDb.auction.update({
          where: { id: auc.id },
          data: {
            categoryId,
            productTitle: auc.productTitle,
            productThumbnail: auc.productThumbnail,
            startingPrice: new AuctionPrisma.Decimal(auc.startingPrice),
            currentPrice: new AuctionPrisma.Decimal(auc.startingPrice),
            bidIncrement: new AuctionPrisma.Decimal(auc.bidIncrement),
            depositRateBps: auc.depositRateBps,
            depositAmount: new AuctionPrisma.Decimal(auc.depositAmount),
            softCloseWindowSeconds: auc.softCloseWindowSeconds,
            softCloseExtendSeconds: auc.softCloseExtendSeconds,
            maxExtensions: auc.maxExtensions,
            ...(opts.reschedule
              ? {
                  startTime: auc.startTime,
                  endTime: auc.endTime,
                  initializationRequest: initRequest,
                }
              : {}),
          },
        });
        updatedAuctions += 1;
      } else {
        await auctionDb.auction.update({
          where: { id: auc.id },
          data: {
            categoryId,
            productTitle: auc.productTitle,
            productThumbnail: auc.productThumbnail,
          },
        });
        preservedLiveAuctions += 1;
      }
    }

    printSummary(seedData, scheduledAuctions, dbNow, 'APPLIED');
    console.log(
      `Auction upsert stats: created=${createdAuctions}, updatedPending=${updatedAuctions}, preservedNonPending=${preservedLiveAuctions}.`,
    );
    console.log(
      'Zero records created in order_db, payment_db, notification_db, or ai_db.',
    );
  } finally {
    await Promise.all([
      authDb.$disconnect(),
      productDb.$disconnect(),
      auctionDb.$disconnect(),
    ]);
  }
}

main().catch((err) => {
  console.error(`Demo seed failed: ${err instanceof Error ? err.message : String(err)}`);
  process.exit(1);
});
