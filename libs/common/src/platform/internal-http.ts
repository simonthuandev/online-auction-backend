import { Injectable, BadGatewayException } from '@nestjs/common';
import type {
  ProductReservation as Reservation,
  OrderPaymentContext as PaymentContext,
  PaymentPayment,
  PaymentDepositCheckResponse,
  AuctionAuctionDepositContext,
  AuthUserContact as UserContact,
  AuthAdminNotificationRecipients,
} from '../contracts/http.generated.js';
@Injectable()
export class InternalHttp {
  async request<T>(
    url: string,
    method: 'GET' | 'PUT' | 'POST',
    key: string,
    correlationId: string,
    body?: unknown,
  ): Promise<T> {
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const r = await fetch(url, {
          method,
          headers: {
            'content-type': 'application/json',
            'x-service-key': key,
            'x-correlation-id': correlationId,
          },
          ...((method === 'PUT' || method === 'POST') && body !== undefined
            ? { body: JSON.stringify(body) }
            : {}),
          signal: AbortSignal.timeout(3000),
        });
        if ([502, 503, 504].includes(r.status) && attempt === 0) continue;
        if (!r.ok) throw new InternalResponseError(r.status, await r.text());
        return (await r.json()) as T;
      } catch (e) {
        if (e instanceof InternalResponseError) throw e;
        if (attempt === 1)
          throw new BadGatewayException('Internal service unavailable');
      }
    }
    throw new BadGatewayException();
  }
  reserveProduct(
    id: string,
    input: { auctionId: string; sellerId: string },
    correlationId: string,
  ) {
    return this.request<Reservation>(
      `${process.env.PRODUCT_SERVICE_URL}/internal/products/${id}/auction-reservation`,
      'PUT',
      process.env.INTERNAL_AUCTION_KEY!,
      correlationId,
      input,
    );
  }
  paymentContext(id: string, correlationId: string) {
    return this.request<PaymentContext>(
      `${process.env.ORDER_SERVICE_URL}/internal/orders/${id}/payment-context`,
      'GET',
      process.env.INTERNAL_PAYMENT_KEY!,
      correlationId,
    );
  }
  userContact(userId: string, correlationId: string) {
    return this.request<UserContact>(
      `${process.env.AUTH_SERVICE_URL}/internal/users/${encodeURIComponent(userId)}/contact`,
      'GET',
      process.env.INTERNAL_NOTIFICATION_KEY!,
      correlationId,
    );
  }
  adminNotificationRecipients(correlationId: string) {
    return this.request<AuthAdminNotificationRecipients>(
      `${process.env.AUTH_SERVICE_URL}/internal/auth/notification/admin-recipients`,
      'GET',
      process.env.INTERNAL_NOTIFICATION_KEY!,
      correlationId,
    );
  }
  confirmOrderCodPayment(orderId: string, correlationId: string) {
    return this.request<PaymentPayment>(
      `${process.env.PAYMENT_SERVICE_URL || 'http://payment-service:3005'}/internal/payments/order/${encodeURIComponent(orderId)}/cod/confirm`,
      'POST',
      process.env.INTERNAL_PAYMENT_KEY!,
      correlationId,
    );
  }
  auctionDepositContext(auctionId: string, correlationId: string) {
    return this.request<AuctionAuctionDepositContext>(
      `${process.env.AUCTION_SERVICE_URL || 'http://auction-service:3003'}/internal/auctions/${encodeURIComponent(auctionId)}/deposit-context`,
      'GET',
      (process.env.INTERNAL_DEPOSIT_KEY || process.env.PLATFORM_ADMIN_KEY)!,
      correlationId,
    );
  }
  checkDeposit(auctionId: string, userId: string, correlationId: string) {
    return this.request<PaymentDepositCheckResponse>(
      `${process.env.PAYMENT_SERVICE_URL || 'http://payment-service:3005'}/internal/deposits/check?auctionId=${encodeURIComponent(auctionId)}&userId=${encodeURIComponent(userId)}`,
      'GET',
      process.env.INTERNAL_PAYMENT_KEY!,
      correlationId,
    );
  }
}
export class InternalResponseError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}
