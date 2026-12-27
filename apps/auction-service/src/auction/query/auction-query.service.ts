import { Injectable, NotFoundException, BadRequestException } from '@nestjs/common';
import { PrismaService } from '../../prisma/prisma.service.js';
import {
  AuctionStatus,
  Prisma,
  type Auction,
  type Bid,
} from '@prisma/client/auction/index.js';

export type AuctionSortOption =
  | 'newest'
  | 'ending_soon'
  | 'starting_soon'
  | 'price_asc'
  | 'price_desc';

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const PRICE_REGEX = /^(0|[1-9][0-9]{0,15})$/;
const AUCTION_SORT_OPTIONS: readonly AuctionSortOption[] = [
  'newest',
  'ending_soon',
  'starting_soon',
  'price_asc',
  'price_desc',
];

export interface AuctionDto {
  id: string;
  productId: string;
  sellerId: string;
  categoryId?: string | null;
  productTitle: string | null;
  productThumbnail: string | null;
  startingPrice: string;
  currentPrice: string;
  bidIncrement: string;
  depositRateBps?: number;
  depositAmount?: string;
  softCloseWindowSeconds?: number;
  softCloseExtendSeconds?: number;
  extensionCount?: number;
  maxExtensions?: number;
  currency: 'VND';
  startTime: string;
  endTime: string;
  status: AuctionStatus;
  version: number;
  leadingBidderId: string | null;
  winnerId: string | null;
  finalPrice: string | null;
}

export interface AuctionPageDto {
  items: AuctionDto[];
  page: number;
  pageSize: number;
  total: number;
}

export interface BidDto {
  id: string;
  auctionId: string;
  bidderId: string;
  amount: string;
  createdAt: string;
}

export interface BidPageDto {
  items: BidDto[];
  page: number;
  pageSize: number;
  total: number;
}

export interface ListAuctionsQuery {
  page?: number | string;
  pageSize?: number | string;
  categoryId?: string;
  status?: string;
  search?: string;
  minPrice?: string;
  maxPrice?: string;
  sort?: string;
}

export interface ListBidsQuery {
  page?: number | string;
  pageSize?: number | string;
}

export function formatDecimal(val: Prisma.Decimal | number | string): string {
  if (val === null || val === undefined) {
    return '';
  }
  if (typeof val === 'number') {
    return Number.isFinite(val) ? String(Math.trunc(val)) : String(val);
  }
  if (typeof val === 'string') {
    const match = /^\s*(-?\d+)(?:\.\d+)?\s*$/.exec(val);
    if (match) {
      return BigInt(match[1]).toString();
    }
    return val;
  }
  if (
    typeof val === 'object' &&
    typeof (val as { toFixed?: (d: number) => string }).toFixed === 'function'
  ) {
    const fixed = (val as { toFixed: (d: number) => string }).toFixed(0);
    const match = /^\s*(-?\d+)\s*$/.exec(fixed);
    return match ? BigInt(match[1]).toString() : fixed;
  }
  return String(val);
}

export function formatDate(val: Date | string): string {
  if (val instanceof Date) {
    return val.toISOString();
  }
  return new Date(val).toISOString();
}

export function mapAuction(auction: Auction): AuctionDto {
  return {
    id: auction.id,
    productId: auction.productId,
    sellerId: auction.sellerId,
    categoryId: auction.categoryId ?? null,
    productTitle: auction.productTitle ?? null,
    productThumbnail: auction.productThumbnail ?? null,
    startingPrice: formatDecimal(auction.startingPrice),
    currentPrice: formatDecimal(auction.currentPrice),
    bidIncrement: formatDecimal(auction.bidIncrement),
    ...(typeof auction.depositRateBps === 'number'
      ? { depositRateBps: auction.depositRateBps }
      : {}),
    ...(auction.depositAmount != null
      ? { depositAmount: formatDecimal(auction.depositAmount) }
      : {}),
    ...(typeof auction.softCloseWindowSeconds === 'number'
      ? { softCloseWindowSeconds: auction.softCloseWindowSeconds }
      : {}),
    ...(typeof auction.softCloseExtendSeconds === 'number'
      ? { softCloseExtendSeconds: auction.softCloseExtendSeconds }
      : {}),
    ...(typeof auction.extensionCount === 'number'
      ? { extensionCount: auction.extensionCount }
      : {}),
    ...(typeof auction.maxExtensions === 'number'
      ? { maxExtensions: auction.maxExtensions }
      : {}),
    currency: 'VND',
    startTime: formatDate(auction.startTime),
    endTime: formatDate(auction.endTime),
    status: auction.status,
    version: auction.version,
    leadingBidderId: auction.leadingBidderId ?? null,
    winnerId: auction.winnerId ?? null,
    finalPrice:
      auction.finalPrice != null ? formatDecimal(auction.finalPrice) : null,
  };
}

export function mapBid(bid: Bid): BidDto {
  return {
    id: bid.id,
    auctionId: bid.auctionId,
    bidderId: bid.bidderId,
    amount: formatDecimal(bid.amount),
    createdAt: formatDate(bid.createdAt),
  };
}

@Injectable()
export class AuctionQueryService {
  constructor(private readonly prisma: PrismaService) {}

  async listAuctions(query: ListAuctionsQuery = {}): Promise<AuctionPageDto> {
    return this.queryAuctions({}, query, [
      AuctionStatus.PENDING,
      AuctionStatus.ACTIVE,
      AuctionStatus.ENDED,
    ]);
  }

  async listSellerAuctions(
    sellerId: string,
    query: ListAuctionsQuery = {},
  ): Promise<AuctionPageDto> {
    return this.queryAuctions({ sellerId }, query);
  }

  private async queryAuctions(
    baseWhere: Prisma.AuctionWhereInput,
    query: ListAuctionsQuery,
    defaultStatuses?: AuctionStatus[],
  ): Promise<AuctionPageDto> {
    const page = Math.max(1, Number(query.page) || 1);
    const pageSize = Math.min(100, Math.max(1, Number(query.pageSize) || 20));
    const skip = (page - 1) * pageSize;
    const take = pageSize;

    const where: Prisma.AuctionWhereInput = { ...baseWhere };

    let explicitStatus: AuctionStatus | undefined;
    if (
      query.status !== undefined &&
      query.status !== null &&
      String(query.status).trim() !== ''
    ) {
      const statusStr = String(query.status).trim();
      if (!Object.values(AuctionStatus).includes(statusStr as AuctionStatus)) {
        throw new BadRequestException('Invalid status');
      }
      explicitStatus = statusStr as AuctionStatus;
      where.status = explicitStatus;
    } else if (defaultStatuses) {
      where.status = {
        in: defaultStatuses,
      };
    }

    let trimmedCategoryId: string | undefined;
    if (
      query.categoryId !== undefined &&
      query.categoryId !== null &&
      String(query.categoryId).trim() !== ''
    ) {
      trimmedCategoryId = String(query.categoryId).trim();
      if (!UUID_REGEX.test(trimmedCategoryId)) {
        throw new BadRequestException('Invalid categoryId');
      }
      where.categoryId = trimmedCategoryId;
    }

    const rawMinPrice =
      query.minPrice !== undefined && query.minPrice !== null
        ? String(query.minPrice).trim()
        : '';
    const rawMaxPrice =
      query.maxPrice !== undefined && query.maxPrice !== null
        ? String(query.maxPrice).trim()
        : '';

    if (rawMinPrice && !PRICE_REGEX.test(rawMinPrice)) {
      throw new BadRequestException('Invalid minPrice');
    }
    if (rawMaxPrice && !PRICE_REGEX.test(rawMaxPrice)) {
      throw new BadRequestException('Invalid maxPrice');
    }
    if (rawMinPrice && rawMaxPrice && BigInt(rawMinPrice) > BigInt(rawMaxPrice)) {
      throw new BadRequestException('minPrice cannot exceed maxPrice');
    }

    if (rawMinPrice || rawMaxPrice) {
      where.currentPrice = {
        ...(rawMinPrice ? { gte: new Prisma.Decimal(rawMinPrice) } : {}),
        ...(rawMaxPrice ? { lte: new Prisma.Decimal(rawMaxPrice) } : {}),
      };
    }

    let trimmedSearch: string | undefined;
    if (
      query.search !== undefined &&
      query.search !== null &&
      String(query.search).trim() !== ''
    ) {
      trimmedSearch = String(query.search).trim();
      where.productTitle = {
        contains: trimmedSearch,
        mode: 'insensitive',
      };
    }

    let sort: AuctionSortOption = 'newest';
    if (
      query.sort !== undefined &&
      query.sort !== null &&
      String(query.sort).trim() !== ''
    ) {
      const candidateSort = String(query.sort).trim();
      if (!AUCTION_SORT_OPTIONS.includes(candidateSort as AuctionSortOption)) {
        throw new BadRequestException('Invalid sort option');
      }
      sort = candidateSort as AuctionSortOption;
    }

    if (
      sort === 'ending_soon' &&
      !explicitStatus &&
      typeof this.prisma.$queryRaw === 'function'
    ) {
      const sellerId =
        typeof baseWhere.sellerId === 'string' ? baseWhere.sellerId : undefined;
      const conditions: Prisma.Sql[] = [];
      if (sellerId) {
        conditions.push(Prisma.sql`"sellerId" = ${sellerId}`);
      }
      if (defaultStatuses && defaultStatuses.length > 0) {
        conditions.push(
          Prisma.sql`"status" IN (${Prisma.join(
            defaultStatuses.map((s) => Prisma.sql`${s}::"AuctionStatus"`),
          )})`,
        );
      }
      if (trimmedCategoryId) {
        conditions.push(Prisma.sql`"categoryId" = ${trimmedCategoryId}`);
      }
      if (rawMinPrice) {
        conditions.push(
          Prisma.sql`"currentPrice" >= CAST(${rawMinPrice} AS DECIMAL(18,2))`,
        );
      }
      if (rawMaxPrice) {
        conditions.push(
          Prisma.sql`"currentPrice" <= CAST(${rawMaxPrice} AS DECIMAL(18,2))`,
        );
      }
      if (trimmedSearch) {
        const escaped = trimmedSearch.replace(/[\\%_]/g, '\\$&');
        conditions.push(
          Prisma.sql`"productTitle" ILIKE ${`%${escaped}%`} ESCAPE '\\'`,
        );
      }

      const whereSql =
        conditions.length > 0
          ? Prisma.sql`WHERE ${Prisma.join(conditions, ' AND ')}`
          : Prisma.empty;

      const [total, items] = await Promise.all([
        this.prisma.auction.count({ where }),
        this.prisma.$queryRaw<Auction[]>(
          Prisma.sql`
            SELECT *
            FROM "Auction"
            ${whereSql}
            ORDER BY
              CASE "status"
                WHEN 'ACTIVE'::"AuctionStatus" THEN 0
                WHEN 'PENDING'::"AuctionStatus" THEN 1
                WHEN 'INITIALIZING'::"AuctionStatus" THEN 2
                WHEN 'ENDED'::"AuctionStatus" THEN 3
                ELSE 4
              END ASC,
              "endTime" ASC,
              "id" ASC
            LIMIT ${take}
            OFFSET ${skip}
          `,
        ),
      ]);

      return {
        items: items.map(mapAuction),
        page,
        pageSize,
        total,
      };
    }

    const orderBy: Prisma.AuctionOrderByWithRelationInput[] =
      sort === 'ending_soon'
        ? [{ endTime: 'asc' }, { id: 'asc' }]
        : sort === 'starting_soon'
          ? [{ startTime: 'asc' }, { id: 'asc' }]
          : sort === 'price_asc'
            ? [{ currentPrice: 'asc' }, { id: 'asc' }]
            : sort === 'price_desc'
              ? [{ currentPrice: 'desc' }, { id: 'desc' }]
              : [{ createdAt: 'desc' }, { id: 'desc' }];

    const [total, items] = await Promise.all([
      this.prisma.auction.count({ where }),
      this.prisma.auction.findMany({
        where,
        skip,
        take,
        orderBy,
      }),
    ]);

    return {
      items: items.map(mapAuction),
      page,
      pageSize,
      total,
    };
  }

  async getAuctionById(id: string): Promise<AuctionDto> {
    const auction = await this.prisma.auction.findUnique({
      where: { id },
    });
    if (!auction) {
      throw new NotFoundException('Auction not found');
    }
    return mapAuction(auction);
  }

  async getAuctionBids(
    id: string,
    query: ListBidsQuery = {},
  ): Promise<BidPageDto> {
    const auction = await this.prisma.auction.findUnique({
      where: { id },
      select: { id: true },
    });
    if (!auction) {
      throw new NotFoundException('Auction not found');
    }

    const page = Math.max(1, Number(query.page) || 1);
    const pageSize = Math.min(100, Math.max(1, Number(query.pageSize) || 20));
    const skip = (page - 1) * pageSize;
    const take = pageSize;

    const [total, items] = await Promise.all([
      this.prisma.bid.count({ where: { auctionId: id } }),
      this.prisma.bid.findMany({
        where: { auctionId: id },
        skip,
        take,
        orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
      }),
    ]);

    return {
      items: items.map(mapBid),
      page,
      pageSize,
      total,
    };
  }
}
