import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import { generateKeyPairSync } from 'node:crypto';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { Test } from '@nestjs/testing';
import {
  AccessTokens,
  EventHandlers,
  HttpHandlers,
  InternalHttp,
  PLATFORM_DB,
  PlatformRedis,
  Realtime,
  RmqService,
} from '../../../libs/common/src/index.js';
import { AuthServiceModule } from './auth-service.module.js';
import { PrismaService } from './prisma/prisma.service.js';
import { AuthService } from './auth/auth.service.js';
import { GoogleOAuthService } from './auth/google-oauth.service.js';
import { ServiceHandlers } from './service-handlers.js';
import { UsersService } from './users/users.service.js';

describe('AuthServiceModule DI', () => {
  const originalKeyPath = process.env.JWT_PRIVATE_KEY_PATH;
  let tempDir = '';

  beforeAll(() => {
    tempDir = mkdtempSync(join(tmpdir(), 'auth-di-keys-'));
    const keys = generateKeyPairSync('rsa', {
      modulusLength: 2048,
      publicKeyEncoding: { type: 'spki', format: 'pem' },
      privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
    });
    const privPath = join(tempDir, 'private.pem');
    writeFileSync(privPath, keys.privateKey);
    process.env.JWT_PRIVATE_KEY_PATH = privPath;
  });

  afterAll(() => {
    if (originalKeyPath === undefined) {
      delete process.env.JWT_PRIVATE_KEY_PATH;
    } else {
      process.env.JWT_PRIVATE_KEY_PATH = originalKeyPath;
    }
    if (tempDir) {
      rmSync(tempDir, { recursive: true, force: true });
    }
  });

  it('retains runtime PrismaService metadata and resolves Auth providers cleanly', async () => {
    const authTypes = Reflect.getMetadata(
      'design:paramtypes',
      AuthService,
    ) as unknown[];
    const usersTypes = Reflect.getMetadata(
      'design:paramtypes',
      UsersService,
    ) as unknown[];

    expect(authTypes).toContain(PrismaService);
    expect(authTypes).toContain(GoogleOAuthService);
    expect(usersTypes).toContain(PrismaService);

    const mockPrisma = {
      $queryRawUnsafe: vi.fn(),
      $executeRawUnsafe: vi.fn(),
      $transaction: vi.fn(),
      $connect: vi.fn(),
      $disconnect: vi.fn(),
    };
    const mockDb = {
      query: vi.fn(),
      execute: vi.fn(),
      transaction: vi.fn(),
    };

    const registerHandler = vi.fn();

    const moduleRef = await Test.createTestingModule({
      imports: [AuthServiceModule],
    })
      .overrideProvider(PrismaService)
      .useValue(mockPrisma)
      .overrideProvider(PLATFORM_DB)
      .useValue(mockDb)
      .overrideProvider(AccessTokens)
      .useValue({ verify: vi.fn(), authorize: vi.fn() })
      .overrideProvider(PlatformRedis)
      .useValue({ client: {}, ping: vi.fn() })
      .overrideProvider(InternalHttp)
      .useValue({})
      .overrideProvider(Realtime)
      .useValue({})
      .overrideProvider(RmqService)
      .useValue({})
      .overrideProvider(EventHandlers)
      .useValue({ register: vi.fn() })
      .overrideProvider(HttpHandlers)
      .useValue({ register: registerHandler })
      .compile();

    expect(moduleRef.get(AuthService)).toBeInstanceOf(AuthService);
    expect(moduleRef.get(GoogleOAuthService)).toBeInstanceOf(
      GoogleOAuthService,
    );
    expect(moduleRef.get(UsersService)).toBeInstanceOf(UsersService);
    moduleRef.get(ServiceHandlers).onModuleInit();
    const registeredIds = registerHandler.mock.calls.map(
      (call) => call[0] as string,
    );
    expect(registeredIds).toEqual(
      expect.arrayContaining([
        'auth_get__api_auth_google_url',
        'auth_post__api_auth_google',
        'auth_get__api_auth_me',
        'auth_patch__api_auth_me',
        'auth_patch__api_admin_users_id_role',
        'auth_get__internal_auth_users_id_contact',
      ]),
    );

    const googleUrlHandler = registerHandler.mock.calls.find(
      (call) => call[0] === 'auth_get__api_auth_google_url',
    )?.[1] as (req: unknown) => Promise<unknown>;
    const googleAuthHandler = registerHandler.mock.calls.find(
      (call) => call[0] === 'auth_post__api_auth_google',
    )?.[1] as (req: unknown) => Promise<unknown>;
    const contactHandler = registerHandler.mock.calls.find(
      (call) => call[0] === 'auth_get__internal_auth_users_id_contact',
    )?.[1] as (req: unknown) => Promise<unknown>;

    const urlSpy = vi
      .spyOn(moduleRef.get(GoogleOAuthService), 'getAuthorizeUrl')
      .mockReturnValue({ url: 'https://accounts.google.com/o/oauth2/v2/auth' });
    const authSpy = vi
      .spyOn(moduleRef.get(AuthService), 'loginWithGoogle')
      .mockResolvedValue({ accessToken: 'at', refreshToken: 'rt' });
    const contactSpy = vi
      .spyOn(moduleRef.get(UsersService), 'getContactById')
      .mockResolvedValue({
        id: '10000000-0000-4000-8000-000000000003',
        email: 'bidder@auction.test',
        name: 'Bidder',
        isActive: true,
      });

    await expect(
      googleUrlHandler({
        query: { redirectUri: 'http://localhost:3000/cb', state: 'st1' },
      }),
    ).resolves.toEqual({ url: 'https://accounts.google.com/o/oauth2/v2/auth' });
    expect(urlSpy).toHaveBeenCalledWith('http://localhost:3000/cb', 'st1');

    await expect(
      googleAuthHandler({
        body: { code: 'code-1', redirectUri: 'http://localhost:3000/cb' },
      }),
    ).resolves.toEqual({ accessToken: 'at', refreshToken: 'rt' });
    expect(authSpy).toHaveBeenCalledWith({
      code: 'code-1',
      redirectUri: 'http://localhost:3000/cb',
    });

    await expect(
      contactHandler({
        params: { id: '10000000-0000-4000-8000-000000000003' },
      }),
    ).resolves.toEqual({
      id: '10000000-0000-4000-8000-000000000003',
      email: 'bidder@auction.test',
      name: 'Bidder',
      isActive: true,
    });
    expect(contactSpy).toHaveBeenCalledWith(
      '10000000-0000-4000-8000-000000000003',
    );

    await moduleRef.close();
  });
});
