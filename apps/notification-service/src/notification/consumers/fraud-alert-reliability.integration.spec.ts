import { afterAll, describe, expect, it, vi } from 'vitest';
import { randomUUID } from 'node:crypto';
import pg from 'pg';
import amqp from 'amqplib';
import {
  EventHandlers,
  InternalHttp,
  Messaging,
  Realtime,
  RmqService,
  type IntegrationEvent,
} from '../../../../../libs/common/src/index.js';
import { NotificationConsumer } from './notification.consumer.js';
import type { EmailService } from '../../email/email.service.js';
import { loadEnv } from '../../../../../scripts/platform/env.mjs';
import {
  cleanupRunData,
  createPgDatabase,
  integrationEnabled,
} from '../../../../../tests/support/pg-database.js';

type FraudFlaggedEvent = Extract<IntegrationEvent, { eventName: 'fraud.flagged' }>;

if (integrationEnabled) loadEnv();

async function until(
  predicate: () => Promise<boolean> | boolean,
  label: string,
  timeoutMs = 20000,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

describe.skipIf(!integrationEnabled)(
  'T-P01 Notification FRAUD_ALERT Duplicate, Rollback & DLQ (Integration)',
  () => {
    const runId = randomUUID();
    const pool = new pg.Pool({
      connectionString: process.env.NOTIFICATION_DATABASE_URL,
      max: 5,
    });
    const db = createPgDatabase(pool);
    const createdEventIds: string[] = [];
    const createdConsumerNames: string[] = [];
    const isolatedQueues: string[] = [];

    const mockRealtime = { publishNotification: vi.fn() };
    const mockInternalHttp = {
      adminNotificationRecipients: vi.fn(),
      userContact: vi.fn(),
    };
    const mockEmailService = {
      isEnabled: vi.fn().mockReturnValue(false),
      shouldSendForType: vi.fn().mockReturnValue(true),
      sendNotificationEmail: vi.fn(),
    };

    const makeConsumer = () =>
      new NotificationConsumer(
        mockRealtime as unknown as Realtime,
        mockInternalHttp as unknown as InternalHttp,
        mockEmailService as unknown as EmailService,
      );

    const makeFraudEvent = (
      eventId = randomUUID(),
      caseId = randomUUID(),
    ): FraudFlaggedEvent => ({
      eventId,
      eventName: 'fraud.flagged',
      schemaVersion: 1,
      occurredAt: new Date().toISOString(),
      producer: 'ai',
      aggregateId: caseId,
      aggregateVersion: 1,
      correlationId: runId,
      payload: {
        caseId,
        auctionId: randomUUID(),
        bidderId: randomUUID(),
        score: 0.9,
        reasons: ['bidder_tendency', 'bidding_ratio'],
        modelVersion: 'rules-v1',
        flaggedAt: new Date().toISOString(),
      },
    });

    afterAll(async () => {
      try {
        if (process.env.RABBITMQ_URL && isolatedQueues.length > 0) {
          const conn = await amqp.connect(process.env.RABBITMQ_URL);
          try {
            const ch = await conn.createChannel();
            for (const q of isolatedQueues) {
              for (const suffix of ['', '.retry', '.dlq']) {
                await ch.deleteQueue(q + suffix).catch(() => {});
              }
            }
            await ch.close();
          } finally {
            await conn.close();
          }
        }
        for (const eventId of createdEventIds) {
          await pool.query(
            'DELETE FROM "Notification" WHERE "sourceEventId" = $1',
            [eventId],
          );
          await pool.query(
            'DELETE FROM "ProcessedEvent" WHERE "eventId" = $1',
            [eventId],
          );
        }
        for (const consumerName of createdConsumerNames) {
          await pool.query(
            'DELETE FROM "ProcessedEvent" WHERE "consumerName" = $1',
            [consumerName],
          );
        }
        await cleanupRunData(pool, runId);
      } finally {
        await pool.end();
      }
    });

    it('duplicate fraud.flagged via Messaging.handle() persists once per admin and dedupes across consumers', async () => {
      const consumerName = `queue.notification.events.tp01.${runId}.dup`;
      const altConsumerName = `${consumerName}.alt`;
      createdConsumerNames.push(consumerName, altConsumerName);

      const event = makeFraudEvent();
      createdEventIds.push(event.eventId);
      const admin1 = randomUUID();
      const admin2 = randomUUID();

      mockRealtime.publishNotification.mockClear();
      mockInternalHttp.adminNotificationRecipients.mockReset().mockResolvedValue({
        userIds: [admin1, admin2],
      });

      const handlers = new EventHandlers();
      const consumer = makeConsumer();
      const messaging = new Messaging(
        db,
        {} as RmqService,
        handlers,
        mockRealtime as unknown as Realtime,
      );
      handlers.register(
        'fraud.flagged',
        async (tx, incoming, prepared) =>
          consumer.handleFraudFlagged(tx, incoming, prepared as string[] | undefined),
        {
          prepare: async (incoming) => consumer.prepareFraudFlagged(incoming),
        },
      );

      await messaging.handle(consumerName, event);
      await messaging.handle(consumerName, event);

      expect(mockInternalHttp.adminNotificationRecipients).toHaveBeenCalledTimes(1);
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);

      const processed = await pool.query(
        'SELECT * FROM "ProcessedEvent" WHERE "consumerName" = $1 AND "eventId" = $2',
        [consumerName, event.eventId],
      );
      expect(processed.rows).toHaveLength(1);

      const alerts = await pool.query(
        'SELECT "userId", type, metadata FROM "Notification" WHERE "sourceEventId" = $1 ORDER BY "userId"',
        [event.eventId],
      );
      expect(alerts.rows).toHaveLength(2);
      for (const row of alerts.rows) {
        expect(row.type).toBe('FRAUD_ALERT');
        expect(row.metadata).toEqual({ caseId: event.payload.caseId });
      }

      // Even under a second consumerName, UNIQUE(sourceEventId, userId, type) prevents duplicates
      await messaging.handle(altConsumerName, event);
      const alertsAfterAlt = await pool.query(
        'SELECT COUNT(*)::int AS count FROM "Notification" WHERE "sourceEventId" = $1',
        [event.eventId],
      );
      expect(alertsAfterAlt.rows[0].count).toBe(2);
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
    });

    it('fault after ProcessedEvent and Notification inserts rolls back PostgreSQL completely then retry succeeds', async () => {
      const consumerName = `queue.notification.events.tp01.${runId}.rb`;
      createdConsumerNames.push(consumerName);

      const event = makeFraudEvent();
      createdEventIds.push(event.eventId);
      const admin1 = randomUUID();
      const admin2 = randomUUID();

      mockRealtime.publishNotification.mockClear();
      mockInternalHttp.adminNotificationRecipients.mockReset().mockResolvedValue({
        userIds: [admin1, admin2],
      });

      const handlers = new EventHandlers();
      const consumer = makeConsumer();
      const messaging = new Messaging(
        db,
        {} as RmqService,
        handlers,
        mockRealtime as unknown as Realtime,
      );

      let injectFault = true;
      handlers.register(
        'fraud.flagged',
        async (tx, incoming, prepared) => {
          const cb = await consumer.handleFraudFlagged(
            tx,
            incoming,
            prepared as string[] | undefined,
          );
          if (injectFault) {
            throw new Error('INJECTED_PG_ROLLBACK_FAULT');
          }
          return cb;
        },
        {
          prepare: async (incoming) => consumer.prepareFraudFlagged(incoming),
        },
      );

      await expect(messaging.handle(consumerName, event)).rejects.toThrow(
        'INJECTED_PG_ROLLBACK_FAULT',
      );

      const procBefore = await pool.query(
        'SELECT COUNT(*)::int AS count FROM "ProcessedEvent" WHERE "consumerName" = $1 AND "eventId" = $2',
        [consumerName, event.eventId],
      );
      const notifBefore = await pool.query(
        'SELECT COUNT(*)::int AS count FROM "Notification" WHERE "sourceEventId" = $1',
        [event.eventId],
      );
      expect(procBefore.rows[0].count).toBe(0);
      expect(notifBefore.rows[0].count).toBe(0);
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();

      // Clear fault and retry -> commits cleanly once
      injectFault = false;
      await messaging.handle(consumerName, event);

      const procAfter = await pool.query(
        'SELECT COUNT(*)::int AS count FROM "ProcessedEvent" WHERE "consumerName" = $1 AND "eventId" = $2',
        [consumerName, event.eventId],
      );
      const notifAfter = await pool.query(
        'SELECT COUNT(*)::int AS count FROM "Notification" WHERE "sourceEventId" = $1',
        [event.eventId],
      );
      expect(procAfter.rows[0].count).toBe(1);
      expect(notifAfter.rows[0].count).toBe(2);
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
    });

    it('real RabbitMQ broker retries transient error and routes invalid schema / malformed JSON to DLQ', async () => {
      if (!process.env.RABBITMQ_URL) {
        return;
      }
      const isolatedQueue = `queue.notification.events.tp01.${runId}.rmq`;
      isolatedQueues.push(isolatedQueue);
      createdConsumerNames.push(isolatedQueue);

      const admin1 = randomUUID();
      const admin2 = randomUUID();
      const transientEvent = makeFraudEvent();
      const badSchemaEventId = randomUUID();
      createdEventIds.push(transientEvent.eventId, badSchemaEventId);

      mockRealtime.publishNotification.mockClear();
      mockInternalHttp.adminNotificationRecipients
        .mockReset()
        .mockRejectedValueOnce(new Error('TRANSIENT_AUTH_503'))
        .mockResolvedValue({ userIds: [admin1, admin2] });

      const handlers = new EventHandlers();
      const consumer = makeConsumer();
      const rmq = new RmqService();
      const messaging = new Messaging(
        db,
        rmq,
        handlers,
        mockRealtime as unknown as Realtime,
      );
      handlers.register(
        'fraud.flagged',
        async (tx, incoming, prepared) =>
          consumer.handleFraudFlagged(tx, incoming, prepared as string[] | undefined),
        {
          prepare: async (incoming) => consumer.prepareFraudFlagged(incoming),
        },
      );

      const amqpConn = await amqp.connect(process.env.RABBITMQ_URL);
      const ch = await amqpConn.createConfirmChannel();
      try {
        await ch.assertQueue(isolatedQueue, { durable: true });
        await ch.assertQueue(`${isolatedQueue}.dlq`, { durable: true });
        await ch.assertQueue(`${isolatedQueue}.retry`, {
          durable: true,
          arguments: {
            'x-message-ttl': 150,
            'x-dead-letter-exchange': '',
            'x-dead-letter-routing-key': isolatedQueue,
          },
        });

        rmq.onModuleInit();
        await until(() => rmq.connected, 'RmqService connected');
        await rmq.consume(isolatedQueue, (incoming) =>
          messaging.handle(isolatedQueue, incoming),
        );
        await until(async () => {
          const info = await ch.checkQueue(isolatedQueue);
          return info.consumerCount >= 1;
        }, 'isolated Notification consumer attached');

        // 3a. Transient Auth failure -> .retry -> automatic redelivery succeeds once
        ch.sendToQueue(
          isolatedQueue,
          Buffer.from(JSON.stringify(transientEvent)),
          { persistent: true, contentType: 'application/json' },
        );
        await ch.waitForConfirms();

        await until(async () => {
          const res = await pool.query(
            'SELECT COUNT(*)::int AS count FROM "Notification" WHERE "sourceEventId" = $1',
            [transientEvent.eventId],
          );
          return res.rows[0].count === 2;
        }, 'transient retry committed FRAUD_ALERT rows');
        expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);

        // 3b. Schema-invalid fraud.flagged goes straight to .dlq
        const badSchemaEvent = {
          ...makeFraudEvent(badSchemaEventId),
          payload: {
            caseId: randomUUID(),
            auctionId: randomUUID(),
            bidderId: randomUUID(),
            score: 1.5,
            reasons: [],
            modelVersion: 'rules-v1',
            flaggedAt: new Date().toISOString(),
          },
        };
        ch.sendToQueue(
          isolatedQueue,
          Buffer.from(JSON.stringify(badSchemaEvent)),
          { persistent: true, contentType: 'application/json' },
        );
        await ch.waitForConfirms();

        // 3c. Malformed JSON goes straight to .dlq wrapped in { malformed }
        const malformedRaw = '{"eventName":"fraud.flagged",';
        ch.sendToQueue(isolatedQueue, Buffer.from(malformedRaw), {
          persistent: true,
          contentType: 'application/json',
        });
        await ch.waitForConfirms();

        const dlqPayloads: unknown[] = [];
        await until(async () => {
          const msg = await ch.get(`${isolatedQueue}.dlq`, { noAck: false });
          if (msg) {
            dlqPayloads.push(JSON.parse(msg.content.toString()));
            ch.ack(msg);
          }
          return dlqPayloads.length === 2;
        }, 'schema-invalid and malformed messages in Notification DLQ');

        expect(dlqPayloads).toEqual(
          expect.arrayContaining([
            expect.objectContaining({ eventId: badSchemaEventId }),
            { malformed: malformedRaw },
          ]),
        );

        const badRows = await pool.query(
          'SELECT COUNT(*)::int AS count FROM "Notification" WHERE "sourceEventId" = $1',
          [badSchemaEventId],
        );
        expect(badRows.rows[0].count).toBe(0);
      } finally {
        await rmq.onModuleDestroy().catch(() => {});
        await ch.close().catch(() => {});
        await amqpConn.close().catch(() => {});
      }
    });
  },
);
