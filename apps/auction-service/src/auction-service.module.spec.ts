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
import { AuctionServiceModule } from './auction-service.module.js';
import { PrismaService } from './prisma/prisma.service.js';
import { AuctionQueryService } from './auction/query/auction-query.service.js';
import { AuctionCreateService } from './auction/create/auction-create.service.js';
import { AuctionLifecycleScheduler } from './auction/lifecycle/auction-lifecycle.scheduler.js';
import { AuctionBidService } from './auction/bid/auction-bid.service.js';

describe('AuctionServiceModule DI', () => {
  it('retains runtime metadata and resolves Auction providers cleanly', async () => {
    const queryTypes = Reflect.getMetadata(
      'design:paramtypes',
      AuctionQueryService,
    ) as unknown[];
    expect(queryTypes).toContain(PrismaService);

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
      imports: [AuctionServiceModule],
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

    expect(moduleRef.get(AuctionQueryService)).toBeInstanceOf(
      AuctionQueryService,
    );
    expect(moduleRef.get(AuctionCreateService)).toBeInstanceOf(
      AuctionCreateService,
    );
    expect(moduleRef.get(AuctionLifecycleScheduler)).toBeInstanceOf(
      AuctionLifecycleScheduler,
    );
    expect(moduleRef.get(AuctionBidService)).toBeInstanceOf(AuctionBidService);
    await moduleRef.close();
  });
});
