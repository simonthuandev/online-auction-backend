import { Injectable, OnModuleInit, UnauthorizedException } from '@nestjs/common';
import { HttpHandlers, EventHandlers } from '@app/common';
import {
  CategoryService,
  type CreateCategoryInput,
  type UpdateCategoryInput,
} from './category/category.service.js';
import { ProductService } from './product/product.service.js';
import type {
  CreateProductInput,
  UpdateProductInput,
} from './product/product.dto.js';
import { ReservationService } from './reservation/reservation.service.js';
import type { ReserveProductInput } from './reservation/reservation.dto.js';
import { LifecycleConsumer } from './lifecycle/lifecycle.consumer.js';
import {
  CloudinaryService,
  type CreateCloudinarySignatureInput,
} from './upload/cloudinary.service.js';

/** Register service-owned business handlers here; infrastructure is already wired. */
@Injectable()
export class ServiceHandlers implements OnModuleInit {
  constructor(
    private readonly http: HttpHandlers,
    private readonly events: EventHandlers,
    private readonly categories: CategoryService,
    private readonly products: ProductService,
    private readonly reservations: ReservationService,
    private readonly lifecycle: LifecycleConsumer,
    private readonly cloudinary: CloudinaryService,
  ) {}
  onModuleInit() {
    this.http.register('product_get__api_categories', async (request) =>
      this.categories.list(
        Number(request.query.page ?? 1),
        Number(request.query.pageSize ?? 20),
        typeof request.query.search === 'string' ? request.query.search : '',
      ),
    );
    this.http.register('product_post__api_categories', async (request) => {
      return this.categories.create(
        request.body as CreateCategoryInput,
        request.principal?.role,
      );
    });
    this.http.register('product_patch__api_categories_id', async (request) => {
      return this.categories.update(
        String(request.params.id),
        request.body as UpdateCategoryInput,
        request.principal?.role,
      );
    });
    this.http.register('product_delete__api_categories_id', async (request) => {
      return this.categories.delete(
        String(request.params.id),
        request.principal?.role,
      );
    });
    this.http.register('product_get__api_products', async (request) =>
      this.products.list(
        Number(request.query.page ?? 1),
        Number(request.query.pageSize ?? 20),
        parseProductQueryFilter(request.query),
      ),
    );
    this.http.register('product_get__api_seller_products', async (request) => {
      const sellerId = request.principal?.sub;
      if (!sellerId) {
        throw new UnauthorizedException('Unauthenticated');
      }
      return this.products.listBySeller(
        sellerId,
        Number(request.query.page ?? 1),
        Number(request.query.pageSize ?? 20),
        parseProductQueryFilter(request.query),
      );
    });
    this.http.register('product_post__api_products', async (request) =>
      this.products.create(
        request.principal?.sub,
        request.body as CreateProductInput,
      ),
    );
    this.http.register('product_get__api_products_id', async (request) =>
      this.products.findById(String(request.params.id)),
    );
    this.http.register('product_patch__api_products_id', async (request) =>
      this.products.update(
        String(request.params.id),
        request.principal?.sub,
        request.body as UpdateProductInput,
      ),
    );
    this.http.register('product_delete__api_products_id', async (request) =>
      this.products.delete(String(request.params.id), request.principal?.sub),
    );
    this.http.register(
      'product_put__internal_products_id_auction-reservation',
      async (request) => {
        const body = request.body as ReserveProductInput;
        return this.reservations.reserve(
          String(request.params.id),
          body.auctionId,
          body.sellerId,
        );
      },
    );
    this.http.register(
      'product_post__api_uploads_cloudinary-signature',
      async (request) => {
        const body = request.body as CreateCloudinarySignatureInput;
        return this.cloudinary.createUploadSignature(
          request.principal,
          body.purpose,
        );
      },
    );
    this.events.register('auction.started', async (tx, event) =>
      this.lifecycle.handleAuctionStarted(tx, event),
    );
    this.events.register('auction.ended', async (tx, event) =>
      this.lifecycle.handleAuctionEnded(tx, event),
    );
    this.events.register('order.cancelled', async (tx, event) =>
      this.lifecycle.handleOrderCancelled(tx, event),
    );
  }
}

function trimQueryString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim().length > 0
    ? value.trim()
    : undefined;
}

function parseProductQueryFilter(query?: {
  categoryId?: unknown;
  status?: unknown;
  search?: unknown;
  sellerId?: unknown;
  condition?: unknown;
  hasAppraisal?: unknown;
  sort?: unknown;
}) {
  const sellerId = trimQueryString(query?.sellerId);
  const condition = trimQueryString(query?.condition);
  const hasAppraisal = trimQueryString(query?.hasAppraisal);
  const sort = trimQueryString(query?.sort);
  return {
    categoryId: trimQueryString(query?.categoryId),
    status: trimQueryString(query?.status),
    search: trimQueryString(query?.search),
    ...(sellerId !== undefined ? { sellerId } : {}),
    ...(condition !== undefined ? { condition } : {}),
    ...(hasAppraisal !== undefined ? { hasAppraisal } : {}),
    ...(sort !== undefined ? { sort } : {}),
  };
}
