import {
  Injectable,
  OnModuleInit,
  Optional,
  UnauthorizedException,
} from '@nestjs/common';
import { HttpHandlers, EventHandlers, type AuthRequest } from '@app/common';
import { AuctionQueryService } from './auction/query/auction-query.service.js';
import { AuctionCreateService } from './auction/create/auction-create.service.js';
import { AuctionBidService } from './auction/bid/auction-bid.service.js';
import { AuctionDepositService } from './auction/deposit/auction-deposit.service.js';

/** Register service-owned business handlers here; infrastructure is already wired. */
@Injectable()
export class ServiceHandlers implements OnModuleInit {
  constructor(
    private readonly http: HttpHandlers,
    private readonly events: EventHandlers,
    private readonly auctionQuery: AuctionQueryService,
    private readonly auctionCreate: AuctionCreateService,
    private readonly auctionBid: AuctionBidService,
    @Optional() private readonly auctionDeposit?: AuctionDepositService,
  ) {}

  onModuleInit() {
    this.http.register('auction_get__api_auctions', async (request: AuthRequest) => {
      return this.auctionQuery.listAuctions(request.query || {});
    });

    this.http.register(
      'auction_get__api_seller_auctions',
      async (request: AuthRequest) => {
        const sellerId = request.principal?.sub;
        if (!sellerId) {
          throw new UnauthorizedException('Unauthenticated');
        }
        return this.auctionQuery.listSellerAuctions(
          sellerId,
          request.query || {},
        );
      },
    );

    this.http.register('auction_post__api_auctions', async (request: AuthRequest) => {
      const sellerId = request.principal?.sub;
      if (!sellerId) {
        throw new UnauthorizedException('Unauthenticated');
      }
      const idempotencyKey = String(
        request.headers['idempotency-key'] ||
          request.headers['Idempotency-Key'] ||
          '',
      );
      return this.auctionCreate.createAuction(
        sellerId,
        idempotencyKey,
        request.body,
      );
    });

    this.http.register('auction_get__api_auctions_id', async (request: AuthRequest) => {
      return this.auctionQuery.getAuctionById(String(request.params.id));
    });

    this.http.register(
      'auction_get__api_auctions_id_bids',
      async (request: AuthRequest) => {
        return this.auctionQuery.getAuctionBids(
          String(request.params.id),
          request.query || {},
        );
      },
    );

    this.http.register(
      'auction_post__api_auctions_id_bids',
      async (request: AuthRequest) => {
        const bidderId = request.principal?.sub;
        if (!bidderId) {
          throw new UnauthorizedException('Unauthenticated');
        }
        const idempotencyKey = String(
          request.headers['idempotency-key'] ||
            request.headers['Idempotency-Key'] ||
            '',
        );
        return this.auctionBid.placeBid(
          bidderId,
          String(request.params.id),
          idempotencyKey,
          request.body,
        );
      },
    );

    if (this.auctionDeposit) {
      const depositService = this.auctionDeposit;
      this.http.register(
        'auction_get__api_auctions_id_deposit-status',
        async (request: AuthRequest) => {
          const userId = request.principal?.sub;
          if (!userId) {
            throw new UnauthorizedException('Unauthenticated');
          }
          return depositService.getMyDepositStatus(
            String(request.params.id),
            userId,
            request.requestId,
          );
        },
      );

      this.http.register(
        'auction_get__internal_auctions_id_deposit-context',
        async (request: AuthRequest) => {
          return depositService.getDepositContext(String(request.params.id));
        },
      );

      for (const eventName of [
        'deposit.held',
        'deposit.refunded',
        'deposit.forfeited',
      ] as const) {
        this.events.register(eventName, async (tx, event) =>
          depositService.handleDepositEvent(tx, event),
        );
      }
    }
  }
}
