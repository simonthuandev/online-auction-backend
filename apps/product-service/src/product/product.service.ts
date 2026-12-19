import {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  Injectable,
  NotFoundException,
} from '@nestjs/common';
import { Prisma } from '@prisma/client/product/index.js';
import type {
  CreateProductInput,
  ProductAppraisal,
  ProductCondition,
  ProductImageInput,
  ProductPage,
  ProductSpecification,
  ProductStatus,
  UpdateProductInput,
} from './product.dto.js';
import { toProductPage, toProductResponse } from './product.mapper.js';
import {
  ProductRepository,
  type ProductListFilter,
  type ProductSortOption,
  type ProductWriteData,
} from './product.repository.js';

const productStatuses: ProductStatus[] = [
  'DRAFT',
  'READY',
  'RESERVED',
  'IN_AUCTION',
  'SOLD',
];

const productConditions: ProductCondition[] = ['NEW', 'USED', 'LIKE_NEW'];

const productSortOptions: ProductSortOption[] = [
  'newest',
  'oldest',
  'title_asc',
  'title_desc',
];

function assertImagePrimaries(images: ProductImageInput[]) {
  if (images.filter((image) => image.isPrimary).length > 1)
    throw new BadRequestException('Only one primary image is allowed');
}

function assertReadyImages(images: ProductImageInput[]) {
  if (
    images.length === 0 ||
    images.filter((image) => image.isPrimary).length !== 1
  )
    throw new BadRequestException(
      'A READY product must have exactly one primary image',
    );
}

function assertEditableStatus(status: ProductStatus) {
  if (status !== 'DRAFT' && status !== 'READY')
    throw new ConflictException(
      'Product cannot be changed in its current state',
    );
}

function assertProductStatus(value: string): asserts value is ProductStatus {
  if (!productStatuses.includes(value as ProductStatus))
    throw new BadRequestException('Invalid product status filter');
}

const uuidPattern =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function normalizeListFilter(filter: {
  categoryId?: string;
  status?: string;
  search?: string;
  sellerId?: string;
  condition?: string;
  hasAppraisal?: string;
  sort?: string;
}): ProductListFilter {
  const trimmedCategoryId = filter.categoryId?.trim();
  if (trimmedCategoryId && !uuidPattern.test(trimmedCategoryId)) {
    throw new BadRequestException('Invalid categoryId filter');
  }

  const trimmedSellerId = filter.sellerId?.trim();
  if (trimmedSellerId && !uuidPattern.test(trimmedSellerId)) {
    throw new BadRequestException('Invalid sellerId filter');
  }

  const trimmedSearch = filter.search?.trim();
  const normalizedFilter: ProductListFilter = {
    categoryId: trimmedCategoryId || undefined,
    search: trimmedSearch || undefined,
    ...(trimmedSellerId ? { sellerId: trimmedSellerId } : {}),
  };

  const trimmedStatus = filter.status?.trim();
  if (trimmedStatus) {
    const parts = Array.from(
      new Set(
        trimmedStatus
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean),
      ),
    );
    if (parts.length <= 1) {
      assertProductStatus(trimmedStatus);
      normalizedFilter.status = trimmedStatus;
    } else {
      for (const part of parts) {
        assertProductStatus(part);
      }
      normalizedFilter.statuses = parts as ProductStatus[];
    }
  }

  const trimmedCondition = filter.condition?.trim();
  if (trimmedCondition) {
    if (!productConditions.includes(trimmedCondition as ProductCondition)) {
      throw new BadRequestException('Invalid product condition filter');
    }
    normalizedFilter.condition = trimmedCondition as ProductCondition;
  }

  const trimmedHasAppraisal = filter.hasAppraisal?.trim().toLowerCase();
  if (trimmedHasAppraisal) {
    if (trimmedHasAppraisal === 'true') {
      normalizedFilter.hasAppraisal = true;
    } else if (trimmedHasAppraisal === 'false') {
      normalizedFilter.hasAppraisal = false;
    } else {
      throw new BadRequestException('Invalid hasAppraisal filter');
    }
  }

  const trimmedSort = filter.sort?.trim();
  if (trimmedSort) {
    if (!productSortOptions.includes(trimmedSort as ProductSortOption)) {
      throw new BadRequestException('Invalid product sort option');
    }
    normalizedFilter.sort = trimmedSort as ProductSortOption;
  }

  return normalizedFilter;
}

const MAX_SPECIFICATIONS = 30;

function normalizeSpecifications(
  raw: ProductSpecification[] | undefined,
): ProductSpecification[] | undefined {
  if (raw === undefined) return undefined;
  if (!Array.isArray(raw)) {
    throw new BadRequestException('specifications must be an array');
  }
  if (raw.length > MAX_SPECIFICATIONS) {
    throw new BadRequestException(
      `At most ${MAX_SPECIFICATIONS} specifications are allowed`,
    );
  }
  return raw.map((item, idx) => {
    if (!item || typeof item !== 'object') {
      throw new BadRequestException(
        `Specification #${idx + 1} must be an object`,
      );
    }
    const label = typeof item.label === 'string' ? item.label.trim() : '';
    const value = typeof item.value === 'string' ? item.value.trim() : '';
    if (!label || label.length > 100) {
      throw new BadRequestException(
        `Specification #${idx + 1} label must be 1..100 characters`,
      );
    }
    if (!value || value.length > 300) {
      throw new BadRequestException(
        `Specification #${idx + 1} value must be 1..300 characters`,
      );
    }
    return { label, value };
  });
}

function normalizeOptionalAppraisalText(
  value: unknown,
  field: string,
  maxLength: number,
): string | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'string') {
    throw new BadRequestException(`appraisal.${field} must be a string`);
  }
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (trimmed.length > maxLength) {
    throw new BadRequestException(
      `appraisal.${field} must be at most ${maxLength} characters`,
    );
  }
  return trimmed;
}

function normalizeAppraisal(
  raw: ProductAppraisal | null | undefined,
): ProductAppraisal | null | undefined {
  if (raw === undefined) return undefined;
  if (raw === null) return null;
  if (typeof raw !== 'object' || Array.isArray(raw)) {
    throw new BadRequestException('appraisal must be an object or null');
  }

  const rawUrl =
    typeof raw.documentUrl === 'string' ? raw.documentUrl.trim() : '';
  if (!rawUrl || rawUrl.length > 2048) {
    throw new BadRequestException(
      'appraisal.documentUrl must be a non-empty URL (max 2048 characters)',
    );
  }
  let parsedUrl: URL;
  try {
    parsedUrl = new URL(rawUrl);
  } catch {
    throw new BadRequestException(
      'appraisal.documentUrl must be a valid http or https URL',
    );
  }
  if (parsedUrl.protocol !== 'http:' && parsedUrl.protocol !== 'https:') {
    throw new BadRequestException(
      'appraisal.documentUrl must use http:// or https://',
    );
  }

  return {
    documentUrl: rawUrl,
    title: normalizeOptionalAppraisalText(raw.title, 'title', 150),
    issuer: normalizeOptionalAppraisalText(raw.issuer, 'issuer', 150),
    issuedAt: normalizeOptionalAppraisalText(raw.issuedAt, 'issuedAt', 50),
  };
}

@Injectable()
export class ProductService {
  constructor(private readonly products: ProductRepository) {}

  async create(sellerId: string | undefined, input: CreateProductInput) {
    if (!sellerId) throw new ForbiddenException('Seller identity is required');
    if (input.status !== undefined && input.status !== 'DRAFT')
      throw new BadRequestException('Products must be created as DRAFT');

    const title = input.title.trim();
    const description = input.description.trim();
    if (!title) throw new BadRequestException('Product title must not be empty');
    if (!description)
      throw new BadRequestException('Product description must not be empty');

    const images = input.images ?? [];
    assertImagePrimaries(images);
    const specifications = normalizeSpecifications(input.specifications);
    const appraisal = normalizeAppraisal(input.appraisal);

    return this.products.transaction(async (tx) => {
      if (!(await this.products.categoryExists(tx, input.categoryId)))
        throw new NotFoundException('Category not found');
      const product = await this.products.create(tx, {
        sellerId,
        categoryId: input.categoryId,
        title,
        description,
        condition: input.condition ?? 'NEW',
        images,
        ...(specifications !== undefined
          ? { specifications: specifications as unknown as Prisma.InputJsonValue }
          : {}),
        ...(appraisal !== undefined
          ? {
              appraisal:
                appraisal === null
                  ? Prisma.DbNull
                  : (appraisal as unknown as Prisma.InputJsonValue),
            }
          : {}),
      });
      return toProductResponse(product);
    });
  }

  async list(
    page: number,
    pageSize: number,
    filter: {
      categoryId?: string;
      status?: string;
      search?: string;
      sellerId?: string;
      condition?: string;
      hasAppraisal?: string;
      sort?: string;
    },
  ): Promise<ProductPage> {
    const normalizedFilter = normalizeListFilter(filter);
    if (normalizedFilter.status === 'DRAFT') {
      return { items: [], page, pageSize, total: 0 };
    }
    if (normalizedFilter.statuses) {
      const publicStatuses = normalizedFilter.statuses.filter(
        (s) => s !== 'DRAFT',
      );
      if (publicStatuses.length === 0) {
        return { items: [], page, pageSize, total: 0 };
      }
      normalizedFilter.statuses = publicStatuses;
    }

    const result = await this.products.list(page, pageSize, normalizedFilter);
    return toProductPage(result.items, page, pageSize, result.total);
  }

  async listBySeller(
    sellerId: string | undefined,
    page: number,
    pageSize: number,
    filter: {
      categoryId?: string;
      status?: string;
      search?: string;
      condition?: string;
      hasAppraisal?: string;
      sort?: string;
    },
  ): Promise<ProductPage> {
    if (!sellerId) throw new ForbiddenException('Seller identity is required');
    const normalizedFilter = normalizeListFilter(filter);
    const result = await this.products.listBySeller(
      sellerId,
      page,
      pageSize,
      normalizedFilter,
    );
    return toProductPage(result.items, page, pageSize, result.total);
  }

  async findById(id: string) {
    const product = await this.products.findById(id);
    if (!product) throw new NotFoundException('Product not found');
    return toProductResponse(product);
  }

  async update(
    id: string,
    sellerId: string | undefined,
    input: UpdateProductInput,
  ) {
    if (!sellerId) throw new ForbiddenException('Seller identity is required');

    const hasAnyField =
      input.categoryId !== undefined ||
      input.title !== undefined ||
      input.description !== undefined ||
      input.condition !== undefined ||
      input.status !== undefined ||
      input.images !== undefined ||
      input.specifications !== undefined ||
      input.appraisal !== undefined;
    if (!hasAnyField) {
      throw new BadRequestException('At least one field must be provided');
    }

    const trimmedTitle =
      input.title !== undefined ? input.title.trim() : undefined;
    if (trimmedTitle !== undefined && !trimmedTitle) {
      throw new BadRequestException('Product title must not be empty');
    }

    const trimmedDescription =
      input.description !== undefined ? input.description.trim() : undefined;
    if (trimmedDescription !== undefined && !trimmedDescription) {
      throw new BadRequestException('Product description must not be empty');
    }

    const specifications = normalizeSpecifications(input.specifications);
    const appraisal = normalizeAppraisal(input.appraisal);

    return this.products.transaction(async (tx) => {
      if (!(await this.products.lockProduct(tx, id)))
        throw new NotFoundException('Product not found');
      const existing = await this.products.findInTransaction(tx, id);
      if (!existing) throw new NotFoundException('Product not found');
      if (existing.sellerId !== sellerId)
        throw new ForbiddenException('Product belongs to another seller');
      assertEditableStatus(existing.status);

      const nextStatus = input.status ?? existing.status;
      const nextImages = input.images ?? existing.images;
      assertImagePrimaries(nextImages);
      if (nextStatus === 'READY') assertReadyImages(nextImages);
      if (input.categoryId !== undefined) {
        if (!(await this.products.categoryExists(tx, input.categoryId)))
          throw new NotFoundException('Category not found');
      }

      const data: ProductWriteData = {};
      if (input.categoryId !== undefined) data.categoryId = input.categoryId;
      if (trimmedTitle !== undefined) data.title = trimmedTitle;
      if (trimmedDescription !== undefined)
        data.description = trimmedDescription;
      if (input.condition !== undefined) data.condition = input.condition;
      if (input.status !== undefined) data.status = input.status;
      if (specifications !== undefined) {
        data.specifications = specifications as unknown as Prisma.InputJsonValue;
      }
      if (appraisal !== undefined) {
        data.appraisal =
          appraisal === null
            ? Prisma.DbNull
            : (appraisal as unknown as Prisma.InputJsonValue);
      }

      if (input.images !== undefined)
        await this.products.replaceImages(tx, id, input.images);
      const product =
        Object.keys(data).length > 0
          ? await this.products.update(tx, id, data)
          : await this.products.findInTransaction(tx, id);
      if (!product) throw new NotFoundException('Product not found');
      return toProductResponse(product);
    });
  }

  async delete(id: string, sellerId: string | undefined) {
    if (!sellerId) throw new ForbiddenException('Seller identity is required');

    await this.products.transaction(async (tx) => {
      if (!(await this.products.lockProduct(tx, id)))
        throw new NotFoundException('Product not found');
      const product = await this.products.findInTransaction(tx, id);
      if (!product) throw new NotFoundException('Product not found');
      if (product.sellerId !== sellerId)
        throw new ForbiddenException('Product belongs to another seller');
      assertEditableStatus(product.status);
      await this.products.delete(tx, id);
    });
    return { deleted: true as const };
  }
}
