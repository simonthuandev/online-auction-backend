export type ProductStatus =
  'DRAFT' | 'READY' | 'RESERVED' | 'IN_AUCTION' | 'SOLD';

export type ProductCondition = 'NEW' | 'USED' | 'LIKE_NEW';

export type ProductImageInput = {
  url: string;
  isPrimary: boolean;
};

export type ProductSpecification = {
  label: string;
  value: string;
};

export type ProductAppraisal = {
  documentUrl: string;
  title?: string | null;
  issuer?: string | null;
  issuedAt?: string | null;
};

export type CreateProductInput = {
  categoryId: string;
  title: string;
  description: string;
  condition?: ProductCondition;
  images?: ProductImageInput[];
  status?: 'DRAFT' | 'READY';
  specifications?: ProductSpecification[];
  appraisal?: ProductAppraisal | null;
};

export type UpdateProductInput = Partial<{
  categoryId: string;
  title: string;
  description: string;
  condition: ProductCondition;
  images: ProductImageInput[];
  status: 'DRAFT' | 'READY';
  specifications: ProductSpecification[];
  appraisal: ProductAppraisal | null;
}>;

export type ProductResponse = {
  id: string;
  sellerId: string;
  categoryId: string;
  category: {
    id: string;
    name: string;
    description: string | null;
  };
  title: string;
  description: string;
  status: ProductStatus;
  condition: ProductCondition;
  images: ProductImageInput[];
  specifications: ProductSpecification[];
  appraisal: ProductAppraisal | null;
};

export type ProductPage = {
  items: ProductResponse[];
  page: number;
  pageSize: number;
  total: number;
};
