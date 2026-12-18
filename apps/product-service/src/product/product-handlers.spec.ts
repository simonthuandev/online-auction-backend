import { UnauthorizedException } from '@nestjs/common';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CategoryService } from '../category/category.service.js';
import { ServiceHandlers } from '../service-handlers.js';
import { ProductService } from './product.service.js';
import { ReservationService } from '../reservation/reservation.service.js';
import { LifecycleConsumer } from '../lifecycle/lifecycle.consumer.js';
import { CloudinaryService } from '../upload/cloudinary.service.js';
import type { EventHandlers, HttpHandlers } from '@app/common';

type TestRequest = {
  params: Record<string, string>;
  query: Record<string, string>;
  body: unknown;
  principal?: { sub: string; role: 'USER' | 'SELLER' | 'ADMIN' };
};

describe('Product HTTP handlers', () => {
  const registered = new Map<
    string,
    (request: TestRequest) => Promise<unknown>
  >();
  const registeredEvents = new Map<string, (tx: any, event: any) => Promise<unknown>>();
  const http = {
    register: vi.fn(
      (
        operationId: string,
        handler: (request: TestRequest) => Promise<unknown>,
      ) => registered.set(operationId, handler),
    ),
  };
  const events = {
    register: vi.fn(
      (
        eventName: string,
        handler: (tx: any, event: any) => Promise<unknown>,
      ) => registeredEvents.set(eventName, handler),
    ),
  };
  const categories = {};
  const products = {
    list: vi.fn(),
    listBySeller: vi.fn(),
    create: vi.fn().mockResolvedValue({ id: 'product-id' }),
    findById: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
  };
  const reservations = {
    reserve: vi.fn(),
  };
  const lifecycle = {
    handleAuctionStarted: vi.fn(),
    handleAuctionEnded: vi.fn(),
  };
  const cloudinary = {
    createUploadSignature: vi.fn(),
  };

  beforeEach(() => {
    registered.clear();
    registeredEvents.clear();
    vi.clearAllMocks();
    new ServiceHandlers(
      http as unknown as HttpHandlers,
      events as unknown as EventHandlers,
      categories as unknown as CategoryService,
      products as unknown as ProductService,
      reservations as unknown as ReservationService,
      lifecycle as unknown as LifecycleConsumer,
      cloudinary as unknown as CloudinaryService,
    ).onModuleInit();
  });

  it('registers every Product CRUD, upload signature, and reservation operation from the contract', () => {
    expect(
      [
        'product_get__api_products',
        'product_get__api_seller_products',
        'product_post__api_products',
        'product_get__api_products_id',
        'product_patch__api_products_id',
        'product_delete__api_products_id',
        'product_put__internal_products_id_auction-reservation',
        'product_post__api_uploads_cloudinary-signature',
      ].every((operationId) => registered.has(operationId)),
    ).toBe(true);
  });

  it('delegates product_get__api_seller_products to products.listBySeller with authenticated sellerId', async () => {
    const handler = registered.get('product_get__api_seller_products');
    if (!handler)
      throw new Error('Seller products list handler was not registered');

    await handler({
      params: {},
      query: {
        page: '2',
        pageSize: '10',
        categoryId: ' 11111111-1111-4111-8111-111111111111 ',
        status: ' DRAFT ',
        search: ' Leica ',
      },
      body: undefined,
      principal: { sub: 'authenticated-seller-id', role: 'SELLER' },
    });

    expect(products.listBySeller).toHaveBeenCalledWith(
      'authenticated-seller-id',
      2,
      10,
      {
        categoryId: '11111111-1111-4111-8111-111111111111',
        status: 'DRAFT',
        search: 'Leica',
      },
    );
  });

  it('throws UnauthorizedException for product_get__api_seller_products if principal is missing', async () => {
    const handler = registered.get('product_get__api_seller_products');
    if (!handler)
      throw new Error('Seller products list handler was not registered');

    await expect(
      handler({
        params: {},
        query: {},
        body: undefined,
      }),
    ).rejects.toThrow(UnauthorizedException);
  });

  it('uses the authenticated principal subject as the create sellerId', async () => {
    const body = {
      categoryId: 'category-id',
      title: 'Camera',
      description: 'Film camera',
    };
    const handler = registered.get('product_post__api_products');
    if (!handler) throw new Error('Product create handler was not registered');

    await handler({
      params: {},
      query: {},
      body,
      principal: { sub: 'authenticated-seller-id', role: 'SELLER' },
    });

    expect(products.create).toHaveBeenCalledWith(
      'authenticated-seller-id',
      body,
    );
  });

  it('forwards optional sellerId query filter to products.list', async () => {
    const handler = registered.get('product_get__api_products');
    if (!handler) throw new Error('Products list handler was not registered');

    await handler({
      params: {},
      query: {
        page: '1',
        pageSize: '12',
        sellerId: ' 22222222-2222-4222-8222-222222222222 ',
        condition: 'USED',
        hasAppraisal: 'true',
        sort: 'oldest',
      },
      body: undefined,
    });

    expect(products.list).toHaveBeenCalledWith(1, 12, {
      categoryId: undefined,
      status: undefined,
      search: undefined,
      sellerId: '22222222-2222-4222-8222-222222222222',
      condition: 'USED',
      hasAppraisal: 'true',
      sort: 'oldest',
    });
  });

  it('delegates internal auction reservation to reservation service', async () => {
    const handler = registered.get(
      'product_put__internal_products_id_auction-reservation',
    );
    if (!handler)
      throw new Error('Auction reservation handler was not registered');

    const body = {
      auctionId: 'auction-123',
      sellerId: 'seller-456',
    };

    await handler({
      params: { id: 'prod-789' },
      query: {},
      body,
    });

    expect(reservations.reserve).toHaveBeenCalledWith(
      'prod-789',
      'auction-123',
      'seller-456',
    );
  });

  it('registers lifecycle event handlers for auction.started and auction.ended', async () => {
    expect(registeredEvents.has('auction.started')).toBe(true);
    expect(registeredEvents.has('auction.ended')).toBe(true);

    const startedHandler = registeredEvents.get('auction.started')!;
    const mockTx = {} as any;
    const startedEvent = { eventName: 'auction.started' } as any;
    await startedHandler(mockTx, startedEvent);
    expect(lifecycle.handleAuctionStarted).toHaveBeenCalledWith(mockTx, startedEvent);

    const endedHandler = registeredEvents.get('auction.ended')!;
    const endedEvent = { eventName: 'auction.ended' } as any;
    await endedHandler(mockTx, endedEvent);
    expect(lifecycle.handleAuctionEnded).toHaveBeenCalledWith(mockTx, endedEvent);
  });

  it('delegates product_post__api_uploads_cloudinary-signature to CloudinaryService with principal and purpose', async () => {
    const handler = registered.get(
      'product_post__api_uploads_cloudinary-signature',
    );
    if (!handler) {
      throw new Error('Cloudinary signature handler was not registered');
    }

    const principal = { sub: 'user-123', role: 'USER' as const };
    const signatureResponse = {
      cloudName: 'demo',
      apiKey: 'key',
      timestamp: 1700000000,
      signature: 'abc',
      folder: 'online-auction/avatars',
      uploadUrl: 'https://api.cloudinary.com/v1_1/demo/image/upload',
      allowedFormats: ['jpg', 'jpeg', 'png', 'webp'],
      maxFileSizeBytes: 5242880,
    };
    cloudinary.createUploadSignature.mockResolvedValueOnce(signatureResponse);

    const result = await handler({
      params: {},
      query: {},
      body: { purpose: 'avatar' },
      principal,
    });

    expect(cloudinary.createUploadSignature).toHaveBeenCalledWith(
      principal,
      'avatar',
    );
    expect(result).toEqual(signatureResponse);
  });
});
