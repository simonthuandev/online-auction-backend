import {
  Inject,
  Injectable,
  Logger,
  NotFoundException,
} from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import {
  PLATFORM_DB,
  InternalHttp,
  PermanentMessageError,
  type Database,
  type IntegrationEvent,
  type Transaction,
} from '@app/common';
import { PrismaService } from '../../prisma/prisma.service.js';
import { formatDecimal } from '../query/auction-query.service.js';

export interface AuctionDepositContextResponse {
  auctionId: string;
  sellerId: string;
  status: 'INITIALIZING' | 'PENDING' | 'ACTIVE' | 'ENDED' | 'CANCELLED';
  startingPrice: string;
  depositRateBps: number;
  depositAmount: string;
  productTitle: string | null;
}

export interface MyAuctionDepositStatusResponse {
  auctionId: string;
  depositRequired: boolean;
  depositRateBps: number;
  depositAmount: string;
  hasDeposit: boolean;
  depositStatus: 'HELD' | 'APPLIED' | 'REFUNDED' | 'FORFEITED' | null;
}

@Injectable()
export class AuctionDepositService {
  private readonly logger = new Logger(AuctionDepositService.name);

  constructor(
    @Inject(PLATFORM_DB) private readonly db: Database,
    private readonly prisma: PrismaService,
    private readonly internalHttp: InternalHttp,
  ) {}

  async getDepositContext(
    auctionId: string,
  ): Promise<AuctionDepositContextResponse> {
    const auction = await this.prisma.auction.findUnique({
      where: { id: auctionId },
      select: {
        id: true,
        sellerId: true,
        status: true,
        startingPrice: true,
        depositRateBps: true,
        depositAmount: true,
        productTitle: true,
      },
    });
    if (!auction) {
      throw new NotFoundException('Auction not found');
    }
    return {
      auctionId: auction.id,
      sellerId: auction.sellerId,
      status: auction.status,
      startingPrice: formatDecimal(auction.startingPrice),
      depositRateBps: auction.depositRateBps,
      depositAmount: formatDecimal(auction.depositAmount),
      productTitle: auction.productTitle ?? null,
    };
  }

  async getMyDepositStatus(
    auctionId: string,
    userId: string,
    correlationId: string,
  ): Promise<MyAuctionDepositStatusResponse> {
    const auction = await this.prisma.auction.findUnique({
      where: { id: auctionId },
      select: {
        id: true,
        depositRateBps: true,
        depositAmount: true,
      },
    });
    if (!auction) {
      throw new NotFoundException('Auction not found');
    }

    const depositAmount = formatDecimal(auction.depositAmount);
    const depositRequired = BigInt(depositAmount || '0') > 0n;

    let status: MyAuctionDepositStatusResponse['depositStatus'] = null;
    const pass = await this.prisma.auctionDepositPass.findUnique({
      where: { auctionId_userId: { auctionId, userId } },
    });
    if (pass) {
      status = pass.status as MyAuctionDepositStatusResponse['depositStatus'];
    } else if (depositRequired) {
      try {
        const remote = await this.internalHttp.checkDeposit(
          auctionId,
          userId,
          correlationId,
        );
        if (remote.depositId && remote.status) {
          status = remote.status;
          await this.db.execute(
            `INSERT INTO "AuctionDepositPass" (id, "auctionId", "userId", "depositId", amount, status, "createdAt", "updatedAt")
             VALUES ($1, $2, $3, $4, $5::numeric, $6, timezone('UTC', now()), timezone('UTC', now()))
             ON CONFLICT ("auctionId", "userId")
             DO UPDATE SET status = EXCLUDED.status,
                           "depositId" = EXCLUDED."depositId",
                           amount = EXCLUDED.amount,
                           "updatedAt" = timezone('UTC', now())`,
            randomUUID(),
            auctionId,
            userId,
            remote.depositId,
            remote.amount ?? depositAmount,
            remote.status,
          );
        }
      } catch (err) {
        this.logger.warn(
          `Fallback deposit check failed for auction ${auctionId}, user ${userId}: ${String(err)}`,
        );
      }
    }

    return {
      auctionId: auction.id,
      depositRequired,
      depositRateBps: auction.depositRateBps,
      depositAmount,
      hasDeposit: status === 'HELD' || status === 'APPLIED',
      depositStatus: status,
    };
  }

  async handleDepositEvent(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<void> {
    if (
      event.eventName !== 'deposit.held' &&
      event.eventName !== 'deposit.refunded' &&
      event.eventName !== 'deposit.forfeited'
    ) {
      return;
    }

    const payload = event.payload as {
      depositId?: string;
      auctionId?: string;
      userId?: string;
      amount?: string;
    };
    if (
      !payload ||
      !payload.depositId ||
      !payload.auctionId ||
      !payload.userId ||
      !payload.amount
    ) {
      throw new PermanentMessageError(
        `INVALID_DEPOSIT_EVENT: Missing required fields in ${event.eventName}`,
      );
    }

    const nextStatus =
      event.eventName === 'deposit.held'
        ? 'HELD'
        : event.eventName === 'deposit.refunded'
          ? 'REFUNDED'
          : 'FORFEITED';

    await tx.execute(
      `INSERT INTO "AuctionDepositPass" (id, "auctionId", "userId", "depositId", amount, status, "createdAt", "updatedAt")
       VALUES ($1, $2, $3, $4, $5::numeric, $6, timezone('UTC', now()), timezone('UTC', now()))
       ON CONFLICT ("auctionId", "userId")
       DO UPDATE SET status = EXCLUDED.status,
                     "depositId" = EXCLUDED."depositId",
                     amount = EXCLUDED.amount,
                     "updatedAt" = timezone('UTC', now())`,
      randomUUID(),
      payload.auctionId,
      payload.userId,
      payload.depositId,
      payload.amount,
      nextStatus,
    );
  }
}
