import type { ProductRecord } from './product.repository.js';
import type {
  ProductAppraisal,
  ProductPage,
  ProductResponse,
  ProductSpecification,
} from './product.dto.js';

function parseSpecifications(raw: unknown): ProductSpecification[] {
  if (!Array.isArray(raw)) return [];
  const items: ProductSpecification[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object') continue;
    const record = entry as Record<string, unknown>;
    if (typeof record.label === 'string' && typeof record.value === 'string') {
      items.push({ label: record.label, value: record.value });
    }
  }
  return items;
}

function parseAppraisal(raw: unknown): ProductAppraisal | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  if (typeof record.documentUrl !== 'string' || !record.documentUrl.trim()) {
    return null;
  }
  return {
    documentUrl: record.documentUrl,
    title: typeof record.title === 'string' ? record.title : null,
    issuer: typeof record.issuer === 'string' ? record.issuer : null,
    issuedAt: typeof record.issuedAt === 'string' ? record.issuedAt : null,
  };
}

export function toProductResponse(product: ProductRecord): ProductResponse {
  return {
    id: product.id,
    sellerId: product.sellerId,
    categoryId: product.categoryId,
    category: {
      id: product.category.id,
      name: product.category.name,
      description: product.category.description,
    },
    title: product.title,
    description: product.description,
    status: product.status,
    condition: product.condition,
    images: product.images.map(({ url, isPrimary }) => ({ url, isPrimary })),
    specifications: parseSpecifications(product.specifications),
    appraisal: parseAppraisal(product.appraisal),
  };
}

export function toProductPage(
  products: ProductRecord[],
  page: number,
  pageSize: number,
  total: number,
): ProductPage {
  return {
    items: products.map(toProductResponse),
    page,
    pageSize,
    total,
  };
}
