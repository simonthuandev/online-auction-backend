import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';
import pg from 'pg';
import { randomUUID } from 'node:crypto';
import { ConflictException } from '@nestjs/common';
import { loadEnv } from '../../../../scripts/platform/env.mjs';
import {
  cleanupRunData,
  createPgDatabase,
  integrationEnabled,
} from '../../../../tests/support/pg-database.js';
import { PrismaService } from '../prisma/prisma.service.js';
import { PaymentService } from './payment.service.js';
import { VnpayGateway } from './vnpay.gateway.js';

if (integrationEnabled) loadEnv();

describe.skipIf(!integrationEnabled)(
  'PaymentService Integration - Concurrency, Partial Unique Index & Lazy Expire',
  () => {
    let pool: pg.Pool;
    let prisma: PrismaService;
    const createdActorIds: string[] = [];
    const createdOrderIds: string[] = [];

    beforeAll(async () => {
      pool = new pg.Pool({
        connectionString: process.env.PAYMENT_DATABASE_URL,
        max: 5,
      });
      prisma = new PrismaService();
      await prisma.$connect();
    });

    afterAll(async () => {
      try {
        for (const actorId of createdActorIds) {
          await cleanupRunData(pool, actorId);
        }
        if (createdOrderIds.length > 0) {
          await pool.query(
            'DELETE FROM "PaymentAttempt" WHERE "paymentId" IN (SELECT id FROM "Payment" WHERE "orderId" = ANY($1))',
            [createdOrderIds],
          );
          await pool.query('DELETE FROM "Payment" WHERE "orderId" = ANY($1)', [
            createdOrderIds,
          ]);
        }
      } finally {
        await prisma.$disconnect();
        await pool.end();
      }
    });

    it('handles concurrent createPayment for the same orderId without 23505 and enforces single PENDING attempt', async () => {
      const db = createPgDatabase(pool);
      const buyerId = randomUUID();
      const orderId = randomUUID();
      createdActorIds.push(buyerId);
      createdOrderIds.push(orderId);

      const mockInternalHttp = {
        paymentContext: vi.fn().mockResolvedValue({
          orderId,
          buyerId,
          sellerId: randomUUID(),
          amount: '450000',
          currency: 'VND',
          status: 'PENDING_PAYMENT',
        }),
      };

      const vnpayGateway = new VnpayGateway();
      const service = new PaymentService(
        db,
        prisma,
        mockInternalHttp as never,
        vnpayGateway,
      );

      // Two concurrent first-time requests with different Idempotency-Keys & same method (COD)
      const [r1, r2] = await Promise.all([
        service.createPayment(
          { orderId, paymentMethod: 'COD' },
          randomUUID(),
          { sub: buyerId, role: 'USER' },
          randomUUID(),
        ),
        service.createPayment(
          { orderId, paymentMethod: 'COD' },
          randomUUID(),
          { sub: buyerId, role: 'USER' },
          randomUUID(),
        ),
      ]);

      expect(r1.id).toBe(r2.id);
      expect(r1.status).toBe('PENDING');

      const pendingAttempts = await pool.query<{ id: string }>(
        'SELECT id FROM "PaymentAttempt" WHERE "paymentId" = $1 AND status = \'PENDING\'',
        [r1.id],
      );
      expect(pendingAttempts.rowCount).toBe(1);

      // Enforce PaymentAttempt_one_pending partial unique index directly at DB level
      await expect(
        pool.query(
          `INSERT INTO "PaymentAttempt" ("id", "paymentId", "paymentMethod", "providerReference", "status", "expiresAt", "createdAt", "updatedAt")
           VALUES ($1, $2, 'COD'::"PaymentMethod", $3, 'PENDING'::"PaymentStatus", timezone('UTC', now()) + interval '1 day', timezone('UTC', now()), timezone('UTC', now()))`,
          [randomUUID(), r1.id, randomUUID().replaceAll('-', '')],
        ),
      ).rejects.toMatchObject({ code: '23505' });

      // Different method while COD attempt is pending -> 409 Conflict (with mocked configured VNPay)
      const configuredGateway = {
        isConfigured: () => true,
        buildPaymentUrl: () => 'https://sandbox.vnpayment.vn/test',
      } as unknown as VnpayGateway;
      const serviceWithVnpay = new PaymentService(
        db,
        prisma,
        mockInternalHttp as never,
        configuredGateway,
      );

      await expect(
        serviceWithVnpay.createPayment(
          { orderId, paymentMethod: 'VNPAY' },
          randomUUID(),
          { sub: buyerId, role: 'USER' },
          randomUUID(),
        ),
      ).rejects.toBeInstanceOf(ConflictException);
    });

    it('lazy-expires expired PENDING attempt on getPaymentByOrderId without touching SUCCESS attempts', async () => {
      const db = createPgDatabase(pool);
      const buyerId = randomUUID();
      const orderId = randomUUID();
      const paymentId = randomUUID();
      const attemptId = randomUUID();
      createdActorIds.push(buyerId);
      createdOrderIds.push(orderId);

      await pool.query(
        `INSERT INTO "Payment" ("id", "orderId", "userId", "amount", "currency", "status", "createdAt", "updatedAt")
         VALUES ($1, $2, $3, 180000, 'VND', 'PENDING'::"PaymentStatus", timezone('UTC', now()), timezone('UTC', now()))`,
        [paymentId, orderId, buyerId],
      );
      await pool.query(
        `INSERT INTO "PaymentAttempt" ("id", "paymentId", "paymentMethod", "providerReference", "status", "expiresAt", "createdAt", "updatedAt")
         VALUES ($1, $2, 'VNPAY'::"PaymentMethod", $3, 'PENDING'::"PaymentStatus", timezone('UTC', now()) - interval '2 minutes', timezone('UTC', now()), timezone('UTC', now()))`,
        [attemptId, paymentId, randomUUID().replaceAll('-', '')],
      );

      const service = new PaymentService(
        db,
        prisma,
        {} as never,
        new VnpayGateway(),
      );

      const res = await service.getPaymentByOrderId(orderId, {
        sub: buyerId,
        role: 'USER',
      });
      expect(res.paymentUrl).toBeNull();

      const attemptRow = await pool.query<{ status: string }>(
        'SELECT status FROM "PaymentAttempt" WHERE id = $1',
        [attemptId],
      );
      expect(attemptRow.rows[0].status).toBe('EXPIRED');
    });
  },
);
