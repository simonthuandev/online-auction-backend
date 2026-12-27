import {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  Inject,
  Injectable,
  NotFoundException,
} from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import {
  PLATFORM_DB,
  InternalHttp,
  InternalResponseError,
  PermanentMessageError,
  enqueueEvent,
  withIdempotency,
  type Database,
  type IntegrationEvent,
  type Principal,
  type Transaction,
} from '@app/common';
import {
  DepositStatus,
  type AuctionDeposit,
  type Prisma,
} from '@prisma/client/payment/index.js';
import { PrismaService } from '../prisma/prisma.service.js';

export interface PayDepositInput {
  auctionId: string;
  cardId: string;
}

export interface ListDepositsQuery {
  page?: unknown;
  pageSize?: unknown;
  status?: unknown;
}

export interface AuctionDepositResponse {
  id: string;
  auctionId: string;
  userId: string;
  cardId: string | null;
  cardBrand: string;
  cardLast4: string;
  amount: string;
  currency: 'VND';
  status: DepositStatus;
  orderId: string | null;
  heldAt: string;
  settledAt: string | null;
}

export interface AuctionDepositPageResponse {
  items: AuctionDepositResponse[];
  page: number;
  pageSize: number;
  total: number;
}

export interface DepositCheckResponse {
  hasDeposit: boolean;
  depositId: string | null;
  amount: string | null;
  status: DepositStatus | null;
}

interface DepositRow {
  id: string;
  auctionId: string;
  userId: string;
  cardId: string | null;
  cardBrand: string;
  cardLast4: string;
  amount: string;
  currency: string;
  status: DepositStatus;
  orderId: string | null;
  heldAt: string | Date;
  settledAt: string | Date | null;
}

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function mapDeposit(row: AuctionDeposit | DepositRow): AuctionDepositResponse {
  const amount =
    typeof row.amount === 'string'
      ? row.amount.split('.')[0]
      : row.amount.toFixed(0);
  return {
    id: row.id,
    auctionId: row.auctionId,
    userId: row.userId,
    cardId: row.cardId ?? null,
    cardBrand: row.cardBrand,
    cardLast4: row.cardLast4,
    amount,
    currency: 'VND',
    status: row.status,
    orderId: row.orderId ?? null,
    heldAt:
      row.heldAt instanceof Date
        ? row.heldAt.toISOString()
        : new Date(row.heldAt).toISOString(),
    settledAt: row.settledAt
      ? row.settledAt instanceof Date
        ? row.settledAt.toISOString()
        : new Date(row.settledAt).toISOString()
      : null,
  };
}

@Injectable()
export class DepositService {
  constructor(
    @Inject(PLATFORM_DB) private readonly db: Database,
    private readonly prisma: PrismaService,
    private readonly internalHttp: InternalHttp,
  ) {}

  async payDeposit(
    principal: Principal,
    idempotencyKey: string,
    body: PayDepositInput,
    correlationId: string,
  ): Promise<AuctionDepositResponse> {
    if (!idempotencyKey || !idempotencyKey.trim()) {
      throw new BadRequestException('Idempotency-Key header is required');
    }

    let ctx;
    try {
      ctx = await this.internalHttp.auctionDepositContext(
        body.auctionId,
        correlationId,
      );
    } catch (err) {
      if (err instanceof InternalResponseError && err.status === 404) {
        throw new NotFoundException('Auction not found');
      }
      throw err;
    }

    if (ctx.sellerId === principal.sub) {
      throw new ForbiddenException(
        'Seller cannot place a deposit on own auction',
      );
    }
    if (ctx.status !== 'PENDING' && ctx.status !== 'ACTIVE') {
      throw new ConflictException(
        'Deposits are only accepted for PENDING or ACTIVE auctions',
      );
    }
    if (BigInt(ctx.depositAmount || '0') <= 0n) {
      throw new ConflictException('This auction does not require a deposit');
    }

    const card = await this.prisma.savedCard.findUnique({
      where: { id: body.cardId },
    });
    if (!card || card.userId !== principal.sub) {
      throw new NotFoundException('Saved card not found');
    }

    const { response } = await withIdempotency<AuctionDepositResponse>(
      this.db,
      principal.sub,
      'payment_post__api_deposits',
      idempotencyKey,
      body,
      201,
      async (tx) => {
        const existingRows = await tx.query<DepositRow>(
          `SELECT id, "auctionId", "userId", "cardId", "cardBrand", "cardLast4",
                  amount::text, currency, status, "orderId",
                  to_char("heldAt", 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "heldAt",
                  CASE WHEN "settledAt" IS NOT NULL
                    THEN to_char("settledAt", 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
                    ELSE NULL
                  END AS "settledAt"
           FROM "AuctionDeposit"
           WHERE "auctionId" = $1 AND "userId" = $2
           FOR UPDATE`,
          body.auctionId,
          principal.sub,
        );
        if (existingRows[0]) {
          return mapDeposit(existingRows[0]);
        }

        const timeRows = await tx.query<{ dbNow: string }>(
          `SELECT to_char(timezone('UTC', now()), 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "dbNow"`,
        );
        const nowIso = new Date(timeRows[0]?.dbNow ?? Date.now()).toISOString();
        const depositId = randomUUID();
        const providerReference = `DEP-${randomUUID().replaceAll('-', '')}`;

        await tx.execute(
          `INSERT INTO "AuctionDeposit" (
             id, "auctionId", "userId", "cardId", "cardBrand", "cardLast4",
             amount, currency, status, "providerReference", "heldAt", "createdAt", "updatedAt"
           ) VALUES (
             $1, $2, $3, $4, $5, $6,
             $7::numeric, 'VND', 'HELD'::"DepositStatus", $8, $9::timestamp, $9::timestamp, $9::timestamp
           )`,
          depositId,
          body.auctionId,
          principal.sub,
          card.id,
          card.cardBrand,
          card.last4,
          ctx.depositAmount,
          providerReference,
          nowIso,
        );

        const event: IntegrationEvent = {
          eventId: randomUUID(),
          eventName: 'deposit.held',
          schemaVersion: 1,
          occurredAt: nowIso,
          producer: 'payment',
          aggregateId: depositId,
          aggregateVersion: 1,
          correlationId: UUID_REGEX.test(correlationId)
            ? correlationId
            : randomUUID(),
          payload: {
            depositId,
            auctionId: body.auctionId,
            userId: principal.sub,
            amount: ctx.depositAmount,
            currency: 'VND',
            cardBrand: card.cardBrand,
            cardLast4: card.last4,
            heldAt: nowIso,
          },
        };
        await enqueueEvent(tx, event);

        return {
          id: depositId,
          auctionId: body.auctionId,
          userId: principal.sub,
          cardId: card.id,
          cardBrand: card.cardBrand,
          cardLast4: card.last4,
          amount: ctx.depositAmount,
          currency: 'VND',
          status: DepositStatus.HELD,
          orderId: null,
          heldAt: nowIso,
          settledAt: null,
        };
      },
    );

    return response;
  }

  async listMyDeposits(
    userId: string,
    query: ListDepositsQuery,
  ): Promise<AuctionDepositPageResponse> {
    const parsedPage = Number(query?.page);
    const page =
      Number.isFinite(parsedPage) && parsedPage >= 1
        ? Math.floor(parsedPage)
        : 1;
    const parsedPageSize = Number(query?.pageSize);
    const pageSize =
      Number.isFinite(parsedPageSize) && parsedPageSize >= 1
        ? Math.min(100, Math.floor(parsedPageSize))
        : 20;

    const where: Prisma.AuctionDepositWhereInput = { userId };
    if (
      query?.status !== undefined &&
      query?.status !== null &&
      query?.status !== ''
    ) {
      if (
        typeof query.status !== 'string' ||
        !Object.values(DepositStatus).includes(query.status as DepositStatus)
      ) {
        throw new BadRequestException(
          `Invalid deposit status filter: ${typeof query.status === 'string' ? query.status : typeof query.status}`,
        );
      }
      where.status = query.status as DepositStatus;
    }

    const [items, total] = await Promise.all([
      this.prisma.auctionDeposit.findMany({
        where,
        orderBy: [{ heldAt: 'desc' }, { id: 'desc' }],
        skip: (page - 1) * pageSize,
        take: pageSize,
      }),
      this.prisma.auctionDeposit.count({ where }),
    ]);

    return {
      items: items.map(mapDeposit),
      page,
      pageSize,
      total,
    };
  }

  async checkDeposit(
    auctionId: string,
    userId: string,
  ): Promise<DepositCheckResponse> {
    const row = await this.prisma.auctionDeposit.findUnique({
      where: { auctionId_userId: { auctionId, userId } },
    });
    if (!row) {
      return {
        hasDeposit: false,
        depositId: null,
        amount: null,
        status: null,
      };
    }
    return {
      hasDeposit: row.status === 'HELD' || row.status === 'APPLIED',
      depositId: row.id,
      amount: row.amount.toFixed(0),
      status: row.status,
    };
  }

  async handleAuctionEnded(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<void> {
    if (event.eventName !== 'auction.ended') return;
    const payload = event.payload;
    if (!payload?.auctionId || !payload?.endedAt) {
      throw new PermanentMessageError(
        'INVALID_AUCTION_ENDED_EVENT: Missing auctionId or endedAt',
      );
    }

    const rows = await tx.query<{
      id: string;
      auctionId: string;
      userId: string;
      cardBrand: string;
      cardLast4: string;
      amount: string;
      status: DepositStatus;
    }>(
      `SELECT id, "auctionId", "userId", "cardBrand", "cardLast4", amount::text, status
       FROM "AuctionDeposit"
       WHERE "auctionId" = $1
         AND status = 'HELD'::"DepositStatus"
       ORDER BY id
       FOR UPDATE`,
      payload.auctionId,
    );

    const settledAt = new Date(payload.endedAt).toISOString();

    for (const row of rows) {
      const amount = String(row.amount).split('.')[0];
      const isWinner =
        payload.winnerId !== null && row.userId === payload.winnerId;

      if (isWinner) {
        await tx.execute(
          `UPDATE "AuctionDeposit"
           SET status = 'APPLIED'::"DepositStatus",
               "settledAt" = $1::timestamp,
               "updatedAt" = timezone('UTC', now())
           WHERE id = $2`,
          settledAt,
          row.id,
        );
        await enqueueEvent(tx, {
          eventId: randomUUID(),
          eventName: 'deposit.applied',
          schemaVersion: 1,
          occurredAt: settledAt,
          producer: 'payment',
          aggregateId: row.id,
          aggregateVersion: 2,
          correlationId: event.correlationId,
          payload: {
            depositId: row.id,
            auctionId: row.auctionId,
            userId: row.userId,
            amount,
            currency: 'VND',
            settledAt,
          },
        });
      } else {
        await tx.execute(
          `UPDATE "AuctionDeposit"
           SET status = 'REFUNDED'::"DepositStatus",
               "settledAt" = $1::timestamp,
               "updatedAt" = timezone('UTC', now())
           WHERE id = $2`,
          settledAt,
          row.id,
        );
        await enqueueEvent(tx, {
          eventId: randomUUID(),
          eventName: 'deposit.refunded',
          schemaVersion: 1,
          occurredAt: settledAt,
          producer: 'payment',
          aggregateId: row.id,
          aggregateVersion: 2,
          correlationId: event.correlationId,
          payload: {
            depositId: row.id,
            auctionId: row.auctionId,
            userId: row.userId,
            amount,
            currency: 'VND',
            cardBrand: row.cardBrand,
            cardLast4: row.cardLast4,
            settledAt,
          },
        });
      }
    }
  }

  async handleOrderCancelled(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<void> {
    if (event.eventName !== 'order.cancelled') return;
    const payload = event.payload;
    if (payload.reason !== 'PAYMENT_DEFAULT') return;

    const settledAt = new Date(payload.cancelledAt).toISOString();

    // Expire any pending payment attempt linked to the cancelled order
    await tx.execute(
      `UPDATE "PaymentAttempt" pa
       SET status = 'EXPIRED'::"PaymentStatus",
           "updatedAt" = timezone('UTC', now())
       FROM "Payment" p
       WHERE pa."paymentId" = p.id
         AND p."orderId" = $1
         AND pa.status = 'PENDING'::"PaymentStatus"`,
      payload.orderId,
    );

    const rows = await tx.query<{
      id: string;
      auctionId: string;
      userId: string;
      amount: string;
      status: DepositStatus;
    }>(
      `SELECT id, "auctionId", "userId", amount::text, status
       FROM "AuctionDeposit"
       WHERE "auctionId" = $1
         AND "userId" = $2
         AND status IN ('HELD'::"DepositStatus", 'APPLIED'::"DepositStatus")
       FOR UPDATE`,
      payload.auctionId,
      payload.buyerId,
    );

    const row = rows[0];
    if (!row) return;

    await tx.execute(
      `UPDATE "AuctionDeposit"
       SET status = 'FORFEITED'::"DepositStatus",
           "orderId" = $1,
           "settledAt" = $2::timestamp,
           "updatedAt" = timezone('UTC', now())
       WHERE id = $3`,
      payload.orderId,
      settledAt,
      row.id,
    );

    const amount = String(row.amount).split('.')[0];
    await enqueueEvent(tx, {
      eventId: randomUUID(),
      eventName: 'deposit.forfeited',
      schemaVersion: 1,
      occurredAt: settledAt,
      producer: 'payment',
      aggregateId: row.id,
      aggregateVersion: 3,
      correlationId: event.correlationId,
      payload: {
        depositId: row.id,
        auctionId: row.auctionId,
        orderId: payload.orderId,
        userId: row.userId,
        amount,
        currency: 'VND',
        reason: payload.note || 'Quá hạn thanh toán đơn hàng thắng đấu giá',
        settledAt,
      },
    });
  }
}
