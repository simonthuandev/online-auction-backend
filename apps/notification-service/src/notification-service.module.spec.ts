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
import { NotificationServiceModule } from './notification-service.module.js';
import { PrismaService } from './prisma/prisma.service.js';
import { NotificationRepository } from './notification/notification.repository.js';
import { NotificationConsumer } from './notification/consumers/notification.consumer.js';
import { EmailService } from './email/email.service.js';

describe('NotificationServiceModule DI', () => {
  it('retains runtime PrismaService metadata and resolves NotificationRepository cleanly', async () => {
    const repoTypes = Reflect.getMetadata(
      'design:paramtypes',
      NotificationRepository,
    ) as unknown[];
    const consumerTypes = Reflect.getMetadata(
      'design:paramtypes',
      NotificationConsumer,
    ) as unknown[];

    expect(repoTypes).toContain(PrismaService);
    expect(consumerTypes).toContain(Realtime);
    expect(consumerTypes).toContain(InternalHttp);
    expect(consumerTypes).toContain(EmailService);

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
      imports: [NotificationServiceModule],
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

    expect(moduleRef.get(NotificationRepository)).toBeInstanceOf(
      NotificationRepository,
    );
    expect(moduleRef.get(EmailService)).toBeInstanceOf(EmailService);
    expect(moduleRef.get(NotificationConsumer)).toBeInstanceOf(
      NotificationConsumer,
    );
    await moduleRef.close();
  });
});
