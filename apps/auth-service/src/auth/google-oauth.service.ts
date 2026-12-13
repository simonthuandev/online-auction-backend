import {
  BadRequestException,
  HttpException,
  HttpStatus,
  Injectable,
  Logger,
  UnauthorizedException,
} from '@nestjs/common';
import { JwtService } from '@nestjs/jwt';
import { createPublicKey, type JsonWebKey as CryptoJsonWebKey } from 'node:crypto';

export interface GoogleAuthInput {
  idToken?: string;
  code?: string;
  redirectUri?: string;
}

export interface GoogleUserProfile {
  googleId: string;
  email: string;
  name: string;
  avatarUrl: string | null;
}

interface GoogleJwtHeader {
  alg?: unknown;
  kid?: unknown;
}

interface GoogleIdTokenPayload {
  sub?: unknown;
  email?: unknown;
  email_verified?: unknown;
  name?: unknown;
  picture?: unknown;
  aud?: unknown;
  iss?: unknown;
}

const GOOGLE_AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth';
const GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token';
const GOOGLE_JWKS_URL = 'https://www.googleapis.com/oauth2/v3/certs';
const GOOGLE_ISSUERS: [string, ...string[]] = [
  'https://accounts.google.com',
  'accounts.google.com',
];
const DEFAULT_JWKS_TTL_MS = 3600_000;
const FETCH_TIMEOUT_MS = 5000;

@Injectable()
export class GoogleOAuthService {
  private readonly logger = new Logger(GoogleOAuthService.name);
  private readonly jwt = new JwtService();
  private jwksCache: { keys: Map<string, string>; expiresAt: number } | null =
    null;

  getAuthorizeUrl(redirectUri?: string, state?: string): { url: string } {
    const clientId = process.env.GOOGLE_CLIENT_ID?.trim();
    if (!clientId) {
      throw new HttpException(
        'FEATURE_NOT_IMPLEMENTED',
        HttpStatus.NOT_IMPLEMENTED,
      );
    }

    const resolvedRedirectUri =
      redirectUri?.trim() || process.env.GOOGLE_REDIRECT_URI?.trim();
    if (!resolvedRedirectUri) {
      throw new BadRequestException('redirectUri is required');
    }

    const validatedRedirectUri = this.validateRedirectUri(resolvedRedirectUri);

    const url = new URL(GOOGLE_AUTH_URL);
    url.searchParams.set('client_id', clientId);
    url.searchParams.set('redirect_uri', validatedRedirectUri);
    url.searchParams.set('response_type', 'code');
    url.searchParams.set('scope', 'openid email profile');
    url.searchParams.set('prompt', 'select_account');
    if (state?.trim()) {
      url.searchParams.set('state', state.trim());
    }

    return { url: url.toString() };
  }

  async authenticate(input: GoogleAuthInput): Promise<GoogleUserProfile> {
    const clientId = process.env.GOOGLE_CLIENT_ID?.trim();
    if (!clientId) {
      throw new HttpException(
        'FEATURE_NOT_IMPLEMENTED',
        HttpStatus.NOT_IMPLEMENTED,
      );
    }

    const idToken = input?.idToken?.trim();
    const code = input?.code?.trim();
    if (!idToken && !code) {
      throw new BadRequestException('Either idToken or code is required');
    }

    const clientSecret = process.env.GOOGLE_CLIENT_SECRET?.trim();
    if (!idToken && code && !clientSecret) {
      throw new HttpException(
        'FEATURE_NOT_IMPLEMENTED',
        HttpStatus.NOT_IMPLEMENTED,
      );
    }

    let tokenToVerify = idToken;
    if (!tokenToVerify && code) {
      const resolvedRedirectUri =
        input.redirectUri?.trim() || process.env.GOOGLE_REDIRECT_URI?.trim();
      if (!resolvedRedirectUri) {
        throw new BadRequestException(
          'redirectUri is required when exchanging authorization code',
        );
      }
      const validatedRedirectUri =
        this.validateRedirectUri(resolvedRedirectUri);
      tokenToVerify = await this.exchangeCodeForIdToken(
        code,
        validatedRedirectUri,
        clientId,
        clientSecret!,
      );
    }

    return this.verifyIdToken(tokenToVerify!, clientId);
  }

  private validateRedirectUri(value: string): string {
    try {
      const parsed = new URL(value);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
        throw new Error('Unsupported protocol');
      }
      return value;
    } catch {
      throw new BadRequestException('Invalid redirectUri');
    }
  }

  private async exchangeCodeForIdToken(
    code: string,
    redirectUri: string,
    clientId: string,
    clientSecret: string,
  ): Promise<string> {
    let response: Response;
    try {
      response = await fetch(GOOGLE_TOKEN_URL, {
        method: 'POST',
        headers: {
          'content-type': 'application/x-www-form-urlencoded',
        },
        body: new URLSearchParams({
          code,
          client_id: clientId,
          client_secret: clientSecret,
          redirect_uri: redirectUri,
          grant_type: 'authorization_code',
        }),
        signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
      });
    } catch (error) {
      this.logger.warn(
        `Google token exchange network error: ${error instanceof Error ? error.message : String(error)}`,
      );
      throw new HttpException(
        'Failed to reach Google OAuth service',
        HttpStatus.BAD_GATEWAY,
      );
    }

    if (!response.ok) {
      throw new UnauthorizedException(
        'Invalid or expired Google authorization code',
      );
    }

    let data: { id_token?: unknown };
    try {
      data = (await response.json()) as { id_token?: unknown };
    } catch {
      throw new UnauthorizedException('Invalid Google token response');
    }

    if (typeof data?.id_token !== 'string' || !data.id_token.trim()) {
      throw new UnauthorizedException(
        'Google token response missing id_token',
      );
    }

    return data.id_token;
  }

  private async verifyIdToken(
    idToken: string,
    clientId: string,
  ): Promise<GoogleUserProfile> {
    const parts = idToken.split('.');
    if (parts.length !== 3) {
      throw new UnauthorizedException('Invalid Google ID token');
    }

    let header: GoogleJwtHeader;
    try {
      header = JSON.parse(
        Buffer.from(parts[0], 'base64url').toString('utf8'),
      ) as GoogleJwtHeader;
    } catch {
      throw new UnauthorizedException('Invalid Google ID token');
    }

    if (
      !header ||
      typeof header !== 'object' ||
      header.alg !== 'RS256' ||
      typeof header.kid !== 'string' ||
      !header.kid.trim()
    ) {
      throw new UnauthorizedException('Invalid Google ID token');
    }

    const publicKey = await this.getSigningKey(header.kid);

    let payload: GoogleIdTokenPayload;
    try {
      payload = this.jwt.verify<GoogleIdTokenPayload>(idToken, {
        publicKey,
        algorithms: ['RS256'],
        audience: clientId,
        issuer: GOOGLE_ISSUERS,
      });
    } catch {
      throw new UnauthorizedException('Invalid Google ID token');
    }

    if (
      typeof payload?.sub !== 'string' ||
      !payload.sub.trim() ||
      typeof payload?.email !== 'string' ||
      !payload.email.trim() ||
      payload.aud !== clientId ||
      typeof payload.iss !== 'string' ||
      !GOOGLE_ISSUERS.includes(payload.iss)
    ) {
      throw new UnauthorizedException('Invalid Google ID token');
    }

    if (payload.email_verified !== true) {
      throw new UnauthorizedException('Google account email is not verified');
    }

    const email = payload.email.trim().toLowerCase();
    const rawName = typeof payload.name === 'string' ? payload.name.trim() : '';
    const name = (rawName || email.split('@')[0] || 'Google User').slice(
      0,
      100,
    );
    const rawPicture =
      typeof payload.picture === 'string' ? payload.picture.trim() : '';
    const avatarUrl =
      rawPicture.length > 0 && rawPicture.length <= 2048 ? rawPicture : null;

    return {
      googleId: payload.sub.trim(),
      email,
      name,
      avatarUrl,
    };
  }

  private async getSigningKey(kid: string): Promise<string> {
    const cacheValid = this.jwksCache && Date.now() < this.jwksCache.expiresAt;
    if (cacheValid && this.jwksCache!.keys.has(kid)) {
      return this.jwksCache!.keys.get(kid)!;
    }

    await this.fetchJwks();
    const key = this.jwksCache?.keys.get(kid);
    if (!key) {
      throw new UnauthorizedException('Unknown Google signing key');
    }
    return key;
  }

  private async fetchJwks(): Promise<void> {
    let response: Response;
    try {
      response = await fetch(GOOGLE_JWKS_URL, {
        signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
      });
    } catch (error) {
      this.logger.warn(
        `Google JWKS fetch network error: ${error instanceof Error ? error.message : String(error)}`,
      );
      throw new HttpException(
        'Failed to load Google signing keys',
        HttpStatus.BAD_GATEWAY,
      );
    }

    if (!response.ok) {
      throw new HttpException(
        'Failed to load Google signing keys',
        HttpStatus.BAD_GATEWAY,
      );
    }

    const cacheControl = response.headers.get('cache-control') ?? '';
    const maxAgeMatch = /max-age=(\d+)/i.exec(cacheControl);
    const maxAgeSec = maxAgeMatch ? Number(maxAgeMatch[1]) : 0;
    const ttlMs =
      Number.isFinite(maxAgeSec) && maxAgeSec > 0
        ? maxAgeSec * 1000
        : DEFAULT_JWKS_TTL_MS;

    let body: { keys?: unknown };
    try {
      body = (await response.json()) as { keys?: unknown };
    } catch {
      throw new HttpException(
        'Failed to load Google signing keys',
        HttpStatus.BAD_GATEWAY,
      );
    }

    const keys = new Map<string, string>();
    if (Array.isArray(body?.keys)) {
      for (const item of body.keys) {
        if (!item || typeof item !== 'object') continue;
        const jwk = item as Record<string, unknown>;
        if (
          typeof jwk.kid !== 'string' ||
          !jwk.kid.trim() ||
          jwk.kty !== 'RSA'
        ) {
          continue;
        }
        try {
          const pem = createPublicKey({
            key: jwk as CryptoJsonWebKey,
            format: 'jwk',
          })
            .export({ type: 'spki', format: 'pem' })
            .toString();
          keys.set(jwk.kid, pem);
        } catch {
          // Skip malformed JWK entry while preserving valid keys
        }
      }
    }

    this.jwksCache = {
      keys,
      expiresAt: Date.now() + ttlMs,
    };
  }
}
