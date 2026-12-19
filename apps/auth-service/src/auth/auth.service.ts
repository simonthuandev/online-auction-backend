import {
  Injectable,
  UnauthorizedException,
  BadRequestException,
  ConflictException,
} from '@nestjs/common';
import { JwtService } from '@nestjs/jwt';
import { readFileSync } from 'node:fs';
import { createHash, randomUUID } from 'node:crypto';
import bcrypt from 'bcryptjs';
import { Prisma, type User } from '@prisma/client/auth/index.js';
import { PrismaService } from '../prisma/prisma.service.js';
import {
  GoogleOAuthService,
  type GoogleAuthInput,
  type GoogleUserProfile,
} from './google-oauth.service.js';
const hash = (value: string) =>
  createHash('sha256').update(value).digest('hex');
@Injectable()
export class AuthService {
  private readonly jwt = new JwtService();
  private readonly privateKey = readFileSync(
    process.env.JWT_PRIVATE_KEY_PATH!,
    'utf8',
  );
  constructor(
    private readonly db: PrismaService,
    private readonly googleOAuth: GoogleOAuthService,
  ) {}
  async register(body: { email: string; password: string; name: string }) {
    if (Buffer.byteLength(body.password) > 72)
      throw new BadRequestException('Password must be at most 72 UTF-8 bytes');
    const email = body.email.toLowerCase();
    const existing = await this.db.user.findUnique({ where: { email } });
    if (existing) {
      if (existing.provider === 'GOOGLE' && !existing.password) {
        throw new ConflictException(
          'Account already exists with Google. Please sign in with Google.',
        );
      }
      throw new ConflictException('Email is already registered');
    }
    let user: User;
    try {
      user = await this.db.user.create({
        data: {
          email,
          password: await bcrypt.hash(body.password, 10),
          name: body.name,
        },
      });
    } catch (error) {
      if ((error as { code?: string })?.code === 'P2002') {
        const raced = await this.db.user.findUnique({ where: { email } });
        if (raced && raced.provider === 'GOOGLE' && !raced.password) {
          throw new ConflictException(
            'Account already exists with Google. Please sign in with Google.',
          );
        }
        throw new ConflictException('Email is already registered');
      }
      throw error;
    }
    return {
      id: user.id,
      email: user.email,
      name: user.name,
      role: user.role,
      avatarUrl: user.avatarUrl,
      isActive: user.isActive,
    };
  }
  async login(body: { email: string; password: string }) {
    const user = await this.db.user.findUnique({
      where: { email: body.email.toLowerCase() },
    });
    if (!user || !user.isActive) {
      throw new UnauthorizedException('Invalid credentials');
    }
    if (!user.password) {
      if (user.provider === 'GOOGLE') {
        throw new UnauthorizedException(
          'This account uses Google Sign-In. Please continue with Google.',
        );
      }
      throw new UnauthorizedException('Invalid credentials');
    }
    if (!(await bcrypt.compare(body.password, user.password))) {
      throw new UnauthorizedException('Invalid credentials');
    }
    return this.db.$transaction((tx) => this.issue(tx, user, randomUUID()));
  }
  async loginWithGoogle(input: GoogleAuthInput) {
    const profile = await this.googleOAuth.authenticate(input);
    // Retry once in a fresh transaction: PostgreSQL aborts the current transaction on P2002.
    try {
      return await this.resolveAndIssueGoogleLogin(profile);
    } catch (error) {
      if ((error as { code?: string })?.code === 'P2002') {
        return this.resolveAndIssueGoogleLogin(profile);
      }
      throw error;
    }
  }
  private resolveAndIssueGoogleLogin(profile: GoogleUserProfile) {
    return this.db.$transaction(async (tx) => {
      let user = await tx.user.findUnique({
        where: { googleId: profile.googleId },
      });
      if (user && !user.isActive) {
        throw new UnauthorizedException('User account is inactive');
      }
      if (!user) {
        const existingByEmail = await tx.user.findUnique({
          where: { email: profile.email },
        });
        if (existingByEmail) {
          if (!existingByEmail.isActive) {
            throw new UnauthorizedException('User account is inactive');
          }
          if (
            existingByEmail.googleId &&
            existingByEmail.googleId !== profile.googleId
          ) {
            throw new ConflictException(
              'Email is already linked to another Google account',
            );
          }
          user = await tx.user.update({
            where: { id: existingByEmail.id },
            data: {
              googleId: profile.googleId,
              isEmailVerified: true,
              ...(existingByEmail.avatarUrl
                ? {}
                : { avatarUrl: profile.avatarUrl }),
            },
          });
        } else {
          user = await tx.user.create({
            data: {
              email: profile.email,
              name: profile.name,
              avatarUrl: profile.avatarUrl,
              password: null,
              provider: 'GOOGLE',
              googleId: profile.googleId,
              role: 'USER',
              isEmailVerified: true,
              isActive: true,
            },
          });
        }
      }
      return this.issue(tx, user, randomUUID());
    });
  }
  private verifyRefresh(token: string) {
    try {
      const payload = this.jwt.verify<{
        sub: string;
        jti: string;
        type: string;
      }>(token, {
        secret: process.env.JWT_REFRESH_SECRET,
        algorithms: ['HS256'],
        issuer: process.env.JWT_ISSUER,
        audience: 'online-auction-refresh',
      });
      if (payload.type !== 'refresh' || !payload.jti || !payload.sub)
        throw Error();
      return payload;
    } catch {
      throw new UnauthorizedException('Invalid refresh token');
    }
  }
  async refresh(token: string) {
    const claims = this.verifyRefresh(token);
    const tokens = await this.db.$transaction(async (tx) => {
      // A user lock serializes refresh/logout, including newly inserted family members.
      await tx.$queryRaw`SELECT id FROM "User" WHERE id=${claims.sub} FOR UPDATE`;
      // Lock serializes rotation, reuse detection and family revocation for concurrent requests.
      await tx.$queryRaw`SELECT id FROM "RefreshToken" WHERE "tokenHash"=${hash(token)} FOR UPDATE`;
      const row = await tx.refreshToken.findUnique({
        where: { tokenHash: hash(token) },
        include: { user: true },
      });
      if (
        !row ||
        row.jti !== claims.jti ||
        row.userId !== claims.sub ||
        row.expiresAt <= new Date() ||
        !row.user.isActive
      )
        return null;
      if (row.isRevoked) {
        await tx.refreshToken.updateMany({
          where: { familyId: row.familyId },
          data: { isRevoked: true },
        });
        return null;
      }
      await tx.refreshToken.update({
        where: { id: row.id },
        data: { isRevoked: true },
      });
      return this.issue(tx, row.user, row.familyId);
    });
    if (!tokens)
      throw new UnauthorizedException('Invalid or reused refresh token');
    return tokens;
  }
  async logout(token: string) {
    const claims = this.verifyRefresh(token);
    await this.db.$transaction(async (tx) => {
      await tx.$queryRaw`SELECT id FROM "User" WHERE id=${claims.sub} FOR UPDATE`;
      const row = await tx.refreshToken.findUnique({
        where: { tokenHash: hash(token) },
      });
      if (row)
        await tx.refreshToken.updateMany({
          where: { familyId: row.familyId },
          data: { isRevoked: true },
        });
    });
    return { revoked: true };
  }
  private async issue(
    tx: Prisma.TransactionClient,
    user: User,
    familyId: string,
  ) {
    const jti = randomUUID();
    const common = { issuer: process.env.JWT_ISSUER };
    const accessToken = this.jwt.sign(
      { sub: user.id, role: user.role, type: 'access' },
      {
        ...common,
        privateKey: this.privateKey,
        algorithm: 'RS256',
        keyid: process.env.JWT_KEY_ID,
        audience: process.env.JWT_AUDIENCE,
        expiresIn: '15m',
        jwtid: randomUUID(),
      },
    );
    const refreshToken = this.jwt.sign(
      { sub: user.id, type: 'refresh' },
      {
        ...common,
        secret: process.env.JWT_REFRESH_SECRET,
        algorithm: 'HS256',
        audience: 'online-auction-refresh',
        expiresIn: '7d',
        jwtid: jti,
      },
    );
    await tx.refreshToken.create({
      data: {
        tokenHash: hash(refreshToken),
        jti,
        familyId,
        userId: user.id,
        expiresAt: new Date(Date.now() + 7 * 86400000),
      },
    });
    return { accessToken, refreshToken };
  }
}
