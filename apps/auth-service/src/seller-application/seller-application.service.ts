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
  enqueueEvent,
  type Database,
  type IntegrationEvent,
  type Principal,
} from '@app/common';
import {
  SellerApplicationStatus,
  type Prisma,
  type SellerApplication,
} from '@prisma/client/auth/index.js';
import { PrismaService } from '../prisma/prisma.service.js';

export interface SubmitSellerApplicationInput {
  shopName: string;
  businessDescription: string;
  phone: string;
  address: string;
  businessLicenseUrl: string;
}

export interface ReviewSellerApplicationInput {
  status: 'APPROVED' | 'REJECTED';
  rejectionReason?: string;
  adminNote?: string;
}

export interface ListSellerApplicationsQuery {
  page?: unknown;
  pageSize?: unknown;
  status?: unknown;
}

export interface SellerApplicationResponse {
  id: string;
  userId: string;
  status: SellerApplicationStatus;
  shopName: string;
  businessDescription: string;
  phone: string;
  address: string;
  businessLicenseUrl: string;
  adminNote: string | null;
  rejectionReason: string | null;
  reviewedBy: string | null;
  reviewedAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface SellerApplicationPageResponse {
  items: SellerApplicationResponse[];
  page: number;
  pageSize: number;
  total: number;
}

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function assertHttpUrl(value: unknown, fieldName: string): string {
  if (typeof value !== 'string') {
    throw new BadRequestException(`${fieldName} must be a valid URL`);
  }
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 2048) {
    throw new BadRequestException(
      `${fieldName} must be a non-empty URL (at most 2048 characters)`,
    );
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new BadRequestException(`${fieldName} must be a valid URL`);
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new BadRequestException(
      `${fieldName} must use http:// or https://`,
    );
  }
  return trimmed;
}

function assertTrimmedText(
  value: unknown,
  fieldName: string,
  minLen: number,
  maxLen: number,
): string {
  if (typeof value !== 'string') {
    throw new BadRequestException(`${fieldName} must be a string`);
  }
  const trimmed = value.trim();
  if (trimmed.length < minLen || trimmed.length > maxLen) {
    throw new BadRequestException(
      `${fieldName} must be between ${minLen} and ${maxLen} characters`,
    );
  }
  return trimmed;
}

function mapApplication(app: SellerApplication): SellerApplicationResponse {
  return {
    id: app.id,
    userId: app.userId,
    status: app.status,
    shopName: app.shopName,
    businessDescription: app.businessDescription,
    phone: app.phone,
    address: app.address,
    businessLicenseUrl: app.businessLicenseUrl,
    adminNote: app.adminNote ?? null,
    rejectionReason: app.rejectionReason ?? null,
    reviewedBy: app.reviewedBy ?? null,
    reviewedAt: app.reviewedAt ? app.reviewedAt.toISOString() : null,
    createdAt: app.createdAt.toISOString(),
    updatedAt: app.updatedAt.toISOString(),
  };
}

@Injectable()
export class SellerApplicationService {
  constructor(
    @Inject(PLATFORM_DB) private readonly db: Database,
    private readonly prisma: PrismaService,
  ) {}

  async submitApplication(
    principal: Principal,
    body: SubmitSellerApplicationInput,
    correlationId: string,
  ): Promise<SellerApplicationResponse> {
    if (principal.role !== 'USER') {
      throw new ForbiddenException(
        'Only USER accounts can apply to become a seller',
      );
    }

    const shopName = assertTrimmedText(body?.shopName, 'shopName', 2, 120);
    const businessDescription = assertTrimmedText(
      body?.businessDescription,
      'businessDescription',
      10,
      1000,
    );
    const phone = assertTrimmedText(body?.phone, 'phone', 8, 20);
    const address = assertTrimmedText(body?.address, 'address', 5, 300);
    const businessLicenseUrl = assertHttpUrl(
      body?.businessLicenseUrl,
      'businessLicenseUrl',
    );

    const applicationId = randomUUID();

    await this.db.transaction(async (tx) => {
      const users = await tx.query<{
        id: string;
        role: string;
        dbNow: string;
      }>(
        `SELECT id, role, to_char(timezone('UTC', now()), 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "dbNow"
         FROM "User"
         WHERE id = $1
         FOR UPDATE`,
        principal.sub,
      );
      const user = users[0];
      if (!user) {
        throw new NotFoundException('User not found');
      }
      if (user.role !== 'USER') {
        throw new ConflictException('Account is already a seller or admin');
      }

      const pending = await tx.query<{ id: string }>(
        `SELECT id
         FROM "SellerApplication"
         WHERE "userId" = $1
           AND status = 'PENDING'::"SellerApplicationStatus"
         LIMIT 1`,
        principal.sub,
      );
      if (pending.length > 0) {
        throw new ConflictException(
          'You already have a pending seller application',
        );
      }

      const nowIso = new Date(user.dbNow).toISOString();
      await tx.execute(
        `INSERT INTO "SellerApplication" (
           id, "userId", status, "shopName", "businessDescription",
           phone, address, "businessLicenseUrl", "createdAt", "updatedAt"
         ) VALUES (
           $1, $2, 'PENDING'::"SellerApplicationStatus", $3, $4,
           $5, $6, $7, $8::timestamp, $8::timestamp
         )`,
        applicationId,
        principal.sub,
        shopName,
        businessDescription,
        phone,
        address,
        businessLicenseUrl,
        nowIso,
      );

      const event: IntegrationEvent = {
        eventId: randomUUID(),
        eventName: 'seller.application.updated',
        schemaVersion: 1,
        occurredAt: nowIso,
        producer: 'auth',
        aggregateId: applicationId,
        aggregateVersion: 1,
        correlationId: UUID_REGEX.test(correlationId)
          ? correlationId
          : randomUUID(),
        payload: {
          applicationId,
          userId: principal.sub,
          shopName,
          status: 'PENDING',
          rejectionReason: null,
          updatedAt: nowIso,
        },
      };
      await enqueueEvent(tx, event);
    });

    const created = await this.prisma.sellerApplication.findUniqueOrThrow({
      where: { id: applicationId },
    });
    return mapApplication(created);
  }

  async getMyApplication(
    principal: Principal,
  ): Promise<SellerApplicationResponse> {
    const application = await this.prisma.sellerApplication.findFirst({
      where: { userId: principal.sub },
      orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
    });
    if (!application) {
      throw new NotFoundException('No seller application found');
    }
    return mapApplication(application);
  }

  async listApplications(
    principal: Principal,
    query: ListSellerApplicationsQuery,
  ): Promise<SellerApplicationPageResponse> {
    if (principal.role !== 'ADMIN') {
      throw new ForbiddenException('Admin access required');
    }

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

    const where: Prisma.SellerApplicationWhereInput = {};
    if (
      query?.status !== undefined &&
      query?.status !== null &&
      query?.status !== ''
    ) {
      if (
        typeof query.status !== 'string' ||
        !Object.values(SellerApplicationStatus).includes(
          query.status as SellerApplicationStatus,
        )
      ) {
        throw new BadRequestException(
          `Invalid status filter: ${typeof query.status === 'string' ? query.status : typeof query.status}`,
        );
      }
      where.status = query.status as SellerApplicationStatus;
    }

    const [items, total] = await Promise.all([
      this.prisma.sellerApplication.findMany({
        where,
        orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
        skip: (page - 1) * pageSize,
        take: pageSize,
      }),
      this.prisma.sellerApplication.count({ where }),
    ]);

    return {
      items: items.map(mapApplication),
      page,
      pageSize,
      total,
    };
  }

  async reviewApplication(
    applicationId: string,
    adminPrincipal: Principal,
    body: ReviewSellerApplicationInput,
    correlationId: string,
  ): Promise<SellerApplicationResponse> {
    if (adminPrincipal.role !== 'ADMIN') {
      throw new ForbiddenException('Admin access required');
    }

    if (body?.status !== 'APPROVED' && body?.status !== 'REJECTED') {
      throw new BadRequestException('status must be APPROVED or REJECTED');
    }

    let rejectionReason: string | null = null;
    if (body.status === 'REJECTED') {
      rejectionReason = assertTrimmedText(
        body.rejectionReason,
        'rejectionReason',
        1,
        500,
      );
    }

    let adminNote: string | null = null;
    if (body.adminNote !== undefined) {
      if (typeof body.adminNote !== 'string') {
        throw new BadRequestException('adminNote must be a string');
      }
      const trimmed = body.adminNote.trim();
      if (trimmed.length > 500) {
        throw new BadRequestException(
          'adminNote must be at most 500 characters',
        );
      }
      adminNote = trimmed.length > 0 ? trimmed : null;
    }

    await this.db.transaction(async (tx) => {
      const rows = await tx.query<{
        id: string;
        userId: string;
        status: SellerApplicationStatus;
        shopName: string;
        reviewedBy: string | null;
        dbNow: string;
      }>(
        `SELECT
           id,
           "userId",
           status,
           "shopName",
           "reviewedBy",
           to_char(timezone('UTC', now()), 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "dbNow"
         FROM "SellerApplication"
         WHERE id = $1
         FOR UPDATE`,
        applicationId,
      );

      const app = rows[0];
      if (!app) {
        throw new NotFoundException('Seller application not found');
      }

      if (app.status !== 'PENDING') {
        if (
          app.status === body.status &&
          app.reviewedBy === adminPrincipal.sub
        ) {
          return;
        }
        throw new ConflictException(
          'Seller application has already been reviewed',
        );
      }

      const nowIso = new Date(app.dbNow).toISOString();
      await tx.execute(
        `UPDATE "SellerApplication"
         SET status = $1::"SellerApplicationStatus",
             "adminNote" = $2,
             "rejectionReason" = $3,
             "reviewedBy" = $4,
             "reviewedAt" = $5::timestamp,
             "updatedAt" = $5::timestamp
         WHERE id = $6`,
        body.status,
        adminNote,
        body.status === 'REJECTED' ? rejectionReason : null,
        adminPrincipal.sub,
        nowIso,
        app.id,
      );

      if (body.status === 'APPROVED') {
        await tx.execute(
          `UPDATE "User"
           SET role = 'SELLER'::"UserRole",
               "updatedAt" = timezone('UTC', now())
           WHERE id = $1
             AND role = 'USER'::"UserRole"`,
          app.userId,
        );
      }

      const event: IntegrationEvent = {
        eventId: randomUUID(),
        eventName: 'seller.application.updated',
        schemaVersion: 1,
        occurredAt: nowIso,
        producer: 'auth',
        aggregateId: app.id,
        aggregateVersion: 2,
        correlationId: UUID_REGEX.test(correlationId)
          ? correlationId
          : randomUUID(),
        payload: {
          applicationId: app.id,
          userId: app.userId,
          shopName: app.shopName,
          status: body.status,
          rejectionReason: body.status === 'REJECTED' ? rejectionReason : null,
          updatedAt: nowIso,
        },
      };
      await enqueueEvent(tx, event);
    });

    const updated = await this.prisma.sellerApplication.findUniqueOrThrow({
      where: { id: applicationId },
    });
    return mapApplication(updated);
  }
}
