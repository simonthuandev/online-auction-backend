import { Inject, Injectable, Logger } from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import {
  PLATFORM_DB,
  type Database,
  type IntegrationEvent,
  enqueueEvent,
} from '@app/common';
import {
  getVnpayConfig,
  normalizeQueryParams,
  parseVnpayGmt7DateToUtc,
  sanitizeProviderResponse,
  verifyVnpaySignature,
} from './vnpay.crypto.js';

export interface VnpayCallbackResponse {
  RspCode: string;
  Message: string;
}

interface AttemptLookupRow {
  id: string;
  paymentId: string;
}

interface PaymentLockRow {
  id: string;
  orderId: string;
  userId: string;
  amount: string;
  currency: string;
  status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
  dbNow: string | Date;
}

interface AttemptLockRow {
  id: string;
  paymentId: string;
  paymentMethod: 'COD' | 'VNPAY';
  providerReference: string;
  status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
  expiresAt: string | Date;
}

const UUID_REGEX =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

@Injectable()
export class VnpayService {
  private readonly logger = new Logger(VnpayService.name);

  constructor(@Inject(PLATFORM_DB) private readonly db: Database) {}

  /**
   * Server-to-server VNPay IPN handler (always resolves to HTTP 200 { RspCode, Message }).
   */
  async handleIpn(
    rawQuery: Record<string, unknown> | undefined,
    correlationId?: string,
  ): Promise<VnpayCallbackResponse> {
    try {
      const config = getVnpayConfig();
      if (!config.hashSecret) {
        return { RspCode: '99', Message: 'VNPay is not configured' };
      }

      const params = normalizeQueryParams(rawQuery);
      if (!verifyVnpaySignature(params, config.hashSecret)) {
        return { RspCode: '97', Message: 'Invalid checksum' };
      }

      if (
        params.vnp_TmnCode &&
        config.tmnCode &&
        params.vnp_TmnCode !== config.tmnCode
      ) {
        return { RspCode: '99', Message: 'Invalid merchant code' };
      }

      const txnRef = params.vnp_TxnRef?.trim();
      const rawAmount = params.vnp_Amount?.trim();
      if (!txnRef || !rawAmount) {
        return { RspCode: '99', Message: 'Invalid parameters' };
      }
      if (!/^[1-9][0-9]*$/.test(rawAmount)) {
        return { RspCode: '04', Message: 'Invalid amount' };
      }

      return await this.db.transaction<VnpayCallbackResponse>(async (tx) => {
        const foundAttempts = await tx.query<AttemptLookupRow>(
          'SELECT id, "paymentId" FROM "PaymentAttempt" WHERE "providerReference" = $1 AND "paymentMethod" = \'VNPAY\'::"PaymentMethod"',
          txnRef,
        );
        const target = foundAttempts[0];
        if (!target) {
          return { RspCode: '01', Message: 'Order not found' };
        }

        // Lock Payment BEFORE PaymentAttempt to match PaymentService/CodService lock order.
        const payments = await tx.query<PaymentLockRow>(
          'SELECT id, "orderId", "userId", amount::text, currency, status, to_char(timezone(\'UTC\', now()), \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\') AS "dbNow" FROM "Payment" WHERE id = $1 FOR UPDATE',
          target.paymentId,
        );
        const payment = payments[0];
        if (!payment) {
          return { RspCode: '01', Message: 'Order not found' };
        }

        const attempts = await tx.query<AttemptLockRow>(
          'SELECT id, "paymentId", "paymentMethod", "providerReference", status, "expiresAt" FROM "PaymentAttempt" WHERE id = $1 FOR UPDATE',
          target.id,
        );
        const attempt = attempts[0];
        if (!attempt) {
          return { RspCode: '01', Message: 'Order not found' };
        }

        const wholeAmount = String(payment.amount).split('.')[0];
        if (!/^[1-9][0-9]*$/.test(wholeAmount)) {
          return { RspCode: '99', Message: 'Invalid stored payment amount' };
        }
        if (BigInt(rawAmount) !== BigInt(wholeAmount) * 100n) {
          return { RspCode: '04', Message: 'Invalid amount' };
        }

        if (attempt.status === 'SUCCESS' || attempt.status === 'FAILED') {
          return { RspCode: '02', Message: 'Order already confirmed' };
        }

        const sanitized = sanitizeProviderResponse(params);
        const dbNow = payment.dbNow ? new Date(payment.dbNow) : new Date();
        const isSuccess =
          params.vnp_ResponseCode === '00' &&
          (!params.vnp_TransactionStatus ||
            params.vnp_TransactionStatus === '00');

        if (!isSuccess) {
          await tx.execute(
            'UPDATE "PaymentAttempt" SET status = \'FAILED\'::"PaymentStatus", "providerResponse" = $1::jsonb, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $2',
            JSON.stringify(sanitized),
            attempt.id,
          );
          return { RspCode: '00', Message: 'Confirm Success' };
        }

        const parsedPayDate = params.vnp_PayDate
          ? parseVnpayGmt7DateToUtc(params.vnp_PayDate)
          : null;
        const paidAtUtc = parsedPayDate ?? dbNow;
        const transactionId =
          params.vnp_TransactionNo?.trim() || `VNPAY-${attempt.providerReference}`;

        if (payment.status === 'SUCCESS') {
          // Late/secondary VNPay payment succeeded after another attempt already settled Payment:
          // record attempt and flag for manual refund without emitting a second payment.succeeded event.
          const annotatedResponse = {
            ...sanitized,
            manualRefundRequired: true,
            reason: 'PAYMENT_ALREADY_SUCCEEDED',
          };
          await tx.execute(
            'UPDATE "PaymentAttempt" SET status = \'SUCCESS\'::"PaymentStatus", "transactionId" = $1, "paidAt" = $2::timestamp, "providerResponse" = $3::jsonb, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $4',
            transactionId,
            paidAtUtc.toISOString(),
            JSON.stringify(annotatedResponse),
            attempt.id,
          );
          this.logger.warn(
            `Payment ${payment.id} already SUCCESS; recorded late VNPay attempt ${attempt.id} for manual refund`,
          );
          return { RspCode: '02', Message: 'Order already confirmed' };
        }

        await tx.execute(
          'UPDATE "PaymentAttempt" SET status = \'SUCCESS\'::"PaymentStatus", "transactionId" = $1, "paidAt" = $2::timestamp, "providerResponse" = $3::jsonb, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $4',
          transactionId,
          paidAtUtc.toISOString(),
          JSON.stringify(sanitized),
          attempt.id,
        );

        await tx.execute(
          'UPDATE "Payment" SET status = \'SUCCESS\'::"PaymentStatus", "paidAt" = $1::timestamp, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $2',
          paidAtUtc.toISOString(),
          payment.id,
        );

        const event: IntegrationEvent = {
          eventId: randomUUID(),
          eventName: 'payment.succeeded',
          schemaVersion: 1,
          occurredAt: dbNow.toISOString(),
          producer: 'payment',
          aggregateId: payment.id,
          aggregateVersion: 1,
          correlationId:
            correlationId && UUID_REGEX.test(correlationId)
              ? correlationId
              : randomUUID(),
          payload: {
            paymentId: payment.id,
            orderId: payment.orderId,
            userId: payment.userId,
            amount: wholeAmount,
            currency: 'VND',
            paymentMethod: 'VNPAY',
            transactionId,
            paidAt: paidAtUtc.toISOString(),
          },
        };

        await enqueueEvent(tx, event);
        return { RspCode: '00', Message: 'Confirm Success' };
      });
    } catch (err) {
      this.logger.error(
        `Unexpected error handling VNPay IPN: ${err instanceof Error ? err.message : String(err)}`,
      );
      return { RspCode: '99', Message: 'Unknown error' };
    }
  }

  /**
   * Read-only VNPay Return URL signature verification for UI display (never mutates DB state).
   */
  handleReturn(
    rawQuery: Record<string, unknown> | undefined,
  ): VnpayCallbackResponse {
    const config = getVnpayConfig();
    if (!config.hashSecret) {
      return { RspCode: '99', Message: 'VNPay is not configured' };
    }

    const params = normalizeQueryParams(rawQuery);
    if (!verifyVnpaySignature(params, config.hashSecret)) {
      return { RspCode: '97', Message: 'Invalid checksum' };
    }

    const isSuccess =
      params.vnp_ResponseCode === '00' &&
      (!params.vnp_TransactionStatus || params.vnp_TransactionStatus === '00');
    if (isSuccess) {
      return { RspCode: '00', Message: 'Payment verified' };
    }

    return {
      RspCode: params.vnp_ResponseCode?.trim() || '99',
      Message: 'Payment failed',
    };
  }
}
