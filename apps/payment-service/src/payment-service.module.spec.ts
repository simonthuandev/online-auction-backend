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
import { PaymentServiceModule } from './payment-service.module.js';
import { PrismaService } from './prisma/prisma.service.js';
import { PaymentService } from './payment/payment.service.js';
import { CodService } from './payment/cod/cod.service.js';
import { VnpayService } from './vnpay/vnpay.service.js';
import { VnpayGateway } from './payment/vnpay.gateway.js';

describe('PaymentServiceModule DI', () => {
  it('retains runtime PrismaService metadata and resolves Payment providers cleanly', async () => {
    const paymentTypes = Reflect.getMetadata(
      'design:paramtypes',
      PaymentService,
    ) as unknown[];

    expect(paymentTypes).toContain(PrismaService);
    expect(paymentTypes).toContain(VnpayGateway);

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
      imports: [PaymentServiceModule],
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

    expect(moduleRef.get(PaymentService)).toBeInstanceOf(PaymentService);
    expect(moduleRef.get(CodService)).toBeInstanceOf(CodService);
    expect(moduleRef.get(VnpayService)).toBeInstanceOf(VnpayService);
    expect(moduleRef.get(VnpayGateway)).toBeInstanceOf(VnpayGateway);
    await moduleRef.close();
  });
});
