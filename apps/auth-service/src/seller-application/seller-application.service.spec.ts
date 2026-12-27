import { describe, expect, it, vi, beforeEach } from 'vitest';
import { randomUUID } from 'node:crypto';
import {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  NotFoundException,
} from '@nestjs/common';
import { SellerApplicationStatus } from '@prisma/client/auth/index.js';
import { SellerApplicationService } from './seller-application.service.js';

describe('SellerApplicationService', () => {
  const user = { sub: randomUUID(), role: 'USER', type: 'access', exp: 9999999999 } as const;
  const seller = { sub: randomUUID(), role: 'SELLER', type: 'access', exp: 9999999999 } as const;
  const admin = { sub: randomUUID(), role: 'ADMIN', type: 'access', exp: 9999999999 } as const;
  const appId = randomUUID();
  const now = new Date('2026-12-28T02:00:00.000Z');
  const validInput = {
    shopName: 'Minh Khoa Vintage',
    businessDescription: 'Chuyên mua bán đồng hồ và máy ảnh cổ chính hãng.',
    phone: '0901234567',
    address: '123 Nguyễn Huệ, Quận 1, TP.HCM',
    businessLicenseUrl: 'https://res.cloudinary.com/demo/image/upload/gpkd.jpg',
  };

  let mockDb: any;
  let mockPrisma: any;
  let service: SellerApplicationService;

  beforeEach(() => {
    mockDb = { transaction: vi.fn() };
    mockPrisma = {
      sellerApplication: {
        findUniqueOrThrow: vi.fn(),
        findFirst: vi.fn(),
        findMany: vi.fn(),
        count: vi.fn(),
      },
    };
    service = new SellerApplicationService(mockDb, mockPrisma);
  });

  it('rejects submitApplication from non-USER role with 403', async () => {
    await expect(
      service.submitApplication(seller, validInput, randomUUID()),
    ).rejects.toBeInstanceOf(ForbiddenException);
  });

  it('rejects invalid businessLicenseUrl with 400', async () => {
    await expect(
      service.submitApplication(
        user,
        { ...validInput, businessLicenseUrl: 'ftp://bad.test/doc.jpg' },
        randomUUID(),
      ),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('rejects duplicate pending application with 409', async () => {
    mockDb.transaction.mockImplementationOnce(async (cb: any) =>
      cb({
        query: vi
          .fn()
          .mockResolvedValueOnce([{ id: user.sub, role: 'USER', dbNow: now.toISOString() }])
          .mockResolvedValueOnce([{ id: appId }]),
        execute: vi.fn(),
      }),
    );

    await expect(
      service.submitApplication(user, validInput, randomUUID()),
    ).rejects.toBeInstanceOf(ConflictException);
  });

  it('creates PENDING application and enqueues seller.application.updated event', async () => {
    const executed: Array<{ sql: string; values: unknown[] }> = [];
    mockDb.transaction.mockImplementationOnce(async (cb: any) =>
      cb({
        query: vi
          .fn()
          .mockResolvedValueOnce([{ id: user.sub, role: 'USER', dbNow: now.toISOString() }])
          .mockResolvedValueOnce([]),
        execute: vi.fn(async (sql: string, ...values: unknown[]) => {
          executed.push({ sql, values });
        }),
      }),
    );
    mockPrisma.sellerApplication.findUniqueOrThrow.mockResolvedValueOnce({
      id: appId,
      userId: user.sub,
      status: SellerApplicationStatus.PENDING,
      ...validInput,
      adminNote: null,
      rejectionReason: null,
      reviewedBy: null,
      reviewedAt: null,
      createdAt: now,
      updatedAt: now,
    });

    const res = await service.submitApplication(user, validInput, randomUUID());
    expect(res.status).toBe('PENDING');
    expect(executed).toHaveLength(2);
    expect(executed[1].values[3]).toBe('auth_exchange');
    expect(executed[1].values[4]).toBe('seller.application.updated');
  });

  it('getMyApplication returns 404 when none exists', async () => {
    mockPrisma.sellerApplication.findFirst.mockResolvedValueOnce(null);
    await expect(service.getMyApplication(user)).rejects.toBeInstanceOf(
      NotFoundException,
    );
  });

  it('listApplications forbids non-ADMIN and filters by status', async () => {
    await expect(service.listApplications(user, {})).rejects.toBeInstanceOf(
      ForbiddenException,
    );

    mockPrisma.sellerApplication.findMany.mockResolvedValueOnce([]);
    mockPrisma.sellerApplication.count.mockResolvedValueOnce(0);
    const res = await service.listApplications(admin, {
      status: 'PENDING',
      page: '1',
      pageSize: '10',
    });
    expect(res.total).toBe(0);
    expect(mockPrisma.sellerApplication.findMany).toHaveBeenCalledWith(
      expect.objectContaining({ where: { status: 'PENDING' } }),
    );
  });

  it('reviewApplication APPROVED upgrades User role to SELLER and emits event', async () => {
    const executed: Array<{ sql: string; values: unknown[] }> = [];
    mockDb.transaction.mockImplementationOnce(async (cb: any) =>
      cb({
        query: vi.fn().mockResolvedValueOnce([
          {
            id: appId,
            userId: user.sub,
            status: SellerApplicationStatus.PENDING,
            shopName: validInput.shopName,
            reviewedBy: null,
            dbNow: now.toISOString(),
          },
        ]),
        execute: vi.fn(async (sql: string, ...values: unknown[]) => {
          executed.push({ sql, values });
        }),
      }),
    );
    mockPrisma.sellerApplication.findUniqueOrThrow.mockResolvedValueOnce({
      id: appId,
      userId: user.sub,
      status: SellerApplicationStatus.APPROVED,
      ...validInput,
      adminNote: 'Hợp lệ',
      rejectionReason: null,
      reviewedBy: admin.sub,
      reviewedAt: now,
      createdAt: now,
      updatedAt: now,
    });

    const res = await service.reviewApplication(
      appId,
      admin,
      { status: 'APPROVED', adminNote: 'Hợp lệ' },
      randomUUID(),
    );

    expect(res.status).toBe('APPROVED');
    expect(executed).toHaveLength(3);
    expect(executed[1].sql).toContain("role = 'SELLER'");
    expect(executed[2].values[4]).toBe('seller.application.updated');
  });

  it('reviewApplication REJECTED requires rejectionReason', async () => {
    await expect(
      service.reviewApplication(appId, admin, { status: 'REJECTED' }, randomUUID()),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('reviewApplication returns idempotently on same decision by same admin and throws 409 on conflict', async () => {
    mockDb.transaction.mockImplementationOnce(async (cb: any) =>
      cb({
        query: vi.fn().mockResolvedValueOnce([
          {
            id: appId,
            userId: user.sub,
            status: SellerApplicationStatus.APPROVED,
            shopName: validInput.shopName,
            reviewedBy: admin.sub,
            dbNow: now.toISOString(),
          },
        ]),
        execute: vi.fn(),
      }),
    );
    mockPrisma.sellerApplication.findUniqueOrThrow.mockResolvedValueOnce({
      id: appId,
      userId: user.sub,
      status: SellerApplicationStatus.APPROVED,
      ...validInput,
      adminNote: null,
      rejectionReason: null,
      reviewedBy: admin.sub,
      reviewedAt: now,
      createdAt: now,
      updatedAt: now,
    });
    const idem = await service.reviewApplication(
      appId,
      admin,
      { status: 'APPROVED' },
      randomUUID(),
    );
    expect(idem.status).toBe('APPROVED');

    mockDb.transaction.mockImplementationOnce(async (cb: any) =>
      cb({
        query: vi.fn().mockResolvedValueOnce([
          {
            id: appId,
            userId: user.sub,
            status: SellerApplicationStatus.APPROVED,
            shopName: validInput.shopName,
            reviewedBy: admin.sub,
            dbNow: now.toISOString(),
          },
        ]),
        execute: vi.fn(),
      }),
    );
    await expect(
      service.reviewApplication(
        appId,
        admin,
        { status: 'REJECTED', rejectionReason: 'Sai giấy tờ' },
        randomUUID(),
      ),
    ).rejects.toBeInstanceOf(ConflictException);
  });
});
