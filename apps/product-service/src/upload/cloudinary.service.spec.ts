import {
  BadRequestException,
  ForbiddenException,
  HttpException,
  HttpStatus,
  Logger,
  UnauthorizedException,
} from '@nestjs/common';
import { createHash } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CloudinaryService,
  type CloudinaryUploadPurpose,
} from './cloudinary.service.js';

describe('CloudinaryService (Unit Tests)', () => {
  const originalEnv = {
    CLOUDINARY_CLOUD_NAME: process.env.CLOUDINARY_CLOUD_NAME,
    CLOUDINARY_API_KEY: process.env.CLOUDINARY_API_KEY,
    CLOUDINARY_API_SECRET: process.env.CLOUDINARY_API_SECRET,
    CLOUDINARY_FOLDER: process.env.CLOUDINARY_FOLDER,
  };

  let service: CloudinaryService;

  beforeEach(() => {
    process.env.CLOUDINARY_CLOUD_NAME = 'demo-cloud';
    process.env.CLOUDINARY_API_KEY = 'demo-api-key';
    process.env.CLOUDINARY_API_SECRET = 'super-secret-value';
    process.env.CLOUDINARY_FOLDER = 'online-auction';
    service = new CloudinaryService();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    for (const [key, value] of Object.entries(originalEnv)) {
      if (value === undefined) {
        delete process.env[key];
      } else {
        process.env[key] = value;
      }
    }
  });

  it('computes exact SHA-1 signature, returns expected payload, and never leaks apiSecret', async () => {
    vi.useFakeTimers();
    const fixedDate = new Date('2026-12-13T10:00:00.000Z');
    vi.setSystemTime(fixedDate);
    const expectedTimestamp = Math.floor(fixedDate.getTime() / 1000);

    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ success: true }), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    const result = await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );

    const expectedSerialized = `allowed_formats=jpg,jpeg,png,webp&folder=online-auction/products&timestamp=${expectedTimestamp}&unique_filename=true`;
    const expectedSignature = createHash('sha1')
      .update(`${expectedSerialized}super-secret-value`)
      .digest('hex');

    expect(result).toEqual({
      cloudName: 'demo-cloud',
      apiKey: 'demo-api-key',
      timestamp: expectedTimestamp,
      signature: expectedSignature,
      folder: 'online-auction/products',
      uploadUrl: 'https://api.cloudinary.com/v1_1/demo-cloud/image/upload',
      allowedFormats: ['jpg', 'jpeg', 'png', 'webp'],
      maxFileSizeBytes: 5242880,
    });
    expect(JSON.stringify(result)).not.toContain('super-secret-value');
  });

  it('creates folder once via Cloudinary Admin API with Basic auth and caches ensured folders in RAM', async () => {
    const fetchMock = vi.fn().mockImplementation(async () =>
      new Response(JSON.stringify({ success: true }), { status: 201 }),
    );
    vi.stubGlobal('fetch', fetchMock);

    await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );
    await service.createUploadSignature(
      { sub: 'seller-2', role: 'ADMIN' },
      'product',
    );

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [endpoint, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(endpoint).toBe(
      'https://api.cloudinary.com/v1_1/demo-cloud/folders/online-auction/products',
    );
    expect(init.method).toBe('POST');
    expect(init.headers).toEqual({
      Authorization: `Basic ${Buffer.from('demo-api-key:super-secret-value').toString('base64')}`,
    });

    await service.createUploadSignature(
      { sub: 'user-1', role: 'USER' },
      'avatar',
    );
    await service.createUploadSignature(
      { sub: 'user-2', role: 'SELLER' },
      'avatar',
    );

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][0]).toBe(
      'https://api.cloudinary.com/v1_1/demo-cloud/folders/online-auction/avatars',
    );
  });

  it('logs warning without secrets, skips caching, and still returns signature when Admin API returns non-ok or throws', async () => {
    const warnSpy = vi
      .spyOn(Logger.prototype, 'warn')
      .mockImplementation(() => undefined);
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response('bad gateway', { status: 502 }))
      .mockRejectedValueOnce(new Error('network timeout'))
      .mockResolvedValueOnce(new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    const first = await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );
    expect(first.folder).toBe('online-auction/products');
    expect(first.signature).toMatch(/^[a-f0-9]{40}$/);

    const second = await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );
    expect(second.folder).toBe('online-auction/products');

    // Should still retry Admin API because previous two attempts did not succeed
    await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );
    // Fourth call should hit RAM cache now that third attempt succeeded
    await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(warnSpy).toHaveBeenCalledTimes(2);
    for (const [message] of warnSpy.mock.calls) {
      expect(String(message)).not.toContain('super-secret-value');
      expect(String(message)).not.toContain('Basic ');
    }
  });

  it('normalizes CLOUDINARY_FOLDER slashes and falls back to online-auction when empty', async () => {
    const fetchMock = vi
      .fn()
      .mockImplementation(async () => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    process.env.CLOUDINARY_FOLDER = ' ///my-team///auctions/ ';
    const customResult = await service.createUploadSignature(
      { sub: 'user-1', role: 'USER' },
      'avatar',
    );
    expect(customResult.folder).toBe('my-team/auctions/avatars');
    expect(fetchMock).toHaveBeenLastCalledWith(
      'https://api.cloudinary.com/v1_1/demo-cloud/folders/my-team/auctions/avatars',
      expect.any(Object),
    );

    process.env.CLOUDINARY_FOLDER = '   ///..//.   ';
    const fallbackResult = await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );
    expect(fallbackResult.folder).toBe('online-auction/products');
  });

  it('enforces authentication, purpose validation, and role authorization before calling fetch', async () => {
    const fetchMock = vi
      .fn()
      .mockImplementation(async () => new Response('{}', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(
      service.createUploadSignature(undefined, 'avatar'),
    ).rejects.toThrow(UnauthorizedException);

    await expect(
      service.createUploadSignature(
        { sub: 'seller-1', role: 'SELLER' },
        'other' as CloudinaryUploadPurpose,
      ),
    ).rejects.toThrow(BadRequestException);

    await expect(
      service.createUploadSignature({ sub: 'user-1', role: 'USER' }, 'product'),
    ).rejects.toThrow(ForbiddenException);

    expect(fetchMock).not.toHaveBeenCalled();

    const sellerProduct = await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'product',
    );
    const adminProduct = await service.createUploadSignature(
      { sub: 'admin-1', role: 'ADMIN' },
      'product',
    );
    const userAvatar = await service.createUploadSignature(
      { sub: 'user-1', role: 'USER' },
      'avatar',
    );
    const sellerAvatar = await service.createUploadSignature(
      { sub: 'seller-1', role: 'SELLER' },
      'avatar',
    );
    const adminAvatar = await service.createUploadSignature(
      { sub: 'admin-1', role: 'ADMIN' },
      'avatar',
    );
    const userKyc = await service.createUploadSignature(
      { sub: 'user-1', role: 'USER' },
      'kyc',
    );

    expect(sellerProduct.folder).toBe('online-auction/products');
    expect(adminProduct.folder).toBe('online-auction/products');
    expect(userAvatar.folder).toBe('online-auction/avatars');
    expect(sellerAvatar.folder).toBe('online-auction/avatars');
    expect(adminAvatar.folder).toBe('online-auction/avatars');
    expect(userKyc.folder).toBe('online-auction/kyc');
  });

  it.each([
    'CLOUDINARY_CLOUD_NAME',
    'CLOUDINARY_API_KEY',
    'CLOUDINARY_API_SECRET',
  ] as const)(
    'throws 501 FEATURE_NOT_IMPLEMENTED when %s is missing or blank',
    async (envKey) => {
      const fetchMock = vi.fn();
      vi.stubGlobal('fetch', fetchMock);

      process.env[envKey] = '   ';

      await expect(
        service.createUploadSignature(
          { sub: 'seller-1', role: 'SELLER' },
          'product',
        ),
      ).rejects.toSatisfy(
        (error: unknown) =>
          error instanceof HttpException &&
          error.getStatus() === HttpStatus.NOT_IMPLEMENTED &&
          error.message === 'FEATURE_NOT_IMPLEMENTED',
      );
      expect(fetchMock).not.toHaveBeenCalled();
    },
  );
});
