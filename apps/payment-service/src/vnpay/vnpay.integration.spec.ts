import { afterAll, afterEach, describe, expect, it } from 'vitest';
import pg from 'pg';
import { randomUUID } from 'node:crypto';
import { loadEnv } from '../../../../scripts/platform/env.mjs';
import {
  createPgDatabase,
  integrationEnabled,
} from '../../../../tests/support/pg-database.js';
import { VnpayService } from './vnpay.service.js';
import { signVnpayParams } from './vnpay.crypto.js';

if (integrationEnabled) loadEnv();

describe.skipIf(!integrationEnabled)(
  'VNPay IPN & Return Integration - Outbox, Idempotency & Concurrency',
  () => {
    const pool = new pg.Pool({
      connectionString: process.env.PAYMENT_DATABASE_URL,
      max: 5,
    });
    const db = createPgDatabase(pool);
    const service = new VnpayService(db);

    const originalEnv = { ...process.env };
    const testSecret = 'INTEGRATION_VNPAY_SECRET_KEY_12345';
    const testTmnCode = 'INTVNP01';
    const createdPaymentIds: string[] = [];

    function signCallback(params: Record<string, string>) {
      return {
        ...params,
        vnp_SecureHash: signVnpayParams(params, testSecret),
      };
    }

    afterEach(() => {
      process.env = { ...originalEnv };
    });

    afterAll(async () => {
      try {
        if (createdPaymentIds.length > 0) {
          await pool.query(
            'DELETE FROM "OutboxEvent" WHERE "aggregateId" = ANY($1)',
            [createdPaymentIds],
          );
          await pool.query(
            'DELETE FROM "PaymentAttempt" WHERE "paymentId" = ANY($1)',
            [createdPaymentIds],
          );
          await pool.query('DELETE FROM "Payment" WHERE "id" = ANY($1)', [
            createdPaymentIds,
          ]);
        }
      } finally {
        await pool.end();
      }
    });

    it('creates exactly one payment.succeeded OutboxEvent on valid/concurrent/replayed IPN and never mutates DB on Return', async () => {
      process.env.VNPAY_TMN_CODE = testTmnCode;
      process.env.VNPAY_HASH_SECRET = testSecret;

      const paymentId = randomUUID();
      const orderId = randomUUID();
      const userId = randomUUID();
      const attemptId = randomUUID();
      const providerReference = randomUUID().replaceAll('-', '');
      const txnNo = `VNPINT${Date.now()}`;
      createdPaymentIds.push(paymentId);

      await pool.query(
        `INSERT INTO "Payment" ("id", "orderId", "userId", "amount", "currency", "status", "createdAt", "updatedAt")
         VALUES ($1, $2, $3, 350000, 'VND', 'PENDING'::"PaymentStatus", timezone('UTC', now()), timezone('UTC', now()))`,
        [paymentId, orderId, userId],
      );
      await pool.query(
        `INSERT INTO "PaymentAttempt" ("id", "paymentId", "paymentMethod", "providerReference", "status", "expiresAt", "createdAt", "updatedAt")
         VALUES ($1, $2, 'VNPAY'::"PaymentMethod", $3, 'PENDING'::"PaymentStatus", timezone('UTC', now()) + interval '15 minutes', timezone('UTC', now()), timezone('UTC', now()))`,
        [attemptId, paymentId, providerReference],
      );

      const validQuery = signCallback({
        vnp_TmnCode: testTmnCode,
        vnp_Amount: '35000000',
        vnp_TxnRef: providerReference,
        vnp_ResponseCode: '00',
        vnp_TransactionStatus: '00',
        vnp_TransactionNo: txnNo,
        vnp_PayDate: '20261111173000',
      });

      // Return URL must not mutate Payment or Attempt
      const retRes = service.handleReturn(validQuery);
      expect(retRes).toEqual({ RspCode: '00', Message: 'Payment verified' });

      const beforeIpn = await pool.query<{ status: string }>(
        'SELECT status FROM "Payment" WHERE id = $1',
        [paymentId],
      );
      expect(beforeIpn.rows[0].status).toBe('PENDING');

      // Concurrent duplicate IPN requests
      const [res1, res2] = await Promise.all([
        service.handleIpn(validQuery, randomUUID()),
        service.handleIpn(validQuery, randomUUID()),
      ]);
      expect(
        [res1.RspCode, res2.RspCode].sort(),
      ).toEqual(['00', '02']);

      // Replay IPN again
      const res3 = await service.handleIpn(validQuery, randomUUID());
      expect(res3).toEqual({ RspCode: '02', Message: 'Order already confirmed' });

      const outboxRows = await pool.query<{
        aggregateVersion: number;
        routingKey: string;
        envelope: {
          payload: {
            paymentMethod: string;
            transactionId: string;
            paidAt: string;
            amount: string;
          };
        };
      }>(
        'SELECT "aggregateVersion", "routingKey", "envelope" FROM "OutboxEvent" WHERE "aggregateId" = $1',
        [paymentId],
      );
      expect(outboxRows.rowCount).toBe(1);
      expect(outboxRows.rows[0].aggregateVersion).toBe(1);
      expect(outboxRows.rows[0].routingKey).toBe('payment.succeeded');
      expect(outboxRows.rows[0].envelope.payload).toMatchObject({
        paymentMethod: 'VNPAY',
        transactionId: txnNo,
        amount: '350000',
        paidAt: '2026-11-11T10:30:00.000Z',
      });
    });

    it('accepts late VNPay IPN after attempt was lazily marked EXPIRED', async () => {
      process.env.VNPAY_TMN_CODE = testTmnCode;
      process.env.VNPAY_HASH_SECRET = testSecret;

      const paymentId = randomUUID();
      const orderId = randomUUID();
      const userId = randomUUID();
      const attemptId = randomUUID();
      const providerReference = randomUUID().replaceAll('-', '');
      const txnNo = `VNPLATE${Date.now()}`;
      createdPaymentIds.push(paymentId);

      await pool.query(
        `INSERT INTO "Payment" ("id", "orderId", "userId", "amount", "currency", "status", "createdAt", "updatedAt")
         VALUES ($1, $2, $3, 120000, 'VND', 'PENDING'::"PaymentStatus", timezone('UTC', now()), timezone('UTC', now()))`,
        [paymentId, orderId, userId],
      );
      await pool.query(
        `INSERT INTO "PaymentAttempt" ("id", "paymentId", "paymentMethod", "providerReference", "status", "expiresAt", "createdAt", "updatedAt")
         VALUES ($1, $2, 'VNPAY'::"PaymentMethod", $3, 'EXPIRED'::"PaymentStatus", timezone('UTC', now()) - interval '5 minutes', timezone('UTC', now()), timezone('UTC', now()))`,
        [attemptId, paymentId, providerReference],
      );

      const res = await service.handleIpn(
        signCallback({
          vnp_TmnCode: testTmnCode,
          vnp_Amount: '12000000',
          vnp_TxnRef: providerReference,
          vnp_ResponseCode: '00',
          vnp_TransactionStatus: '00',
          vnp_TransactionNo: txnNo,
          vnp_PayDate: '20261111180000',
        }),
        randomUUID(),
      );
      expect(res).toEqual({ RspCode: '00', Message: 'Confirm Success' });

      const paymentRow = await pool.query<{ status: string }>(
        'SELECT status FROM "Payment" WHERE id = $1',
        [paymentId],
      );
      expect(paymentRow.rows[0].status).toBe('SUCCESS');

      const outboxCount = await pool.query(
        'SELECT count(*)::int AS cnt FROM "OutboxEvent" WHERE "aggregateId" = $1',
        [paymentId],
      );
      expect(outboxCount.rows[0].cnt).toBe(1);
    });
  },
);
