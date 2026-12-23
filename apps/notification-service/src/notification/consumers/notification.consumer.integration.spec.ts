import { afterAll, describe, expect, it, vi } from 'vitest';
import pg from 'pg';
import { randomUUID } from 'node:crypto';
import { NotificationConsumer } from './notification.consumer.js';
import { loadEnv } from '../../../../../scripts/platform/env.mjs';
import {
  createPgDatabase,
  integrationEnabled,
  cleanupRunData,
} from '../../../../../tests/support/pg-database.js';
import {
  InternalHttp,
  Realtime,
  type IntegrationEvent,
} from '@app/common';
import type { EmailService } from '../../email/email.service.js';

type BidPlacedEvent = Extract<IntegrationEvent, { eventName: 'bid.placed' }>;
type AuctionEndedEvent = Extract<IntegrationEvent, { eventName: 'auction.ended' }>;
type PaymentSucceededEvent = Extract<IntegrationEvent, { eventName: 'payment.succeeded' }>;
type FraudFlaggedEvent = Extract<IntegrationEvent, { eventName: 'fraud.flagged' }>;

if (integrationEnabled) loadEnv();

describe.skipIf(!integrationEnabled)(
  'NotificationConsumer Integration Tests (Idempotency, Rollback & Realtime)',
  () => {
    const runId = randomUUID();
    const pool = new pg.Pool({
      connectionString: process.env.NOTIFICATION_DATABASE_URL,
      max: 5,
    });
    const db = createPgDatabase(pool);

    const mockRealtime = {
      publishNotification: vi.fn(),
    };
    const mockInternalHttp = {
      userContact: vi.fn(),
      adminNotificationRecipients: vi.fn(),
    };
    const mockEmailService = {
      isEnabled: vi.fn().mockReturnValue(false),
      shouldSendForType: vi.fn().mockReturnValue(true),
      sendNotificationEmail: vi.fn(),
    };
    const consumer = new NotificationConsumer(
      mockRealtime as unknown as Realtime,
      mockInternalHttp as unknown as InternalHttp,
      mockEmailService as unknown as EmailService,
    );

    const createdEventIds: string[] = [];

    afterAll(async () => {
      try {
        for (const eventId of createdEventIds) {
          await pool.query('DELETE FROM "Notification" WHERE "sourceEventId" = $1', [
            eventId,
          ]);
        }
        await cleanupRunData(pool, runId);
      } finally {
        await pool.end();
      }
    });

    it('xử lý cùng event 2 lần -> chỉ 1 bản ghi trong DB và chỉ 1 lần phát socket', async () => {
      const eventId = randomUUID();
      createdEventIds.push(eventId);
      mockRealtime.publishNotification.mockClear();

      const event: BidPlacedEvent = {
        eventId,
        eventName: 'bid.placed',
        schemaVersion: 1,
        occurredAt: new Date().toISOString(),
        producer: 'auction',
        aggregateId: randomUUID(),
        aggregateVersion: 1,
        correlationId: randomUUID(),
        payload: {
          auctionId: randomUUID(),
          productId: randomUUID(),
          productTitle: 'Điện thoại Vertu',
          newBidderId: randomUUID(),
          previousBidderId: randomUUID(),
          currentPrice: '50000000',
          currency: 'VND',
          bidTime: new Date().toISOString(),
        },
      };

      // Lần 1: xử lý trong transaction và chạy callback
      let effect1: (() => void) | void;
      await db.transaction(async (tx) => {
        effect1 = await consumer.handleBidPlaced(tx, event);
      });
      expect(typeof effect1).toBe('function');
      effect1!();

      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);

      // Lần 2: replay cùng event (cùng eventId)
      let effect2: (() => void) | void;
      await db.transaction(async (tx) => {
        effect2 = await consumer.handleBidPlaced(tx, event);
      });

      // Do ON CONFLICT DO NOTHING -> 0 dòng được insert -> effect2 là undefined
      expect(effect2).toBeUndefined();

      // Kiểm tra DB: Chỉ có đúng 1 bản ghi
      const { rows } = await pool.query(
        'SELECT * FROM "Notification" WHERE "sourceEventId" = $1',
        [eventId],
      );
      expect(rows).toHaveLength(1);
      expect(rows[0].userId).toBe(event.payload.previousBidderId);
      expect(rows[0].type).toBe('OUTBID');

      // Socket chỉ phát đúng 1 lần duy nhất từ lần 1
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
    });

    it('lỗi ghi trong transaction -> rollback, không có bản ghi và không phát socket', async () => {
      const eventId = randomUUID();
      createdEventIds.push(eventId);
      mockRealtime.publishNotification.mockClear();

      const event: BidPlacedEvent = {
        eventId,
        eventName: 'bid.placed',
        schemaVersion: 1,
        occurredAt: new Date().toISOString(),
        producer: 'auction',
        aggregateId: randomUUID(),
        aggregateVersion: 1,
        correlationId: randomUUID(),
        payload: {
          auctionId: randomUUID(),
          productId: randomUUID(),
          productTitle: 'Vòng ngọc bích',
          newBidderId: randomUUID(),
          previousBidderId: randomUUID(),
          currentPrice: '10000000',
          currency: 'VND',
          bidTime: new Date().toISOString(),
        },
      };

      // Giả lập transaction bị rollback do lỗi giữa chừng
      await expect(
        db.transaction(async (tx) => {
          await consumer.handleBidPlaced(tx, event);
          throw new Error('SIMULATED_TRANSACTION_FAILURE');
        }),
      ).rejects.toThrow('SIMULATED_TRANSACTION_FAILURE');

      // Kiểm tra DB: Bản ghi không tồn tại do đã bị rollback
      const { rows } = await pool.query(
        'SELECT * FROM "Notification" WHERE "sourceEventId" = $1',
        [eventId],
      );
      expect(rows).toHaveLength(0);

      // Socket không được phát
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
    });

    it('callback chỉ chạy sau khi commit, không phát socket trong transaction', async () => {
      const eventId = randomUUID();
      createdEventIds.push(eventId);
      mockRealtime.publishNotification.mockClear();

      const event: AuctionEndedEvent = {
        eventId,
        eventName: 'auction.ended',
        schemaVersion: 1,
        occurredAt: new Date().toISOString(),
        producer: 'auction',
        aggregateId: randomUUID(),
        aggregateVersion: 1,
        correlationId: randomUUID(),
        payload: {
          auctionId: randomUUID(),
          productId: randomUUID(),
          productTitle: 'Bàn phím cơ',
          productThumbnail: null,
          sellerId: randomUUID(),
          winnerId: randomUUID(),
          finalPrice: '3000000',
          currency: 'VND',
          endedAt: new Date().toISOString(),
        },
      };

      let callback: (() => void) | void;

      await db.transaction(async (tx) => {
        callback = await consumer.handleAuctionEnded(tx, event);
        // Trong transaction: socket chưa hề được gọi
        expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
      });

      // Sau khi transaction commit thành công:
      expect(typeof callback).toBe('function');
      callback!();

      // Socket được phát sau commit
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
    });

    it('socket ném lỗi không làm hỏng transaction hay ảnh hưởng bản ghi DB', async () => {
      const eventId = randomUUID();
      createdEventIds.push(eventId);

      // Giả lập socket ném lỗi
      mockRealtime.publishNotification.mockImplementationOnce(() => {
        throw new Error('SOCKET_CONNECTION_REFUSED');
      });

      const event: BidPlacedEvent = {
        eventId,
        eventName: 'bid.placed',
        schemaVersion: 1,
        occurredAt: new Date().toISOString(),
        producer: 'auction',
        aggregateId: randomUUID(),
        aggregateVersion: 1,
        correlationId: randomUUID(),
        payload: {
          auctionId: randomUUID(),
          productId: randomUUID(),
          productTitle: 'Tai nghe Bluetooth',
          newBidderId: randomUUID(),
          previousBidderId: randomUUID(),
          currentPrice: '1500000',
          currency: 'VND',
          bidTime: new Date().toISOString(),
        },
      };

      let callback: (() => void) | void;
      await db.transaction(async (tx) => {
        callback = await consumer.handleBidPlaced(tx, event);
      });

      expect(typeof callback).toBe('function');
      // Chạy callback: lỗi socket bị bắt và không ném ra ngoài
      expect(() => callback!()).not.toThrow();

      // Bản ghi DB vẫn tồn tại hoàn chỉnh
      const { rows } = await pool.query(
        'SELECT * FROM "Notification" WHERE "sourceEventId" = $1',
        [eventId],
      );
      expect(rows).toHaveLength(1);
      expect(rows[0].userId).toBe(event.payload.previousBidderId);
    });

    describe('payment.succeeded integration', () => {
      it('xử lý cùng event payment.succeeded 2 lần -> chỉ 1 bản ghi và chỉ 1 lần phát socket', async () => {
        const eventId = randomUUID();
        createdEventIds.push(eventId);
        mockRealtime.publishNotification.mockClear();

        const userId = randomUUID();
        const orderId = randomUUID();
        const paymentId = randomUUID();

        const event: PaymentSucceededEvent = {
          eventId,
          eventName: 'payment.succeeded',
          schemaVersion: 1,
          occurredAt: new Date().toISOString(),
          producer: 'payment',
          aggregateId: paymentId,
          aggregateVersion: 1,
          correlationId: randomUUID(),
          payload: {
            paymentId,
            orderId,
            userId,
            amount: '2000000',
            currency: 'VND',
            paymentMethod: 'VNPAY',
            transactionId: 'VNPAY_SECRET_123',
            paidAt: new Date().toISOString(),
          },
        };

        // Lần 1: xử lý trong transaction và chạy callback
        let effect1: (() => void) | void;
        await db.transaction(async (tx) => {
          effect1 = await consumer.handlePaymentSucceeded(tx, event);
        });
        expect(typeof effect1).toBe('function');
        effect1!();

        expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
        expect(mockRealtime.publishNotification).toHaveBeenCalledWith(
          userId,
          expect.objectContaining({
            userId,
            type: 'PAYMENT_SUCCESS',
            metadata: {
              orderId,
              paymentId,
              paymentMethod: 'VNPAY',
            },
          }),
        );

        // Lần 2: replay cùng event
        let effect2: (() => void) | void;
        await db.transaction(async (tx) => {
          effect2 = await consumer.handlePaymentSucceeded(tx, event);
        });

        expect(effect2).toBeUndefined();

        // Kiểm tra DB: Chỉ có đúng 1 bản ghi duy nhất
        const { rows } = await pool.query(
          'SELECT * FROM "Notification" WHERE "sourceEventId" = $1',
          [eventId],
        );
        expect(rows).toHaveLength(1);
        expect(rows[0].userId).toBe(userId);
        expect(rows[0].type).toBe('PAYMENT_SUCCESS');
        expect(rows[0].metadata).toEqual({
          orderId,
          paymentId,
          paymentMethod: 'VNPAY',
        });
        // Tuyệt đối không chứa transactionId trong DB metadata
        expect(rows[0].metadata).not.toHaveProperty('transactionId');

        // Socket chỉ phát đúng 1 lần
        expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
      });

      it('lỗi ghi trong transaction -> rollback, không có bản ghi và không phát socket', async () => {
        const eventId = randomUUID();
        createdEventIds.push(eventId);
        mockRealtime.publishNotification.mockClear();

        const event: PaymentSucceededEvent = {
          eventId,
          eventName: 'payment.succeeded',
          schemaVersion: 1,
          occurredAt: new Date().toISOString(),
          producer: 'payment',
          aggregateId: randomUUID(),
          aggregateVersion: 1,
          correlationId: randomUUID(),
          payload: {
            paymentId: randomUUID(),
            orderId: randomUUID(),
            userId: randomUUID(),
            amount: '500000',
            currency: 'VND',
            paymentMethod: 'COD',
            transactionId: 'COD_TXN_999',
            paidAt: new Date().toISOString(),
          },
        };

        await expect(
          db.transaction(async (tx) => {
            await consumer.handlePaymentSucceeded(tx, event);
            throw new Error('SIMULATED_DB_ERROR_ON_PAYMENT');
          }),
        ).rejects.toThrow('SIMULATED_DB_ERROR_ON_PAYMENT');

        const { rows } = await pool.query(
          'SELECT * FROM "Notification" WHERE "sourceEventId" = $1',
          [eventId],
        );
        expect(rows).toHaveLength(0);
        expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
      });

      it('callback chỉ chạy sau khi commit, không phát socket trong transaction', async () => {
        const eventId = randomUUID();
        createdEventIds.push(eventId);
        mockRealtime.publishNotification.mockClear();

        const event: PaymentSucceededEvent = {
          eventId,
          eventName: 'payment.succeeded',
          schemaVersion: 1,
          occurredAt: new Date().toISOString(),
          producer: 'payment',
          aggregateId: randomUUID(),
          aggregateVersion: 1,
          correlationId: randomUUID(),
          payload: {
            paymentId: randomUUID(),
            orderId: randomUUID(),
            userId: randomUUID(),
            amount: '3500000',
            currency: 'VND',
            paymentMethod: 'VNPAY',
            transactionId: 'VNPAY_SECRET_456',
            paidAt: new Date().toISOString(),
          },
        };

        let callback: (() => void) | void;
        await db.transaction(async (tx) => {
          callback = await consumer.handlePaymentSucceeded(tx, event);
          expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
        });

        expect(typeof callback).toBe('function');
        callback!();

        expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
      });

      it('socket ném lỗi không làm hỏng transaction hay ảnh hưởng bản ghi DB', async () => {
        const eventId = randomUUID();
        createdEventIds.push(eventId);

        mockRealtime.publishNotification.mockImplementationOnce(() => {
          throw new Error('REDIS_SOCKET_OFFLINE');
        });

        const event: PaymentSucceededEvent = {
          eventId,
          eventName: 'payment.succeeded',
          schemaVersion: 1,
          occurredAt: new Date().toISOString(),
          producer: 'payment',
          aggregateId: randomUUID(),
          aggregateVersion: 1,
          correlationId: randomUUID(),
          payload: {
            paymentId: randomUUID(),
            orderId: randomUUID(),
            userId: randomUUID(),
            amount: '1200000',
            currency: 'VND',
            paymentMethod: 'COD',
            transactionId: 'COD_RECEIPT_555',
            paidAt: new Date().toISOString(),
          },
        };

        let callback: (() => void) | void;
        await db.transaction(async (tx) => {
          callback = await consumer.handlePaymentSucceeded(tx, event);
        });

        expect(typeof callback).toBe('function');
        expect(() => callback!()).not.toThrow();

        const { rows } = await pool.query(
          'SELECT * FROM "Notification" WHERE "sourceEventId" = $1',
          [eventId],
        );
        expect(rows).toHaveLength(1);
        expect(rows[0].userId).toBe(event.payload.userId);
        expect(rows[0].type).toBe('PAYMENT_SUCCESS');
      });
    });

    describe('fraud.flagged integration [P07]', () => {
      it('tạo FRAUD_ALERT cho nhiều ADMIN, replay không trùng, rollback và socket sau commit', async () => {
        const eventId = randomUUID();
        createdEventIds.push(eventId);
        mockRealtime.publishNotification.mockClear();

        const admin1 = randomUUID();
        const admin2 = randomUUID();
        const caseId = randomUUID();

        const event: FraudFlaggedEvent = {
          eventId,
          eventName: 'fraud.flagged',
          schemaVersion: 1,
          occurredAt: new Date().toISOString(),
          producer: 'ai',
          aggregateId: caseId,
          aggregateVersion: 1,
          correlationId: randomUUID(),
          payload: {
            caseId,
            auctionId: randomUUID(),
            bidderId: randomUUID(),
            score: 0.92,
            reasons: ['bid_interval'],
            modelVersion: 'rules-v1',
            flaggedAt: new Date().toISOString(),
          },
        };

        mockInternalHttp.adminNotificationRecipients.mockResolvedValueOnce({
          userIds: [admin1, admin2],
        });
        const preloaded = await consumer.prepareFraudFlagged(event);

        let effect1: (() => void) | void;
        await db.transaction(async (tx) => {
          effect1 = await consumer.handleFraudFlagged(tx, event, preloaded);
          expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
        });
        expect(typeof effect1).toBe('function');
        effect1!();

        expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
        expect(mockRealtime.publishNotification).toHaveBeenCalledWith(
          admin1,
          expect.objectContaining({
            type: 'FRAUD_ALERT',
            metadata: { caseId },
          }),
        );

        // Replay cùng eventId -> 0 dòng insert -> effect2 undefined
        let effect2: (() => void) | void;
        await db.transaction(async (tx) => {
          effect2 = await consumer.handleFraudFlagged(tx, event, [admin1, admin2]);
        });
        expect(effect2).toBeUndefined();

        const { rows } = await pool.query(
          'SELECT "userId", type, metadata FROM "Notification" WHERE "sourceEventId" = $1 ORDER BY "userId"',
          [eventId],
        );
        expect(rows).toHaveLength(2);
        for (const row of rows) {
          expect(row.type).toBe('FRAUD_ALERT');
          expect(row.metadata).toEqual({ caseId });
        }

        // Rollback khi transaction lỗi
        const rollbackEventId = randomUUID();
        createdEventIds.push(rollbackEventId);
        mockRealtime.publishNotification.mockClear();

        await expect(
          db.transaction(async (tx) => {
            await consumer.handleFraudFlagged(
              tx,
              { ...event, eventId: rollbackEventId },
              [admin1],
            );
            throw new Error('SIMULATED_FRAUD_ROLLBACK');
          }),
        ).rejects.toThrow('SIMULATED_FRAUD_ROLLBACK');

        const { rows: rolledBackRows } = await pool.query(
          'SELECT * FROM "Notification" WHERE "sourceEventId" = $1',
          [rollbackEventId],
        );
        expect(rolledBackRows).toHaveLength(0);
        expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
      });
    });
  },
);

