import { describe, expect, it, vi } from 'vitest';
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
import { OrderServiceModule } from './order-service.module.js';
import { PrismaService } from './prisma/prisma.service.js';
import { OrderQueryService } from './order/query/order-query.service.js';
import { PaymentContextService } from './order/payment-context/payment-context.service.js';
import { OrderConsumer } from './order/order.consumer.js';
import { PaymentConsumer } from './order/payment/payment.consumer.js';

describe('OrderServiceModule DI', () => {
  it('retains runtime PrismaService metadata and resolves Order providers cleanly', async () => {
    const queryTypes = Reflect.getMetadata(
      'design:paramtypes',
      OrderQueryService,
    ) as unknown[];
    const contextTypes = Reflect.getMetadata(
      'design:paramtypes',
      PaymentContextService,
    ) as unknown[];

    expect(queryTypes).toContain(PrismaService);
    expect(contextTypes).toContain(PrismaService);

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
      imports: [OrderServiceModule],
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

    expect(moduleRef.get(OrderQueryService)).toBeInstanceOf(OrderQueryService);
    expect(moduleRef.get(PaymentContextService)).toBeInstanceOf(
      PaymentContextService,
    );
    expect(moduleRef.get(OrderConsumer)).toBeInstanceOf(OrderConsumer);
    expect(moduleRef.get(PaymentConsumer)).toBeInstanceOf(PaymentConsumer);
    await moduleRef.close();
  });
});
