import {
  Injectable,
  UnauthorizedException,
  BadRequestException,
  NotFoundException,
  ConflictException,
} from '@nestjs/common';
import { Prisma, type User } from '@prisma/client/auth/index.js';
import { PrismaService } from '../prisma/prisma.service.js';

export interface UpdateProfileDto {
  name?: string;
  avatarUrl?: string | null;
}

export interface UserProfile {
  id: string;
  email: string;
  name: string;
  role: 'USER' | 'SELLER' | 'ADMIN';
  avatarUrl: string | null;
  isActive: boolean;
}

export interface UserContact {
  id: string;
  email: string;
  name: string;
  isActive: boolean;
}

export interface AdminNotificationRecipients {
  userIds: string[];
}

export interface PublicUserProfile {
  id: string;
  name: string;
  avatarUrl: string | null;
  role: 'USER' | 'SELLER' | 'ADMIN';
  isVerified: boolean;
  joinedAt: string;
}

export interface AdminUserItem {
  id: string;
  email: string;
  name: string;
  role: 'USER' | 'SELLER' | 'ADMIN';
  avatarUrl: string | null;
  provider: 'LOCAL' | 'GOOGLE';
  isActive: boolean;
  isEmailVerified: boolean;
  createdAt: string;
}

export interface AdminUserPage {
  items: AdminUserItem[];
  page: number;
  pageSize: number;
  total: number;
}

export interface ListUsersQuery {
  page?: unknown;
  pageSize?: unknown;
  search?: unknown;
  role?: unknown;
  isActive?: unknown;
  isEmailVerified?: unknown;
}

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function mapToAdminUser(user: User): AdminUserItem {
  return {
    id: user.id,
    email: user.email,
    name: user.name,
    role: user.role,
    avatarUrl: user.avatarUrl ?? null,
    provider: user.provider,
    isActive: user.isActive,
    isEmailVerified: user.isEmailVerified,
    createdAt: user.createdAt.toISOString(),
  };
}

function parseOptionalBooleanQuery(
  value: unknown,
  fieldName: string,
): boolean | undefined {
  if (value === undefined || value === null || value === '') {
    return undefined;
  }
  if (typeof value === 'boolean') return value;
  if (value === 'true') return true;
  if (value === 'false') return false;
  throw new BadRequestException(`Invalid boolean query parameter: ${fieldName}`);
}

function mapToProfile(user: User): UserProfile {
  return {
    id: user.id,
    email: user.email,
    name: user.name,
    role: user.role,
    avatarUrl: user.avatarUrl ?? null,
    isActive: user.isActive,
  };
}

@Injectable()
export class UsersService {
  constructor(private readonly prisma: PrismaService) {}

  create(data: Prisma.UserCreateInput): Promise<User> {
    return this.prisma.user.create({ data });
  }

  findByEmail(email: string) {
    return this.prisma.user.findUnique({
      where: { email: email.toLowerCase() },
    });
  }

  findById(id: string) {
    return this.prisma.user.findUnique({ where: { id } });
  }

  async getProfile(userId: string): Promise<UserProfile> {
    const user = await this.prisma.user.findUnique({ where: { id: userId } });
    if (!user || !user.isActive) {
      throw new UnauthorizedException('User account is inactive or not found');
    }
    return mapToProfile(user);
  }

  async getContactById(userId: string): Promise<UserContact> {
    const user = await this.prisma.user.findUnique({
      where: { id: userId },
      select: {
        id: true,
        email: true,
        name: true,
        isActive: true,
      },
    });
    if (!user) {
      throw new NotFoundException('User not found');
    }
    return {
      id: user.id,
      email: user.email,
      name: user.name,
      isActive: user.isActive,
    };
  }

  async getActiveAdminRecipientIds(): Promise<AdminNotificationRecipients> {
    const admins = await this.prisma.user.findMany({
      where: {
        role: 'ADMIN',
        isActive: true,
      },
      select: {
        id: true,
      },
      orderBy: [{ createdAt: 'asc' }, { id: 'asc' }],
    });
    return {
      userIds: admins.map((admin) => admin.id),
    };
  }

  async getPublicProfile(userId: string): Promise<PublicUserProfile> {
    if (!UUID_REGEX.test(userId)) {
      throw new BadRequestException('Invalid user id');
    }
    const user = await this.prisma.user.findUnique({
      where: { id: userId },
      select: {
        id: true,
        name: true,
        avatarUrl: true,
        role: true,
        isEmailVerified: true,
        createdAt: true,
      },
    });
    if (!user) {
      throw new NotFoundException('User not found');
    }
    return {
      id: user.id,
      name: user.name,
      avatarUrl: user.avatarUrl ?? null,
      role: user.role,
      isVerified: user.isEmailVerified,
      joinedAt: user.createdAt.toISOString(),
    };
  }

  async updateProfile(
    userId: string,
    body: UpdateProfileDto,
  ): Promise<UserProfile> {
    if (
      !body ||
      typeof body !== 'object' ||
      (body.name === undefined && body.avatarUrl === undefined)
    ) {
      throw new BadRequestException('Request body must contain name or avatarUrl');
    }

    let name: string | undefined;
    if (body.name !== undefined) {
      if (typeof body.name !== 'string') {
        throw new BadRequestException('Name must be a string');
      }
      const trimmed = body.name.trim();
      if (trimmed.length < 1 || trimmed.length > 100) {
        throw new BadRequestException('Name must be between 1 and 100 characters');
      }
      name = trimmed;
    }

    let avatarUrl: string | null | undefined;
    if (body.avatarUrl !== undefined) {
      if (body.avatarUrl === null) {
        avatarUrl = null;
      } else if (typeof body.avatarUrl === 'string') {
        const trimmed = body.avatarUrl.trim();
        if (trimmed.length > 2048) {
          throw new BadRequestException(
            'Avatar URL must be at most 2048 characters',
          );
        }
        try {
          const parsed = new URL(trimmed);
          if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
            throw new Error();
          }
        } catch {
          throw new BadRequestException(
            'Avatar URL must be a valid http or https URL',
          );
        }
        avatarUrl = trimmed;
      } else {
        throw new BadRequestException('Avatar URL must be a string or null');
      }
    }

    const existing = await this.prisma.user.findUnique({
      where: { id: userId },
    });
    if (!existing || !existing.isActive) {
      throw new UnauthorizedException('User account is inactive or not found');
    }

    const updated = await this.prisma.user.update({
      where: { id: userId },
      data: {
        ...(name !== undefined && { name }),
        ...(avatarUrl !== undefined && { avatarUrl }),
      },
    });

    return mapToProfile(updated);
  }

  async updateUserRole(
    adminId: string,
    targetUserId: string,
    newRole: 'USER' | 'SELLER' | 'ADMIN',
  ): Promise<UserProfile> {
    if (!['USER', 'SELLER', 'ADMIN'].includes(newRole)) {
      throw new BadRequestException('Invalid role specified');
    }

    return this.prisma.$transaction(async (tx) => {
      const targetUser = await tx.user.findUnique({
        where: { id: targetUserId },
      });

      if (!targetUser) {
        throw new NotFoundException('User not found');
      }

      // Admin cannot demote their own role
      if (adminId === targetUserId && newRole !== 'ADMIN') {
        throw new ConflictException('Admin cannot demote own role');
      }

      // Cannot demote the last remaining active admin in the system
      if (targetUser.role === 'ADMIN' && targetUser.isActive && newRole !== 'ADMIN') {
        await tx.$queryRaw`SELECT id FROM "User" WHERE role = 'ADMIN'::"UserRole" AND "isActive" = true FOR UPDATE`;
        const adminCount = await tx.user.count({
          where: { role: 'ADMIN', isActive: true },
        });
        if (adminCount <= 1) {
          throw new ConflictException('Cannot demote the last remaining admin');
        }
      }

      const updated = await tx.user.update({
        where: { id: targetUserId },
        data: { role: newRole },
      });

      return mapToProfile(updated);
    });
  }

  async listUsers(query: ListUsersQuery): Promise<AdminUserPage> {
    const parsedPage = Number(query?.page);
    const page =
      Number.isFinite(parsedPage) && parsedPage >= 1 ? Math.floor(parsedPage) : 1;

    const parsedPageSize = Number(query?.pageSize);
    const pageSize =
      Number.isFinite(parsedPageSize) && parsedPageSize >= 1
        ? Math.min(100, Math.floor(parsedPageSize))
        : 20;

    let roleFilter: 'USER' | 'SELLER' | 'ADMIN' | undefined;
    if (query?.role !== undefined && query?.role !== null && query?.role !== '') {
      if (
        typeof query.role !== 'string' ||
        !['USER', 'SELLER', 'ADMIN'].includes(query.role)
      ) {
        const desc = typeof query.role === 'string' ? query.role : typeof query.role;
        throw new BadRequestException(`Invalid role filter: ${desc}`);
      }
      roleFilter = query.role as 'USER' | 'SELLER' | 'ADMIN';
    }

    const isActiveFilter = parseOptionalBooleanQuery(query?.isActive, 'isActive');
    const isEmailVerifiedFilter = parseOptionalBooleanQuery(
      query?.isEmailVerified,
      'isEmailVerified',
    );

    const rawSearch =
      typeof query?.search === 'string' ? query.search.trim().slice(0, 100) : '';

    const where: Prisma.UserWhereInput = {};
    if (roleFilter) where.role = roleFilter;
    if (isActiveFilter !== undefined) where.isActive = isActiveFilter;
    if (isEmailVerifiedFilter !== undefined) {
      where.isEmailVerified = isEmailVerifiedFilter;
    }

    if (rawSearch) {
      const orClauses: Prisma.UserWhereInput[] = [
        { name: { contains: rawSearch, mode: 'insensitive' } },
        { email: { contains: rawSearch, mode: 'insensitive' } },
      ];
      if (UUID_REGEX.test(rawSearch)) {
        orClauses.unshift({ id: rawSearch });
      }
      where.OR = orClauses;
    }

    const [users, total] = await Promise.all([
      this.prisma.user.findMany({
        where,
        orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
        skip: (page - 1) * pageSize,
        take: pageSize,
      }),
      this.prisma.user.count({ where }),
    ]);

    return {
      items: users.map(mapToAdminUser),
      page,
      pageSize,
      total,
    };
  }

  async updateUserStatus(
    adminId: string,
    targetUserId: string,
    isActive: boolean,
  ): Promise<AdminUserItem> {
    if (typeof isActive !== 'boolean') {
      throw new BadRequestException('isActive must be a boolean');
    }

    return this.prisma.$transaction(async (tx) => {
      const targetUser = await tx.user.findUnique({
        where: { id: targetUserId },
      });

      if (!targetUser) {
        throw new NotFoundException('User not found');
      }

      if (adminId === targetUserId && !isActive) {
        throw new ConflictException('Admin cannot deactivate own account');
      }

      if (targetUser.role === 'ADMIN' && targetUser.isActive && !isActive) {
        await tx.$queryRaw`SELECT id FROM "User" WHERE role = 'ADMIN'::"UserRole" AND "isActive" = true FOR UPDATE`;
        const activeAdminCount = await tx.user.count({
          where: { role: 'ADMIN', isActive: true },
        });
        if (activeAdminCount <= 1) {
          throw new ConflictException('Cannot deactivate the last active admin');
        }
      }

      const updated = await tx.user.update({
        where: { id: targetUserId },
        data: { isActive },
      });

      if (!isActive) {
        await tx.refreshToken.updateMany({
          where: { userId: targetUserId, isRevoked: false },
          data: { isRevoked: true },
        });
      }

      return mapToAdminUser(updated);
    });
  }
}
