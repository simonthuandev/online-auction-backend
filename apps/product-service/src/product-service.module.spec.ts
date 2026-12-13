import { describe, it, expect, vi } from 'vitest';
import { Test } from '@nestjs/testing';
import {
  AccessTokens,
  EventHandlers,
  HttpHandlers,
  InternalHttp,
  PLATFORM_DB,
  PlatformRedis,
  Realtime,
  RmqService,
} from '../../../libs/common/src/index.js';
import { ProductServiceModule } from './product-service.module.js';
import { PrismaService } from './prisma/prisma.service.js';
import { ProductRepository } from './product/product.repository.js';
import { ReservationRepository } from './reservation/reservation.repository.js';
import { CloudinaryService } from './upload/cloudinary.service.js';

describe('ProductServiceModule DI', () => {
  it('retains runtime PrismaService metadata and resolves repositories cleanly', async () => {
    const productRepoTypes = Reflect.getMetadata(
      'design:paramtypes',
      ProductRepository,
    ) as unknown[];
    const reservationRepoTypes = Reflect.getMetadata(
      'design:paramtypes',
      ReservationRepository,
    ) as unknown[];

    expect(productRepoTypes).toContain(PrismaService);
    expect(reservationRepoTypes).toContain(PrismaService);

    const mockPrisma = {
      $queryRawUnsafe: vi.fn(),
      $executeRawUnsafe: vi.fn(),
      $transaction: vi.fn(),
      $connect: vi.fn(),
      $disconnect: vi.fn(),
    };
    const mockDb = {
      query: vi.fn(),
      execute: vi.fn(),
      transaction: vi.fn(),
    };

    const moduleRef = await Test.createTestingModule({
      imports: [ProductServiceModule],
    })
      .overrideProvider(PrismaService)
      .useValue(mockPrisma)
      .overrideProvider(PLATFORM_DB)
      .useValue(mockDb)
      .overrideProvider(AccessTokens)
      .useValue({ verify: vi.fn(), authorize: vi.fn() })
      .overrideProvider(PlatformRedis)
      .useValue({ client: {}, ping: vi.fn() })
      .overrideProvider(InternalHttp)
      .useValue({})
      .overrideProvider(Realtime)
      .useValue({})
      .overrideProvider(RmqService)
      .useValue({})
      .overrideProvider(EventHandlers)
      .useValue({ register: vi.fn() })
      .overrideProvider(HttpHandlers)
      .useValue({ register: vi.fn() })
      .compile();

    expect(moduleRef.get(ProductRepository)).toBeInstanceOf(ProductRepository);
    expect(moduleRef.get(ReservationRepository)).toBeInstanceOf(
      ReservationRepository,
    );
    expect(moduleRef.get(CloudinaryService)).toBeInstanceOf(CloudinaryService);
    await moduleRef.close();
  });
});
