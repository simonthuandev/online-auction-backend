import {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  NotFoundException,
} from '@nestjs/common';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  ProductRepository,
  ProductTransaction,
} from './product.repository.js';
import type { ProductRecord } from './product.repository.js';
import { ProductService } from './product.service.js';

const tx = {} as ProductTransaction;

describe('ProductService', () => {
  const products = {
    transaction: vi.fn(),
    categoryExists: vi.fn(),
    create: vi.fn(),
    lockProduct: vi.fn(),
    findInTransaction: vi.fn(),
    update: vi.fn(),
    replaceImages: vi.fn(),
    delete: vi.fn(),
    findById: vi.fn(),
    list: vi.fn(),
    listBySeller: vi.fn(),
  };
  const service = new ProductService(products as unknown as ProductRepository);
  const category = {
    id: 'category-id',
    name: 'Books',
    description: null,
  };
  const product = {
    id: 'product-id',
    sellerId: 'seller-a',
    categoryId: category.id,
    category,
    title: 'Camera',
    description: 'Film camera',
    status: 'DRAFT',
    condition: 'NEW',
    images: [],
    reservedAuctionId: 'private-auction-id',
    reservationSnapshot: { internal: true },
    lastAuctionVersion: 9,
  } as unknown as ProductRecord;

  beforeEach(() => {
    vi.resetAllMocks();
    products.transaction.mockImplementation(
      async (work: (transaction: ProductTransaction) => Promise<unknown>) =>
        work(tx),
    );
    products.categoryExists.mockResolvedValue(true);
    products.create.mockResolvedValue(product);
    products.lockProduct.mockResolvedValue(true);
    products.findInTransaction.mockResolvedValue(product);
    products.update.mockResolvedValue(product);
    products.replaceImages.mockResolvedValue(undefined);
    products.delete.mockResolvedValue(product);
    products.findById.mockResolvedValue(product);
    products.list.mockResolvedValue({ items: [product], total: 1 });
    products.listBySeller.mockResolvedValue({ items: [product], total: 1 });
  });

  it('creates a DRAFT/NEW product using the authenticated seller identity', async () => {
    const response = await service.create('seller-from-principal', {
      categoryId: category.id,
      title: 'Camera',
      description: 'Film camera',
      images: [{ url: 'https://cdn.example.test/camera.jpg', isPrimary: true }],
    });

    expect(products.create).toHaveBeenCalledWith(
      tx,
      expect.objectContaining({
        sellerId: 'seller-from-principal',
        categoryId: category.id,
        condition: 'NEW',
        images: [
          { url: 'https://cdn.example.test/camera.jpg', isPrimary: true },
        ],
      }),
    );
    expect(response).toMatchObject({
      sellerId: 'seller-a',
      status: 'DRAFT',
      condition: 'NEW',
      category,
    });
  });

  it('rejects more than one primary image before opening a write transaction', async () => {
    await expect(
      service.create('seller-a', {
        categoryId: category.id,
        title: 'Camera',
        description: 'Film camera',
        images: [
          { url: 'https://cdn.example.test/a.jpg', isPrimary: true },
          { url: 'https://cdn.example.test/b.jpg', isPrimary: true },
        ],
      }),
    ).rejects.toBeInstanceOf(BadRequestException);
    expect(products.transaction).not.toHaveBeenCalled();
  });

  it('rejects creation as READY', async () => {
    await expect(
      service.create('seller-a', {
        categoryId: category.id,
        title: 'Camera',
        description: 'Film camera',
        status: 'READY',
      }),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('requires an image and a primary image when changing to READY', async () => {
    for (const images of [
      [],
      [{ url: 'https://cdn.example.test/a.jpg', isPrimary: false }],
    ]) {
      products.findInTransaction.mockResolvedValueOnce({
        ...product,
        images,
      } as ProductRecord);
      await expect(
        service.update('product-id', 'seller-a', { status: 'READY' }),
      ).rejects.toBeInstanceOf(BadRequestException);
    }
    expect(products.update).not.toHaveBeenCalled();
  });

  it('forbids another seller from patching or deleting a product', async () => {
    products.findInTransaction.mockResolvedValue({
      ...product,
      sellerId: 'seller-b',
    });

    await expect(
      service.update('product-id', 'seller-a', { title: 'Changed' }),
    ).rejects.toBeInstanceOf(ForbiddenException);
    await expect(
      service.delete('product-id', 'seller-a'),
    ).rejects.toBeInstanceOf(ForbiddenException);
    expect(products.update).not.toHaveBeenCalled();
    expect(products.delete).not.toHaveBeenCalled();
  });

  it.each(['RESERVED', 'IN_AUCTION', 'SOLD'] as const)(
    'rejects patch and delete for %s products',
    async (status) => {
      products.findInTransaction.mockResolvedValue({
        ...product,
        status,
      });

      await expect(
        service.update('product-id', 'seller-a', { title: 'Changed' }),
      ).rejects.toBeInstanceOf(ConflictException);
      await expect(
        service.delete('product-id', 'seller-a'),
      ).rejects.toBeInstanceOf(ConflictException);
      expect(products.update).not.toHaveBeenCalled();
      expect(products.delete).not.toHaveBeenCalled();
    },
  );

  it('returns 404 when creating with a missing category', async () => {
    products.categoryExists.mockResolvedValue(false);

    await expect(
      service.create('seller-a', {
        categoryId: 'missing-category',
        title: 'Camera',
        description: 'Film camera',
      }),
    ).rejects.toBeInstanceOf(NotFoundException);
    expect(products.create).not.toHaveBeenCalled();
  });

  it('always hides DRAFT from list, even when requested explicitly', async () => {
    await expect(service.list(1, 20, { status: 'DRAFT' })).resolves.toEqual({
      items: [],
      page: 1,
      pageSize: 20,
      total: 0,
    });
    expect(products.list).not.toHaveBeenCalled();
  });

  it('ignores empty status/categoryId/search filters and rejects non-UUID categoryId', async () => {
    await service.list(1, 20, { status: '', categoryId: '   ', search: '  ' });
    expect(products.list).toHaveBeenCalledWith(1, 20, {
      categoryId: undefined,
      search: undefined,
    });

    await expect(
      service.list(1, 20, { categoryId: 'not-a-uuid' }),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('maps detail fields explicitly and includes category and images only', async () => {
    products.findById.mockResolvedValue({
      ...product,
      images: [{ url: 'https://cdn.example.test/a.jpg', isPrimary: true }],
    });

    const response = await service.findById('product-id');
    expect(response).toMatchObject({
      category,
      images: [{ url: 'https://cdn.example.test/a.jpg', isPrimary: true }],
    });
    expect(response).not.toHaveProperty('reservedAuctionId');
    expect(response).not.toHaveProperty('reservationSnapshot');
    expect(response).not.toHaveProperty('lastAuctionVersion');
  });

  it('returns 404 for a missing detail product', async () => {
    products.findById.mockResolvedValue(null);
    await expect(service.findById('missing-product')).rejects.toBeInstanceOf(
      NotFoundException,
    );
  });

  it('replaces an image list only after validating it', async () => {
    const images = [
      { url: 'https://cdn.example.test/new.jpg', isPrimary: true },
    ];
    await service.update('product-id', 'seller-a', { images });
    expect(products.replaceImages).toHaveBeenCalledWith(
      tx,
      'product-id',
      images,
    );

    products.findInTransaction.mockResolvedValueOnce(product);
    await expect(
      service.update('product-id', 'seller-a', {
        images: [
          { url: 'https://cdn.example.test/a.jpg', isPrimary: true },
          { url: 'https://cdn.example.test/b.jpg', isPrimary: true },
        ],
      }),
    ).rejects.toBeInstanceOf(BadRequestException);
    expect(products.replaceImages).toHaveBeenCalledTimes(1);
  });

  it('trims title/description and rejects empty strings or empty PATCH payload', async () => {
    await service.create('seller-a', {
      categoryId: category.id,
      title: '  Camera  ',
      description: '  Film camera  ',
    });
    expect(products.create).toHaveBeenCalledWith(
      tx,
      expect.objectContaining({
        title: 'Camera',
        description: 'Film camera',
      }),
    );

    await expect(
      service.create('seller-a', {
        categoryId: category.id,
        title: '   ',
        description: 'Film camera',
      }),
    ).rejects.toBeInstanceOf(BadRequestException);

    await expect(
      service.create('seller-a', {
        categoryId: category.id,
        title: 'Camera',
        description: '   ',
      }),
    ).rejects.toBeInstanceOf(BadRequestException);

    await expect(
      service.update('product-id', 'seller-a', {}),
    ).rejects.toBeInstanceOf(BadRequestException);

    await expect(
      service.update('product-id', 'seller-a', { title: '   ' }),
    ).rejects.toBeInstanceOf(BadRequestException);

    await expect(
      service.update('product-id', 'seller-a', { description: '   ' }),
    ).rejects.toBeInstanceOf(BadRequestException);

    await service.update('product-id', 'seller-a', {
      title: '  Updated Camera  ',
      description: '  Mint  ',
    });
    expect(products.update).toHaveBeenCalledWith(tx, 'product-id', {
      title: 'Updated Camera',
      description: 'Mint',
    });
  });

  it('lists seller products including DRAFT and omits internal reservation fields', async () => {
    const response = await service.listBySeller('seller-a', 1, 20, {
      status: 'DRAFT',
    });

    expect(products.listBySeller).toHaveBeenCalledWith('seller-a', 1, 20, {
      categoryId: undefined,
      search: undefined,
      status: 'DRAFT',
    });
    expect(response.total).toBe(1);
    expect(response.items).toHaveLength(1);
    expect(response.items[0]).toMatchObject({
      id: 'product-id',
      sellerId: 'seller-a',
      status: 'DRAFT',
      category,
    });
    expect(response.items[0]).not.toHaveProperty('reservedAuctionId');
    expect(response.items[0]).not.toHaveProperty('reservationSnapshot');
    expect(response.items[0]).not.toHaveProperty('lastAuctionVersion');
  });

  it.each(['DRAFT', 'READY', 'RESERVED', 'IN_AUCTION', 'SOLD'] as const)(
    'allows filtering seller products by status %s',
    async (status) => {
      const validCategoryId = '11111111-1111-4111-8111-111111111111';
      await service.listBySeller('seller-a', 2, 10, {
        categoryId: ` ${validCategoryId} `,
        status,
        search: '  Film  ',
      });

      expect(products.listBySeller).toHaveBeenCalledWith('seller-a', 2, 10, {
        categoryId: validCategoryId,
        status,
        search: 'Film',
      });
    },
  );

  it('ignores blank filters and validates sellerId, categoryId, and status on listBySeller', async () => {
    await service.listBySeller('seller-a', 1, 20, {
      status: ' ',
      categoryId: '   ',
      search: '  ',
    });
    expect(products.listBySeller).toHaveBeenCalledWith('seller-a', 1, 20, {
      categoryId: undefined,
      search: undefined,
    });

    await expect(
      service.listBySeller(undefined, 1, 20, {}),
    ).rejects.toBeInstanceOf(ForbiddenException);
    await expect(
      service.listBySeller('', 1, 20, {}),
    ).rejects.toBeInstanceOf(ForbiddenException);
    await expect(
      service.listBySeller('seller-a', 1, 20, { categoryId: 'not-a-uuid' }),
    ).rejects.toBeInstanceOf(BadRequestException);
    await expect(
      service.listBySeller('seller-a', 1, 20, { status: 'INVALID' }),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('validates and maps specifications and optional appraisal document', async () => {
    const specs = [
      { label: 'Đường kính', value: '41 mm' },
      { label: 'Bộ máy', value: 'Calibre 3235' },
    ];
    const appraisal = {
      documentUrl: 'https://drive.google.com/file/d/abc123/view',
      title: 'Biên bản VN-2026',
      issuer: 'Viện Ngọc học',
      issuedAt: '2026-05-01',
    };
    products.create.mockResolvedValueOnce({
      ...product,
      specifications: specs,
      appraisal,
    } as unknown as ProductRecord);

    const created = await service.create('seller-a', {
      categoryId: category.id,
      title: 'Rolex Submariner',
      description: '## Chi tiết\nChính hãng',
      specifications: [{ label: ' Đường kính ', value: ' 41 mm ' }, specs[1]],
      appraisal: {
        documentUrl: ' https://drive.google.com/file/d/abc123/view ',
        title: ' Biên bản VN-2026 ',
        issuer: ' Viện Ngọc học ',
        issuedAt: ' 2026-05-01 ',
      },
    });

    expect(created.specifications).toEqual(specs);
    expect(created.appraisal).toEqual(appraisal);

    await expect(
      service.create('seller-a', {
        categoryId: category.id,
        title: 'Bad URL',
        description: 'Desc',
        appraisal: { documentUrl: 'javascript:alert(1)' },
      }),
    ).rejects.toBeInstanceOf(BadRequestException);

    await expect(
      service.create('seller-a', {
        categoryId: category.id,
        title: 'Too many specs',
        description: 'Desc',
        specifications: Array.from({ length: 31 }, (_, i) => ({
          label: `Key ${i}`,
          value: `Val ${i}`,
        })),
      }),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('validates sellerId filter on public product list', async () => {
    const validSellerId = '11111111-1111-4111-8111-111111111111';
    await service.list(1, 12, { sellerId: ` ${validSellerId} ` });
    expect(products.list).toHaveBeenCalledWith(1, 12, {
      categoryId: undefined,
      search: undefined,
      sellerId: validSellerId,
    });

    await expect(
      service.list(1, 12, { sellerId: 'bad-uuid' }),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('supports multi-status (excluding DRAFT), condition, hasAppraisal, and sort on public list', async () => {
    await service.list(1, 12, {
      status: 'READY,IN_AUCTION,DRAFT',
      condition: 'LIKE_NEW',
      hasAppraisal: 'true',
      sort: 'title_asc',
    });

    expect(products.list).toHaveBeenCalledWith(1, 12, {
      categoryId: undefined,
      search: undefined,
      statuses: ['READY', 'IN_AUCTION'],
      condition: 'LIKE_NEW',
      hasAppraisal: true,
      sort: 'title_asc',
    });

    await expect(
      service.list(1, 12, { condition: 'BROKEN' }),
    ).rejects.toBeInstanceOf(BadRequestException);
    await expect(
      service.list(1, 12, { hasAppraisal: 'maybe' }),
    ).rejects.toBeInstanceOf(BadRequestException);
    await expect(
      service.list(1, 12, { sort: 'random' }),
    ).rejects.toBeInstanceOf(BadRequestException);
  });
});
