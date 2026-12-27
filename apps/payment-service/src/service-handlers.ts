import { BadRequestException, Injectable, OnModuleInit, Optional } from '@nestjs/common';
import { HttpHandlers, EventHandlers } from '@app/common';
import { PaymentService } from './payment/payment.service.js';
import { CodService } from './payment/cod/cod.service.js';
import { VnpayService } from './vnpay/vnpay.service.js';
import {
  SavedCardService,
  type AddSavedCardInput,
} from './card/saved-card.service.js';
import {
  DepositService,
  type PayDepositInput,
} from './deposit/deposit.service.js';

function extractClientIp(request: {
  headers?: Record<string, unknown>;
  ip?: string;
}): string | undefined {
  const forwarded = request.headers?.['x-forwarded-for'];
  if (typeof forwarded === 'string' && forwarded.trim()) {
    return forwarded.split(',')[0]?.trim();
  }
  if (Array.isArray(forwarded) && typeof forwarded[0] === 'string') {
    return forwarded[0].split(',')[0]?.trim();
  }
  return request.ip;
}

/** Register service-owned business handlers here; infrastructure is already wired. */
@Injectable()
export class ServiceHandlers implements OnModuleInit {
  constructor(
    private readonly http: HttpHandlers,
    private readonly events: EventHandlers,
    private readonly paymentService: PaymentService,
    private readonly codService: CodService,
    private readonly vnpayService: VnpayService,
    @Optional() private readonly savedCardService?: SavedCardService,
    @Optional() private readonly depositService?: DepositService,
  ) {}

  onModuleInit() {
    // [POST] /api/payments (PAY-02)
    this.http.register('payment_post__api_payments', async (request) => {
      const idempotencyKey = String(
        request.headers['idempotency-key'] ||
          request.headers['Idempotency-Key'] ||
          '',
      );
      if (!idempotencyKey) {
        throw new BadRequestException('Idempotency-Key header is required');
      }
      const principal = request.principal!;
      const correlationId = request.requestId;
      const body = request.body as {
        orderId: string;
        paymentMethod: 'COD' | 'VNPAY' | 'CARD';
        cardId?: string;
      };
      return this.paymentService.createPayment(
        body,
        idempotencyKey,
        principal,
        correlationId,
        extractClientIp(request),
      );
    });

    // [GET] /api/payments/order/{orderId} (PAY-02)
    this.http.register(
      'payment_get__api_payments_order_orderId',
      async (request) => {
        const orderId = String(request.params.orderId);
        const principal = request.principal!;
        return this.paymentService.getPaymentByOrderId(
          orderId,
          principal,
          extractClientIp(request),
        );
      },
    );

    // [POST] /api/payments/{id}/cod/confirm (PAY-03)
    this.http.register(
      'payment_post__api_payments_id_cod_confirm',
      async (request) => {
        const paymentId = String(request.params.id);
        const principal = request.principal!;
        const correlationId = request.requestId;
        return this.codService.confirmCodPayment(
          paymentId,
          principal,
          correlationId,
        );
      },
    );

    // [POST] /internal/payments/order/{orderId}/cod/confirm
    this.http.register(
      'payment_post__internal_payments_order_orderId_cod_confirm',
      async (request) => {
        const orderId = String(request.params.orderId);
        const correlationId = request.requestId;
        return this.codService.confirmCodPaymentByOrderId(
          orderId,
          correlationId,
        );
      },
    );

    // [GET] /api/admin/payments/cod
    this.http.register(
      'payment_get__api_admin_payments_cod',
      async (request) => {
        const principal = request.principal!;
        return this.codService.listCodPayments(
          (request.query || {}) as Record<string, unknown>,
          principal,
        );
      },
    );

    // [GET] /api/payments/vnpay/ipn (PAY-04)
    this.http.register(
      'payment_get__api_payments_vnpay_ipn',
      async (request) => {
        return this.vnpayService.handleIpn(
          request.query as Record<string, unknown>,
          request.requestId,
        );
      },
    );

    // [GET] /api/payments/vnpay/return (PAY-04)
    this.http.register(
      'payment_get__api_payments_vnpay_return',
      async (request) => {
        return this.vnpayService.handleReturn(
          request.query as Record<string, unknown>,
        );
      },
    );

    if (this.savedCardService) {
      const cardSvc = this.savedCardService;
      this.http.register(
        'payment_get__api_payment-methods_cards',
        async (request) => cardSvc.listCards(request.principal!.sub),
      );
      this.http.register(
        'payment_post__api_payment-methods_cards',
        async (request) =>
          cardSvc.addCard(
            request.principal!.sub,
            request.body as AddSavedCardInput,
          ),
      );
      this.http.register(
        'payment_delete__api_payment-methods_cards_id',
        async (request) =>
          cardSvc.deleteCard(
            request.principal!.sub,
            String(request.params.id),
          ),
      );
    }

    if (this.depositService) {
      const depSvc = this.depositService;
      this.http.register('payment_post__api_deposits', async (request) => {
        const idempotencyKey = String(
          request.headers['idempotency-key'] ||
            request.headers['Idempotency-Key'] ||
            '',
        );
        return depSvc.payDeposit(
          request.principal!,
          idempotencyKey,
          request.body as PayDepositInput,
          request.requestId,
        );
      });
      this.http.register('payment_get__api_deposits_me', async (request) =>
        depSvc.listMyDeposits(
          request.principal!.sub,
          (request.query || {}) as Record<string, unknown>,
        ),
      );
      this.http.register(
        'payment_get__internal_deposits_check',
        async (request) =>
          depSvc.checkDeposit(
            typeof request.query.auctionId === 'string'
              ? request.query.auctionId
              : '',
            typeof request.query.userId === 'string' ? request.query.userId : '',
          ),
      );
      this.events.register('auction.ended', async (tx, event) =>
        depSvc.handleAuctionEnded(tx, event),
      );
      this.events.register('order.cancelled', async (tx, event) =>
        depSvc.handleOrderCancelled(tx, event),
      );
    }
  }
}
