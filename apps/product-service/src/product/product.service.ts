import {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  Injectable,
  NotFoundException,
} from '@nestjs/common';
import type {
  CreateProductInput,
  ProductImageInput,
  ProductPage,
  ProductStatus,
  UpdateProductInput,
} from './product.dto.js';
import { toProductPage, toProductResponse } from './product.mapper.js';
import {
  ProductRepository,
  type ProductListFilter,
  type ProductWriteData,
} from './product.repository.js';

const productStatuses: ProductStatus[] = [
  'DRAFT',
  'READY',
  'RESERVED',
  'IN_AUCTION',
  'SOLD',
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
}): ProductListFilter {
  const trimmedCategoryId = filter.categoryId?.trim();
  if (trimmedCategoryId && !uuidPattern.test(trimmedCategoryId)) {
    throw new BadRequestException('Invalid categoryId filter');
  }

  const trimmedSearch = filter.search?.trim();
  const normalizedFilter: ProductListFilter = {
    categoryId: trimmedCategoryId || undefined,
    search: trimmedSearch || undefined,
  };
  const trimmedStatus = filter.status?.trim();
  if (trimmedStatus) {
    assertProductStatus(trimmedStatus);
    normalizedFilter.status = trimmedStatus;
  }
  return normalizedFilter;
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
    },
  ): Promise<ProductPage> {
    const normalizedFilter = normalizeListFilter(filter);
    if (normalizedFilter.status === 'DRAFT')
      return { items: [], page, pageSize, total: 0 };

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
      input.images !== undefined;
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
