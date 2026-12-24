import { describe, it, expect, beforeEach, vi } from 'vitest';
import {
  BadRequestException,
  UnauthorizedException,
  ForbiddenException,
  NotFoundException,
  ConflictException,
} from '@nestjs/common';
import { UsersService } from './users.service.js';
import type { PrismaService } from '../prisma/prisma.service.js';
import { ServiceHandlers } from '../service-handlers.js';
import { HttpHandlers, EventHandlers } from '../../../../libs/common/src/index.js';

describe('UsersService (Unit Tests)', () => {
  let service: UsersService;
  let mockPrisma: {
    user: {
      findUnique: ReturnType<typeof vi.fn>;
      findMany: ReturnType<typeof vi.fn>;
      update: ReturnType<typeof vi.fn>;
      create: ReturnType<typeof vi.fn>;
      count: ReturnType<typeof vi.fn>;
    };
    refreshToken: {
      updateMany: ReturnType<typeof vi.fn>;
    };
    $transaction: ReturnType<typeof vi.fn>;
    $queryRaw: ReturnType<typeof vi.fn>;
  };

  const sampleDbUser = {
    id: '10000000-0000-4000-8000-000000000001',
    email: 'test@auction.test',
    password: '$2a$10$hashedpasswordstring',
    googleId: 'google-oauth-sub-12345',
    name: 'Test User',
    avatarUrl: 'https://example.com/avatar.png',
    role: 'USER' as const,
    provider: 'LOCAL' as const,
    isActive: true,
    isEmailVerified: true,
    createdAt: new Date('2026-01-01T00:00:00.000Z'),
    updatedAt: new Date('2026-01-02T00:00:00.000Z'),
  };

  const sampleAdmin = {
    ...sampleDbUser,
    id: '10000000-0000-4000-8000-000000000009',
    email: 'admin@auction.test',
    role: 'ADMIN' as const,
  };

  beforeEach(() => {
    mockPrisma = {
      user: {
        findUnique: vi.fn(),
        findMany: vi.fn(),
        update: vi.fn(),
        create: vi.fn(),
        count: vi.fn(),
      },
      refreshToken: {
        updateMany: vi.fn().mockResolvedValue({ count: 0 }),
      },
      $transaction: vi.fn((fn: (tx: typeof mockPrisma) => unknown) => fn(mockPrisma)),
      $queryRaw: vi.fn().mockResolvedValue([]),
    };
    service = new UsersService(mockPrisma as unknown as PrismaService);
  });

  describe('getProfile', () => {
    it('returns public profile and strips sensitive fields', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);

      const result = await service.getProfile(sampleDbUser.id);

      expect(result).toEqual({
        id: sampleDbUser.id,
        email: 'test@auction.test',
        name: 'Test User',
        role: 'USER',
        avatarUrl: 'https://example.com/avatar.png',
        isActive: true,
      });

      // Verify sensitive fields are not in the response
      expect((result as Record<string, unknown>).password).toBeUndefined();
      expect((result as Record<string, unknown>).googleId).toBeUndefined();
      expect((result as Record<string, unknown>).provider).toBeUndefined();
    });

    it('throws 401 UnauthorizedException if user is inactive', async () => {
      mockPrisma.user.findUnique.mockResolvedValue({
        ...sampleDbUser,
        isActive: false,
      });

      await expect(service.getProfile(sampleDbUser.id)).rejects.toThrow(
        UnauthorizedException,
      );
    });

    it('throws 401 UnauthorizedException if user does not exist', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(null);

      await expect(service.getProfile('non-existent-id')).rejects.toThrow(
        UnauthorizedException,
      );
    });
  });

  describe('updateProfile', () => {
    it('updates name and avatarUrl successfully', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);
      mockPrisma.user.update.mockResolvedValue({
        ...sampleDbUser,
        name: 'New Name',
        avatarUrl: 'https://newdomain.com/avatar.jpg',
      });

      const result = await service.updateProfile(sampleDbUser.id, {
        name: 'New Name',
        avatarUrl: 'https://newdomain.com/avatar.jpg',
      });

      expect(mockPrisma.user.update).toHaveBeenCalledWith({
        where: { id: sampleDbUser.id },
        data: {
          name: 'New Name',
          avatarUrl: 'https://newdomain.com/avatar.jpg',
        },
      });

      expect(result).toEqual({
        id: sampleDbUser.id,
        email: 'test@auction.test',
        name: 'New Name',
        role: 'USER',
        avatarUrl: 'https://newdomain.com/avatar.jpg',
        isActive: true,
      });
      expect((result as Record<string, unknown>).password).toBeUndefined();
    });

    it('allows setting avatarUrl to null', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);
      mockPrisma.user.update.mockResolvedValue({
        ...sampleDbUser,
        avatarUrl: null,
      });

      const result = await service.updateProfile(sampleDbUser.id, {
        avatarUrl: null,
      });

      expect(mockPrisma.user.update).toHaveBeenCalledWith({
        where: { id: sampleDbUser.id },
        data: { avatarUrl: null },
      });
      expect(result.avatarUrl).toBeNull();
    });

    it('throws 400 BadRequestException if request body is empty', async () => {
      await expect(
        service.updateProfile(sampleDbUser.id, {} as unknown as { name?: string }),
      ).rejects.toThrow(BadRequestException);

      await expect(
        service.updateProfile(sampleDbUser.id, null as unknown as { name?: string }),
      ).rejects.toThrow(BadRequestException);
    });

    it('throws 400 BadRequestException if name is empty or only whitespace', async () => {
      await expect(
        service.updateProfile(sampleDbUser.id, { name: '' }),
      ).rejects.toThrow(BadRequestException);

      await expect(
        service.updateProfile(sampleDbUser.id, { name: '   ' }),
      ).rejects.toThrow(BadRequestException);
    });

    it('throws 400 BadRequestException if name exceeds 100 characters', async () => {
      const longName = 'A'.repeat(101);
      await expect(
        service.updateProfile(sampleDbUser.id, { name: longName }),
      ).rejects.toThrow(BadRequestException);
    });

    it('throws 400 BadRequestException if avatarUrl exceeds 2048 characters', async () => {
      const longUrl = 'https://example.com/' + 'x'.repeat(2040);
      await expect(
        service.updateProfile(sampleDbUser.id, { avatarUrl: longUrl }),
      ).rejects.toThrow(BadRequestException);
    });

    it('throws 400 BadRequestException if avatarUrl is not a valid http/https URL', async () => {
      await expect(
        service.updateProfile(sampleDbUser.id, {
          avatarUrl: 'javascript:alert(1)',
        }),
      ).rejects.toThrow(BadRequestException);

      await expect(
        service.updateProfile(sampleDbUser.id, { avatarUrl: 'ftp://files/a.png' }),
      ).rejects.toThrow(BadRequestException);

      await expect(
        service.updateProfile(sampleDbUser.id, { avatarUrl: 'not-a-url' }),
      ).rejects.toThrow(BadRequestException);
    });

    it('throws 401 UnauthorizedException if user to update is inactive', async () => {
      mockPrisma.user.findUnique.mockResolvedValue({
        ...sampleDbUser,
        isActive: false,
      });

      await expect(
        service.updateProfile(sampleDbUser.id, { name: 'Updated' }),
      ).rejects.toThrow(UnauthorizedException);
    });

    it('throws 401 UnauthorizedException if user to update does not exist', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(null);

      await expect(
        service.updateProfile('unknown-id', { name: 'Updated' }),
      ).rejects.toThrow(UnauthorizedException);
    });
  });

  describe('updateUserRole [AUTH-02]', () => {
    it('successfully updates user role from USER to SELLER', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);
      mockPrisma.user.update.mockResolvedValue({
        ...sampleDbUser,
        role: 'SELLER',
      });

      const result = await service.updateUserRole(
        sampleAdmin.id,
        sampleDbUser.id,
        'SELLER',
      );

      expect(mockPrisma.user.update).toHaveBeenCalledWith({
        where: { id: sampleDbUser.id },
        data: { role: 'SELLER' },
      });
      expect(result.role).toBe('SELLER');
      expect((result as Record<string, unknown>).password).toBeUndefined();
    });

    it('successfully promotes a user to ADMIN', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);
      mockPrisma.user.update.mockResolvedValue({
        ...sampleDbUser,
        role: 'ADMIN',
      });

      const result = await service.updateUserRole(
        sampleAdmin.id,
        sampleDbUser.id,
        'ADMIN',
      );

      expect(result.role).toBe('ADMIN');
    });

    it('throws 400 BadRequestException for invalid role', async () => {
      await expect(
        service.updateUserRole(
          sampleAdmin.id,
          sampleDbUser.id,
          'SUPERADMIN' as unknown as 'USER',
        ),
      ).rejects.toThrow(BadRequestException);
    });

    it('throws 404 NotFoundException if target user does not exist', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(null);

      await expect(
        service.updateUserRole(
          sampleAdmin.id,
          'non-existent-user',
          'SELLER',
        ),
      ).rejects.toThrow(NotFoundException);
    });

    it('throws 409 ConflictException if admin attempts to demote own role', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleAdmin);

      await expect(
        service.updateUserRole(
          sampleAdmin.id,
          sampleAdmin.id,
          'USER',
        ),
      ).rejects.toThrow(ConflictException);

      await expect(
        service.updateUserRole(
          sampleAdmin.id,
          sampleAdmin.id,
          'SELLER',
        ),
      ).rejects.toThrow(ConflictException);
    });

    it('allows admin setting own role to ADMIN (no-op)', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleAdmin);
      mockPrisma.user.update.mockResolvedValue(sampleAdmin);

      const result = await service.updateUserRole(
        sampleAdmin.id,
        sampleAdmin.id,
        'ADMIN',
      );

      expect(result.role).toBe('ADMIN');
    });

    it('throws 409 ConflictException when attempting to demote the last remaining admin', async () => {
      const targetAdmin = {
        ...sampleDbUser,
        id: '20000000-0000-4000-8000-000000000002',
        role: 'ADMIN' as const,
      };
      mockPrisma.user.findUnique.mockResolvedValue(targetAdmin);
      // Only 1 admin in the system
      mockPrisma.user.count.mockResolvedValue(1);

      await expect(
        service.updateUserRole(
          sampleAdmin.id,
          targetAdmin.id,
          'SELLER',
        ),
      ).rejects.toThrow(ConflictException);

      expect(mockPrisma.$transaction).toHaveBeenCalledTimes(1);
      expect(mockPrisma.$queryRaw).toHaveBeenCalledTimes(1);
      expect(mockPrisma.user.count).toHaveBeenCalledWith({
        where: { role: 'ADMIN', isActive: true },
      });
    });

    it('allows demoting an admin if another admin exists (adminCount > 1)', async () => {
      const targetAdmin = {
        ...sampleDbUser,
        id: '20000000-0000-4000-8000-000000000002',
        role: 'ADMIN' as const,
      };
      mockPrisma.user.findUnique.mockResolvedValue(targetAdmin);
      mockPrisma.user.count.mockResolvedValue(2);
      mockPrisma.user.update.mockResolvedValue({
        ...targetAdmin,
        role: 'SELLER',
      });

      const result = await service.updateUserRole(
        sampleAdmin.id,
        targetAdmin.id,
        'SELLER',
      );

      expect(result.role).toBe('SELLER');
    });
  });

  describe('getContactById [EXT-03]', () => {
    it('returns active contact payload and strips sensitive fields', async () => {
      mockPrisma.user.findUnique.mockResolvedValue({
        id: sampleDbUser.id,
        email: sampleDbUser.email,
        name: sampleDbUser.name,
        isActive: true,
      });

      const result = await service.getContactById(sampleDbUser.id);

      expect(mockPrisma.user.findUnique).toHaveBeenCalledWith({
        where: { id: sampleDbUser.id },
        select: { id: true, email: true, name: true, isActive: true },
      });
      expect(result).toEqual({
        id: sampleDbUser.id,
        email: 'test@auction.test',
        name: 'Test User',
        isActive: true,
      });
      expect((result as Record<string, unknown>).password).toBeUndefined();
      expect((result as Record<string, unknown>).googleId).toBeUndefined();
      expect((result as Record<string, unknown>).role).toBeUndefined();
    });

    it('returns isActive: false instead of throwing for inactive users', async () => {
      mockPrisma.user.findUnique.mockResolvedValue({
        id: sampleDbUser.id,
        email: sampleDbUser.email,
        name: sampleDbUser.name,
        isActive: false,
      });

      const result = await service.getContactById(sampleDbUser.id);
      expect(result).toEqual({
        id: sampleDbUser.id,
        email: 'test@auction.test',
        name: 'Test User',
        isActive: false,
      });
    });

    it('throws 404 NotFoundException if target user does not exist', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(null);

      await expect(service.getContactById('missing-user-id')).rejects.toThrow(
        NotFoundException,
      );
    });
  });

  describe('ServiceHandlers integration', () => {
    it('registers GET/PATCH /api/auth/me and PATCH /api/admin/users/:id/role operations', async () => {
      const http = new HttpHandlers();
      const events = new EventHandlers();
      const handlers = new ServiceHandlers(http, events, service);

      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);
      mockPrisma.user.update.mockResolvedValue({
        ...sampleDbUser,
        name: 'Handled Name',
      });

      handlers.onModuleInit();

      const getHandler = http.get('auth_get__api_auth_me');
      const patchHandler = http.get('auth_patch__api_auth_me');
      const adminRoleHandler = http.get('auth_patch__api_admin_users_id_role');
      const contactHandler = http.get('auth_get__internal_auth_users_id_contact');
      const adminRecipientsHandler = http.get(
        'auth_get__internal_auth_notification_admin-recipients',
      );

      expect(getHandler).toBeDefined();
      expect(patchHandler).toBeDefined();
      expect(adminRoleHandler).toBeDefined();
      expect(contactHandler).toBeDefined();
      expect(adminRecipientsHandler).toBeDefined();

      mockPrisma.user.findMany.mockResolvedValueOnce([{ id: sampleAdmin.id }]);
      const recipientsRes = await adminRecipientsHandler!(
        {} as unknown as Parameters<typeof adminRecipientsHandler>[0],
      );
      expect(recipientsRes).toEqual({ userIds: [sampleAdmin.id] });

      mockPrisma.user.findUnique.mockResolvedValueOnce({
        id: sampleDbUser.id,
        email: sampleDbUser.email,
        name: sampleDbUser.name,
        isActive: true,
      });
      const contactRes = await contactHandler!({
        params: { id: sampleDbUser.id },
      } as unknown as Parameters<typeof contactHandler>[0]);
      expect(contactRes).toEqual({
        id: sampleDbUser.id,
        email: sampleDbUser.email,
        name: sampleDbUser.name,
        isActive: true,
      });

      // GET calls
      const getRes = await getHandler!({
        principal: { sub: sampleDbUser.id, role: 'USER', type: 'access' },
      } as unknown as Parameters<typeof getHandler>[0]);
      expect(getRes).toEqual(expect.objectContaining({ name: 'Test User' }));

      // Missing principal throws 401
      await expect(
        getHandler!({} as unknown as Parameters<typeof getHandler>[0]),
      ).rejects.toThrow(UnauthorizedException);

      // PATCH calls
      const patchRes = await patchHandler!({
        principal: { sub: sampleDbUser.id, role: 'USER', type: 'access' },
        body: { name: 'Handled Name' },
      } as unknown as Parameters<typeof patchHandler>[0]);
      expect(patchRes).toEqual(expect.objectContaining({ name: 'Handled Name' }));

      // Missing principal on PATCH throws 401
      await expect(
        patchHandler!({
          body: { name: 'Handled Name' },
        } as unknown as Parameters<typeof patchHandler>[0]),
      ).rejects.toThrow(UnauthorizedException);

      // Admin role update calls
      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);
      mockPrisma.user.update.mockResolvedValue({
        ...sampleDbUser,
        role: 'SELLER',
      });

      const adminRoleRes = await adminRoleHandler!({
        principal: { sub: sampleAdmin.id, role: 'ADMIN', type: 'access' },
        params: { id: sampleDbUser.id },
        body: { role: 'SELLER' },
      } as unknown as Parameters<typeof adminRoleHandler>[0]);
      expect(adminRoleRes).toEqual(expect.objectContaining({ role: 'SELLER' }));

      // Non-admin calling admin endpoint throws 403 ForbiddenException
      await expect(
        adminRoleHandler!({
          principal: { sub: sampleDbUser.id, role: 'USER', type: 'access' },
          params: { id: sampleDbUser.id },
          body: { role: 'SELLER' },
        } as unknown as Parameters<typeof adminRoleHandler>[0]),
      ).rejects.toThrow(ForbiddenException);

      await expect(
        adminRoleHandler!({
          principal: { sub: sampleDbUser.id, role: 'SELLER', type: 'access' },
          params: { id: sampleDbUser.id },
          body: { role: 'SELLER' },
        } as unknown as Parameters<typeof adminRoleHandler>[0]),
      ).rejects.toThrow(ForbiddenException);

      // Missing principal throws 401 UnauthorizedException
      await expect(
        adminRoleHandler!({
          params: { id: sampleDbUser.id },
          body: { role: 'SELLER' },
        } as unknown as Parameters<typeof adminRoleHandler>[0]),
      ).rejects.toThrow(UnauthorizedException);
    });
  });

  describe('listUsers & updateUserStatus', () => {
    it('lists paginated users with role, isActive, isEmailVerified, and search filters', async () => {
      mockPrisma.user.findMany.mockResolvedValue([sampleDbUser]);
      mockPrisma.user.count.mockResolvedValue(1);

      const result = await service.listUsers({
        page: '2',
        pageSize: '10',
        search: 'test@auction.test',
        role: 'USER',
        isActive: 'true',
        isEmailVerified: 'true',
      });

      expect(mockPrisma.user.findMany).toHaveBeenCalledWith({
        where: {
          role: 'USER',
          isActive: true,
          isEmailVerified: true,
          OR: [
            { name: { contains: 'test@auction.test', mode: 'insensitive' } },
            { email: { contains: 'test@auction.test', mode: 'insensitive' } },
          ],
        },
        orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
        skip: 10,
        take: 10,
      });
      expect(result).toEqual({
        items: [
          {
            id: sampleDbUser.id,
            email: sampleDbUser.email,
            name: sampleDbUser.name,
            role: 'USER',
            avatarUrl: sampleDbUser.avatarUrl,
            provider: 'LOCAL',
            isActive: true,
            isEmailVerified: true,
            createdAt: '2026-01-01T00:00:00.000Z',
          },
        ],
        page: 2,
        pageSize: 10,
        total: 1,
      });
    });

    it('rejects invalid query filter values with BadRequestException', async () => {
      await expect(service.listUsers({ isActive: 'maybe' })).rejects.toThrow(
        BadRequestException,
      );
      await expect(service.listUsers({ role: 'SUPERUSER' })).rejects.toThrow(
        BadRequestException,
      );
    });

    it('deactivates user and revokes all active refresh tokens', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleDbUser);
      mockPrisma.user.update.mockResolvedValue({ ...sampleDbUser, isActive: false });

      const result = await service.updateUserStatus(
        sampleAdmin.id,
        sampleDbUser.id,
        false,
      );

      expect(result.isActive).toBe(false);
      expect(mockPrisma.refreshToken.updateMany).toHaveBeenCalledWith({
        where: { userId: sampleDbUser.id, isRevoked: false },
        data: { isRevoked: true },
      });
    });

    it('rejects self-deactivation and deactivating last active admin with ConflictException', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(sampleAdmin);
      await expect(
        service.updateUserStatus(sampleAdmin.id, sampleAdmin.id, false),
      ).rejects.toThrow(ConflictException);

      const otherAdmin = {
        ...sampleAdmin,
        id: '20000000-0000-4000-8000-000000000002',
      };
      mockPrisma.user.findUnique.mockResolvedValue(otherAdmin);
      mockPrisma.user.count.mockResolvedValue(1);
      await expect(
        service.updateUserStatus(sampleAdmin.id, otherAdmin.id, false),
      ).rejects.toThrow(ConflictException);
    });

    it('throws NotFoundException when target user does not exist', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(null);
      await expect(
        service.updateUserStatus(sampleAdmin.id, 'missing-id', false),
      ).rejects.toThrow(NotFoundException);
    });
  });

  describe('getPublicProfile', () => {
    it('returns sanitized public profile without email, password, or provider', async () => {
      mockPrisma.user.findUnique.mockResolvedValue({
        id: sampleDbUser.id,
        name: 'Chronos Luxury',
        avatarUrl: 'https://cdn.example.test/chronos.png',
        role: 'SELLER',
        isEmailVerified: true,
        createdAt: new Date('2026-03-15T10:00:00.000Z'),
      });

      const result = await service.getPublicProfile(sampleDbUser.id);

      expect(result).toEqual({
        id: sampleDbUser.id,
        name: 'Chronos Luxury',
        avatarUrl: 'https://cdn.example.test/chronos.png',
        role: 'SELLER',
        isVerified: true,
        joinedAt: '2026-03-15T10:00:00.000Z',
      });
      expect((result as unknown as Record<string, unknown>).email).toBeUndefined();
      expect((result as unknown as Record<string, unknown>).password).toBeUndefined();
      expect((result as unknown as Record<string, unknown>).isActive).toBeUndefined();
    });

    it('rejects malformed UUID with BadRequestException', async () => {
      await expect(service.getPublicProfile('not-a-uuid')).rejects.toThrow(
        BadRequestException,
      );
      expect(mockPrisma.user.findUnique).not.toHaveBeenCalled();
    });

    it('throws NotFoundException when user does not exist', async () => {
      mockPrisma.user.findUnique.mockResolvedValue(null);
      await expect(service.getPublicProfile(sampleDbUser.id)).rejects.toThrow(
        NotFoundException,
      );
    });
  });

  describe('getActiveAdminRecipientIds [P07]', () => {
    it('returns only active ADMIN user UUIDs without PII', async () => {
      const admin1 = '10000000-0000-4000-8000-000000000001';
      const admin2 = '10000000-0000-4000-8000-000000000008';
      mockPrisma.user.findMany.mockResolvedValue([
        { id: admin1 },
        { id: admin2 },
      ]);

      const result = await service.getActiveAdminRecipientIds();

      expect(mockPrisma.user.findMany).toHaveBeenCalledWith({
        where: {
          role: 'ADMIN',
          isActive: true,
        },
        select: {
          id: true,
        },
        orderBy: [{ createdAt: 'asc' }, { id: 'asc' }],
      });
      expect(result).toEqual({ userIds: [admin1, admin2] });
      expect(Object.keys(result)).toEqual(['userIds']);
    });

    it('returns empty userIds array when no active admin exists', async () => {
      mockPrisma.user.findMany.mockResolvedValue([]);

      await expect(service.getActiveAdminRecipientIds()).resolves.toEqual({
        userIds: [],
      });
    });
  });
});
