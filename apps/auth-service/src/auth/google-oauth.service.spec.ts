import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  BadRequestException,
  HttpException,
  HttpStatus,
  UnauthorizedException,
} from '@nestjs/common';
import { JwtService } from '@nestjs/jwt';
import { createPublicKey, generateKeyPairSync } from 'node:crypto';
import { GoogleOAuthService } from './google-oauth.service.js';

describe('GoogleOAuthService (Unit Tests)', () => {
  const originalEnv = {
    GOOGLE_CLIENT_ID: process.env.GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET: process.env.GOOGLE_CLIENT_SECRET,
    GOOGLE_REDIRECT_URI: process.env.GOOGLE_REDIRECT_URI,
  };

  const jwtService = new JwtService();

  const key1 = generateKeyPairSync('rsa', {
    modulusLength: 2048,
    publicKeyEncoding: { type: 'spki', format: 'pem' },
    privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
  });
  const key2 = generateKeyPairSync('rsa', {
    modulusLength: 2048,
    publicKeyEncoding: { type: 'spki', format: 'pem' },
    privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
  });

  const jwk1 = {
    ...createPublicKey(key1.publicKey).export({ format: 'jwk' }),
    kid: 'google-kid-1',
    alg: 'RS256',
    use: 'sig',
  };
  const jwk2 = {
    ...createPublicKey(key2.publicKey).export({ format: 'jwk' }),
    kid: 'google-kid-2',
    alg: 'RS256',
    use: 'sig',
  };

  let service: GoogleOAuthService;

  function signIdToken(
    claims: Record<string, unknown>,
    options?: {
      privateKey?: string;
      kid?: string;
      aud?: string;
      iss?: string;
      expiresIn?: string | number;
      algorithm?: 'RS256' | 'HS256';
      secret?: string;
    },
  ): string {
    const algorithm = options?.algorithm ?? 'RS256';
    const basePayload = {
      sub: 'google-sub-123456',
      email: 'Google.User@Example.COM',
      email_verified: true,
      name: 'Google User',
      picture: 'https://lh3.googleusercontent.com/a/photo.png',
      ...claims,
    };

    if (algorithm === 'HS256') {
      return jwtService.sign(basePayload, {
        secret: options?.secret ?? 'hmac-secret',
        algorithm: 'HS256',
        audience: options?.aud ?? 'test-google-client-id',
        issuer: options?.iss ?? 'https://accounts.google.com',
        expiresIn: options?.expiresIn ?? '1h',
        keyid: options?.kid ?? 'google-kid-1',
      });
    }

    return jwtService.sign(basePayload, {
      privateKey: options?.privateKey ?? key1.privateKey,
      algorithm: 'RS256',
      keyid: options?.kid ?? 'google-kid-1',
      audience: options?.aud ?? 'test-google-client-id',
      issuer: options?.iss ?? 'https://accounts.google.com',
      expiresIn: options?.expiresIn ?? '1h',
    });
  }

  beforeEach(() => {
    process.env.GOOGLE_CLIENT_ID = 'test-google-client-id';
    process.env.GOOGLE_CLIENT_SECRET = 'test-google-client-secret';
    delete process.env.GOOGLE_REDIRECT_URI;
    service = new GoogleOAuthService();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    for (const [k, v] of Object.entries(originalEnv)) {
      if (v === undefined) {
        delete process.env[k];
      } else {
        process.env[k] = v;
      }
    }
  });

  describe('getAuthorizeUrl', () => {
    it('throws 501 when GOOGLE_CLIENT_ID is not configured', () => {
      delete process.env.GOOGLE_CLIENT_ID;
      try {
        service.getAuthorizeUrl('http://localhost:3000/auth/callback');
        expect.unreachable('Expected HttpException 501');
      } catch (err) {
        expect(err).toBeInstanceOf(HttpException);
        expect((err as HttpException).getStatus()).toBe(
          HttpStatus.NOT_IMPLEMENTED,
        );
      }
    });

    it('throws 400 when redirectUri is missing and GOOGLE_REDIRECT_URI is unset', () => {
      expect(() => service.getAuthorizeUrl()).toThrow(BadRequestException);
    });

    it('throws 400 when redirectUri is invalid or uses non-http(s) protocol', () => {
      expect(() => service.getAuthorizeUrl('not-a-url')).toThrow(
        BadRequestException,
      );
      expect(() => service.getAuthorizeUrl('javascript:alert(1)')).toThrow(
        BadRequestException,
      );
    });

    it('builds authorization URL with explicit redirectUri and state', () => {
      const result = service.getAuthorizeUrl(
        'http://localhost:3000/auth/google/callback',
        'csrf-state-123',
      );
      const parsed = new URL(result.url);
      expect(parsed.origin + parsed.pathname).toBe(
        'https://accounts.google.com/o/oauth2/v2/auth',
      );
      expect(parsed.searchParams.get('client_id')).toBe(
        'test-google-client-id',
      );
      expect(parsed.searchParams.get('redirect_uri')).toBe(
        'http://localhost:3000/auth/google/callback',
      );
      expect(parsed.searchParams.get('response_type')).toBe('code');
      expect(parsed.searchParams.get('scope')).toBe('openid email profile');
      expect(parsed.searchParams.get('prompt')).toBe('select_account');
      expect(parsed.searchParams.get('state')).toBe('csrf-state-123');
    });

    it('falls back to GOOGLE_REDIRECT_URI when redirectUri is omitted', () => {
      process.env.GOOGLE_REDIRECT_URI = 'https://app.example.com/callback';
      const result = service.getAuthorizeUrl();
      const parsed = new URL(result.url);
      expect(parsed.searchParams.get('redirect_uri')).toBe(
        'https://app.example.com/callback',
      );
      expect(parsed.searchParams.get('state')).toBeNull();
    });
  });

  describe('authenticate validation & config', () => {
    it('throws 501 when GOOGLE_CLIENT_ID is missing before hitting network', async () => {
      delete process.env.GOOGLE_CLIENT_ID;
      const fetchSpy = vi.fn();
      vi.stubGlobal('fetch', fetchSpy);

      await expect(service.authenticate({ idToken: 'abc' })).rejects.toSatisfy(
        (err: unknown) =>
          err instanceof HttpException &&
          err.getStatus() === HttpStatus.NOT_IMPLEMENTED,
      );
      expect(fetchSpy).not.toHaveBeenCalled();
    });

    it('throws 400 when neither idToken nor code is provided', async () => {
      await expect(service.authenticate({})).rejects.toThrow(
        BadRequestException,
      );
    });

    it('throws 501 when exchanging code without GOOGLE_CLIENT_SECRET', async () => {
      delete process.env.GOOGLE_CLIENT_SECRET;
      await expect(
        service.authenticate({
          code: 'auth-code-123',
          redirectUri: 'http://localhost:3000/callback',
        }),
      ).rejects.toSatisfy(
        (err: unknown) =>
          err instanceof HttpException &&
          err.getStatus() === HttpStatus.NOT_IMPLEMENTED,
      );
    });

    it('throws 400 when exchanging code without redirectUri or GOOGLE_REDIRECT_URI', async () => {
      await expect(
        service.authenticate({ code: 'auth-code-123' }),
      ).rejects.toThrow(BadRequestException);
    });
  });

  describe('authenticate with idToken & JWKS caching', () => {
    it('verifies RS256 idToken, normalizes profile, and caches JWKS', async () => {
      const fetchMock = vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ keys: [jwk1] }), {
          status: 200,
          headers: {
            'content-type': 'application/json',
            'cache-control': 'public, max-age=3600',
          },
        }),
      );
      vi.stubGlobal('fetch', fetchMock);

      const idToken = signIdToken({});
      const profile1 = await service.authenticate({ idToken });
      expect(profile1).toEqual({
        googleId: 'google-sub-123456',
        email: 'google.user@example.com',
        name: 'Google User',
        avatarUrl: 'https://lh3.googleusercontent.com/a/photo.png',
      });

      const idToken2 = signIdToken({
        sub: 'google-sub-789',
        email: 'second@example.com',
        name: '',
        picture: undefined,
      });
      const profile2 = await service.authenticate({ idToken: idToken2 });
      expect(profile2).toEqual({
        googleId: 'google-sub-789',
        email: 'second@example.com',
        name: 'second',
        avatarUrl: null,
      });

      // JWKS should only be fetched once due to Cache-Control cache hit
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('refreshes JWKS once when encountering a rotated kid', async () => {
      const fetchMock = vi
        .fn()
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ keys: [jwk1] }), {
            status: 200,
            headers: {
              'content-type': 'application/json',
              'cache-control': 'public, max-age=3600',
            },
          }),
        )
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ keys: [jwk1, jwk2] }), {
            status: 200,
            headers: {
              'content-type': 'application/json',
              'cache-control': 'public, max-age=3600',
            },
          }),
        );
      vi.stubGlobal('fetch', fetchMock);

      await service.authenticate({ idToken: signIdToken({}) });
      const rotatedToken = signIdToken(
        {},
        {
          privateKey: key2.privateKey,
          kid: 'google-kid-2',
          iss: 'accounts.google.com',
        },
      );

      const profile = await service.authenticate({ idToken: rotatedToken });
      expect(profile.googleId).toBe('google-sub-123456');
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    it('rejects unknown kid after refresh, unverified email, wrong aud/iss, HS256, and expired token', async () => {
      vi.stubGlobal(
        'fetch',
        vi.fn().mockImplementation(async () =>
          new Response(JSON.stringify({ keys: [jwk1] }), {
            status: 200,
            headers: {
              'content-type': 'application/json',
              'cache-control': 'public, max-age=3600',
            },
          }),
        ),
      );

      await expect(
        service.authenticate({
          idToken: signIdToken({}, { kid: 'unknown-kid' }),
        }),
      ).rejects.toThrow(UnauthorizedException);

      await expect(
        service.authenticate({
          idToken: signIdToken({ email_verified: false }),
        }),
      ).rejects.toThrow(UnauthorizedException);

      await expect(
        service.authenticate({
          idToken: signIdToken({}, { aud: 'other-client-id' }),
        }),
      ).rejects.toThrow(UnauthorizedException);

      await expect(
        service.authenticate({
          idToken: signIdToken({}, { iss: 'https://evil.example.com' }),
        }),
      ).rejects.toThrow(UnauthorizedException);

      await expect(
        service.authenticate({
          idToken: signIdToken({}, { algorithm: 'HS256' }),
        }),
      ).rejects.toThrow(UnauthorizedException);

      await expect(
        service.authenticate({
          idToken: signIdToken({}, { expiresIn: '-10s' }),
        }),
      ).rejects.toThrow(UnauthorizedException);

      await expect(
        service.authenticate({ idToken: 'not-a-jwt' }),
      ).rejects.toThrow(UnauthorizedException);
    });
  });

  describe('authenticate with authorization code', () => {
    it('exchanges code via POST https://oauth2.googleapis.com/token and verifies id_token', async () => {
      const idToken = signIdToken({
        sub: 'google-code-sub',
        email: 'CodeUser@Example.COM',
        name: 'Code User',
      });

      const fetchMock = vi.fn().mockImplementation(async (url: string) => {
        if (url === 'https://oauth2.googleapis.com/token') {
          return new Response(JSON.stringify({ id_token: idToken }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({ keys: [jwk1] }), {
          status: 200,
          headers: {
            'content-type': 'application/json',
            'cache-control': 'public, max-age=3600',
          },
        });
      });
      vi.stubGlobal('fetch', fetchMock);

      const profile = await service.authenticate({
        code: 'valid-auth-code',
        redirectUri: 'http://localhost:3000/auth/callback',
      });

      expect(profile).toEqual({
        googleId: 'google-code-sub',
        email: 'codeuser@example.com',
        name: 'Code User',
        avatarUrl: 'https://lh3.googleusercontent.com/a/photo.png',
      });

      const tokenCall = fetchMock.mock.calls.find(
        (c) => c[0] === 'https://oauth2.googleapis.com/token',
      );
      expect(tokenCall).toBeDefined();
      const init = tokenCall![1] as RequestInit;
      expect(init.method).toBe('POST');
      expect(init.body).toBeInstanceOf(URLSearchParams);
      const params = init.body as URLSearchParams;
      expect(params.get('code')).toBe('valid-auth-code');
      expect(params.get('client_id')).toBe('test-google-client-id');
      expect(params.get('client_secret')).toBe('test-google-client-secret');
      expect(params.get('redirect_uri')).toBe(
        'http://localhost:3000/auth/callback',
      );
      expect(params.get('grant_type')).toBe('authorization_code');
    });

    it('throws UnauthorizedException when Google returns invalid_grant or lacks id_token', async () => {
      vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValueOnce(
          new Response(JSON.stringify({ error: 'invalid_grant' }), {
            status: 400,
          }),
        ),
      );

      await expect(
        service.authenticate({
          code: 'expired-code',
          redirectUri: 'http://localhost:3000/callback',
        }),
      ).rejects.toThrow(UnauthorizedException);

      vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValueOnce(
          new Response(JSON.stringify({ access_token: 'only-access' }), {
            status: 200,
          }),
        ),
      );

      await expect(
        service.authenticate({
          code: 'no-id-token-code',
          redirectUri: 'http://localhost:3000/callback',
        }),
      ).rejects.toThrow(UnauthorizedException);
    });

    it('throws 502 Bad Gateway when network fetch to Google fails', async () => {
      vi.stubGlobal(
        'fetch',
        vi.fn().mockRejectedValue(new Error('network timeout')),
      );

      await expect(
        service.authenticate({
          code: 'network-fail-code',
          redirectUri: 'http://localhost:3000/callback',
        }),
      ).rejects.toSatisfy(
        (err: unknown) =>
          err instanceof HttpException &&
          err.getStatus() === HttpStatus.BAD_GATEWAY,
      );
    });
  });
});
