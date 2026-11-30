import { randomUUID, generateKeyPairSync } from 'node:crypto';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { JwtService } from '@nestjs/jwt';
import { describe, it, expect } from 'vitest';
import { AccessTokens } from '../libs/common/src/platform/security.js';
import {
  authorizeSocketHandshake,
  parseCorsOrigins,
} from '../libs/common/src/platform/realtime.js';

const keys = generateKeyPairSync('rsa', {
  modulusLength: 2048,
  publicKeyEncoding: { type: 'spki', format: 'pem' },
  privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
});
const dir = mkdtempSync(join(tmpdir(), 'auction-rt-keys-'));
writeFileSync(join(dir, 'public.pem'), keys.publicKey);
process.env.JWT_PUBLIC_KEY_PATH = join(dir, 'public.pem');
process.env.JWT_ISSUER = 'online-auction';
process.env.JWT_AUDIENCE = 'online-auction-api';

const jwt = new JwtService();
const validToken = jwt.sign(
  { sub: randomUUID(), type: 'access', role: 'USER' },
  {
    privateKey: keys.privateKey,
    algorithm: 'RS256',
    issuer: 'online-auction',
    audience: 'online-auction-api',
    expiresIn: 60,
  },
);

describe('Realtime socket handshake & CORS parsing', () => {
  const tokens = new AccessTokens();

  it('allows guest read-only connections without a token on /auctions', () => {
    expect(authorizeSocketHandshake('auction', undefined, tokens)).toBeNull();
    expect(authorizeSocketHandshake('auction', '', tokens)).toBeNull();
    expect(authorizeSocketHandshake('auction', '   ', tokens)).toBeNull();
  });

  it('verifies and accepts valid tokens on /auctions and /notifications', () => {
    const auctionUser = authorizeSocketHandshake('auction', validToken, tokens);
    expect(auctionUser?.role).toBe('USER');

    const notifUser = authorizeSocketHandshake(
      'notification',
      validToken,
      tokens,
    );
    expect(notifUser?.role).toBe('USER');
  });

  it('rejects invalid tokens on /auctions and missing/invalid tokens on /notifications', () => {
    expect(() =>
      authorizeSocketHandshake('auction', 'invalid.jwt.token', tokens),
    ).toThrow();
    expect(() =>
      authorizeSocketHandshake('notification', undefined, tokens),
    ).toThrow();
    expect(() =>
      authorizeSocketHandshake('notification', '', tokens),
    ).toThrow();
    expect(() =>
      authorizeSocketHandshake('notification', 'invalid.jwt.token', tokens),
    ).toThrow();
  });

  it('trims whitespace and drops empty entries in CORS_ORIGINS', () => {
    expect(
      parseCorsOrigins(' http://localhost:3000 , http://localhost:5173 , '),
    ).toEqual(['http://localhost:3000', 'http://localhost:5173']);
  });
});
