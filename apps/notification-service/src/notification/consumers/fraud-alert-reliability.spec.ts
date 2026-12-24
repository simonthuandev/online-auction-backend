import { beforeEach, describe, expect, it, vi } from 'vitest';
import { randomUUID } from 'node:crypto';
import {
  EventHandlers,
  InternalHttp,
  Messaging,
  PermanentMessageError,
  Realtime,
  RmqService,
  validateEvent,
  type Database,
  type IntegrationEvent,
  type Transaction,
} from '../../../../../libs/common/src/index.js';
import { NotificationConsumer } from './notification.consumer.js';
import type { NotificationRecord } from '../notification.repository.js';
import type { EmailService } from '../../email/email.service.js';

type FraudFlaggedEvent = Extract<IntegrationEvent, { eventName: 'fraud.flagged' }>;

interface InMemoryState {
  processedEvents: Set<string>;
  notifications: NotificationRecord[];
}

function createInMemoryDatabase(state: InMemoryState): Database {
  const executeOn = async <T>(
    target: InMemoryState,
    sql: string,
    values: unknown[],
  ): Promise<T[]> => {
    if (sql.includes('SELECT 1 FROM "ProcessedEvent"')) {
      const key = `${String(values[0])}::${String(values[1])}`;
      return (target.processedEvents.has(key) ? [{ '?column?': 1 }] : []) as T[];
    }
    if (sql.includes('INSERT INTO "ProcessedEvent"')) {
      const key = `${String(values[0])}::${String(values[1])}`;
      if (target.processedEvents.has(key)) {
        return [] as T[];
      }
      target.processedEvents.add(key);
      return [{ eventId: String(values[1]) }] as T[];
    }
    if (sql.includes('INSERT INTO "Notification"')) {
      const [id, userId, sourceEventId, title, message, type, metadataJson] =
        values;
      const duplicate = target.notifications.some(
        (row) =>
          row.sourceEventId === String(sourceEventId) &&
          row.userId === String(userId) &&
          row.type === String(type),
      );
      if (duplicate) {
        return [] as T[];
      }
      const record: NotificationRecord = {
        id: String(id),
        userId: String(userId),
        sourceEventId: String(sourceEventId),
        title: String(title),
        message: String(message),
        type: String(type) as NotificationRecord['type'],
        isRead: false,
        metadata: JSON.parse(String(metadataJson)) as Record<string, unknown>,
        createdAt: new Date('2026-12-24T10:00:00.000Z'),
      };
      target.notifications.push(record);
      return [record] as T[];
    }
    throw new Error(`Unexpected SQL in fake database: ${sql}`);
  };

  return {
    query: <T>(sql: string, ...values: unknown[]) =>
      executeOn<T>(state, sql, values),
    execute: async (sql: string, ...values: unknown[]) => {
      const rows = await executeOn(state, sql, values);
      return rows.length;
    },
    transaction: async <T>(fn: (tx: Transaction) => Promise<T>) => {
      const staged: InMemoryState = {
        processedEvents: new Set(state.processedEvents),
        notifications: state.notifications.map((n) => ({ ...n })),
      };
      const tx: Transaction = {
        query: <R>(sql: string, ...values: unknown[]) =>
          executeOn<R>(staged, sql, values),
        execute: async (sql: string, ...values: unknown[]) => {
          const rows = await executeOn(staged, sql, values);
          return rows.length;
        },
      };
      const result = await fn(tx);
      state.processedEvents = staged.processedEvents;
      state.notifications = staged.notifications;
      return result;
    },
  };
}

describe('T-P01 Notification FRAUD_ALERT reliability (Unit)', () => {
  let state: InMemoryState;
  let db: Database;
  let handlers: EventHandlers;
  let messaging: Messaging;
  let consumer: NotificationConsumer;
  let mockRealtime: { publishNotification: ReturnType<typeof vi.fn> };
  let mockInternalHttp: {
    adminNotificationRecipients: ReturnType<typeof vi.fn>;
    userContact: ReturnType<typeof vi.fn>;
  };
  let mockEmailService: {
    isEnabled: ReturnType<typeof vi.fn>;
    shouldSendForType: ReturnType<typeof vi.fn>;
    sendNotificationEmail: ReturnType<typeof vi.fn>;
  };

  const admin1 = '10000000-0000-4000-8000-000000000001';
  const admin2 = '10000000-0000-4000-8000-000000000008';

  const makeFraudEvent = (eventId = randomUUID()): FraudFlaggedEvent => ({
    eventId,
    eventName: 'fraud.flagged',
    schemaVersion: 1,
    occurredAt: '2026-12-24T10:00:00.000Z',
    producer: 'ai',
    aggregateId: randomUUID(),
    aggregateVersion: 1,
    correlationId: randomUUID(),
    payload: {
      caseId: randomUUID(),
      auctionId: randomUUID(),
      bidderId: '10000000-0000-4000-8000-000000000003',
      score: 0.91,
      reasons: ['bidder_tendency', 'bidding_ratio'],
      modelVersion: 'rules-v1',
      flaggedAt: '2026-12-24T10:00:00Z',
    },
  });

  beforeEach(() => {
    state = { processedEvents: new Set(), notifications: [] };
    db = createInMemoryDatabase(state);
    handlers = new EventHandlers();
    mockRealtime = { publishNotification: vi.fn() };
    mockInternalHttp = {
      adminNotificationRecipients: vi.fn(),
      userContact: vi.fn(),
    };
    mockEmailService = {
      isEnabled: vi.fn().mockReturnValue(false),
      shouldSendForType: vi.fn().mockReturnValue(true),
      sendNotificationEmail: vi.fn().mockResolvedValue({ sent: true }),
    };

    consumer = new NotificationConsumer(
      mockRealtime as unknown as Realtime,
      mockInternalHttp as unknown as InternalHttp,
      mockEmailService as unknown as EmailService,
    );
    messaging = new Messaging(
      db,
      {} as RmqService,
      handlers,
      mockRealtime as unknown as Realtime,
    );

    handlers.register(
      'fraud.flagged',
      async (tx, event, prepared) =>
        consumer.handleFraudFlagged(tx, event, prepared as string[] | undefined),
      {
        prepare: async (event) => consumer.prepareFraudFlagged(event),
      },
    );
  });

  it('duplicate fraud.flagged skips repeat Auth lookup and emits each admin alert once', async () => {
    const event = makeFraudEvent();
    mockInternalHttp.adminNotificationRecipients.mockResolvedValue({
      userIds: [admin1, admin2],
    });

    await messaging.handle('queue.notification.events', event);
    await messaging.handle('queue.notification.events', event);

    expect(state.processedEvents.size).toBe(1);
    expect(state.notifications).toHaveLength(2);
    expect(state.notifications.map((n) => n.userId).sort()).toEqual(
      [admin1, admin2].sort(),
    );
    for (const row of state.notifications) {
      expect(row.type).toBe('FRAUD_ALERT');
      expect(row.metadata).toEqual({ caseId: event.payload.caseId });
    }
    expect(mockInternalHttp.adminNotificationRecipients).toHaveBeenCalledTimes(1);
    expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
  });

  it('transient Auth error in prepare leaves no ProcessedEvent and succeeds on retry', async () => {
    const event = makeFraudEvent();
    mockInternalHttp.adminNotificationRecipients
      .mockRejectedValueOnce(new Error('AUTH_UNAVAILABLE'))
      .mockResolvedValueOnce({ userIds: [admin1, admin2] });

    await expect(
      messaging.handle('queue.notification.events', event),
    ).rejects.toThrow('AUTH_UNAVAILABLE');

    expect(state.processedEvents.size).toBe(0);
    expect(state.notifications).toHaveLength(0);
    expect(mockRealtime.publishNotification).not.toHaveBeenCalled();

    await messaging.handle('queue.notification.events', event);

    expect(state.processedEvents.size).toBe(1);
    expect(state.notifications).toHaveLength(2);
    expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
  });

  it('fault after ProcessedEvent and Notification inserts rolls back cleanly and retries without duplicates', async () => {
    const event = makeFraudEvent();
    let shouldFail = true;

    handlers.register(
      'fraud.flagged',
      async (tx, incoming, prepared) => {
        const callback = await consumer.handleFraudFlagged(
          tx,
          incoming,
          prepared as string[] | undefined,
        );
        if (shouldFail) {
          throw new Error('INJECTED_DB_FAILURE_AFTER_PROCESSED_EVENT');
        }
        return callback;
      },
      {
        prepare: async (incoming) => consumer.prepareFraudFlagged(incoming),
      },
    );

    mockInternalHttp.adminNotificationRecipients.mockResolvedValue({
      userIds: [admin1, admin2],
    });

    await expect(
      messaging.handle('queue.notification.events', event),
    ).rejects.toThrow('INJECTED_DB_FAILURE_AFTER_PROCESSED_EVENT');

    expect(state.processedEvents.size).toBe(0);
    expect(state.notifications).toHaveLength(0);
    expect(mockRealtime.publishNotification).not.toHaveBeenCalled();

    shouldFail = false;
    await messaging.handle('queue.notification.events', event);
    await messaging.handle('queue.notification.events', event);

    expect(state.processedEvents.size).toBe(1);
    expect(state.notifications).toHaveLength(2);
    expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
  });

  it('rejects schema-invalid fraud.flagged payloads with PermanentMessageError for DLQ routing', () => {
    const base = makeFraudEvent();
    const invalidCases = [
      { ...base, producer: 'auction' },
      { ...base, payload: { ...base.payload, score: 1.5 } },
      { ...base, payload: { ...base.payload, reasons: [] } },
      { ...base, payload: { ...base.payload, caseId: 'not-a-uuid' } },
    ];

    for (const invalid of invalidCases) {
      expect(() => validateEvent(invalid)).toThrow(PermanentMessageError);
    }
  });
});
