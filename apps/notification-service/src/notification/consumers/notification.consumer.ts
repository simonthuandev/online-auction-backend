import { Injectable, Logger } from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import {
  InternalHttp,
  Realtime,
  type Transaction,
  type IntegrationEvent,
} from '@app/common';
import {
  buildNotificationsFromBidPlaced,
  buildNotificationsFromAuctionEnded,
  buildNotificationsFromPaymentSucceeded,
  buildNotificationsFromOrderCompleted,
  buildNotificationsFromSellerApplicationUpdated,
  buildNotificationsFromDepositHeld,
  buildNotificationsFromDepositRefunded,
  buildNotificationsFromDepositForfeited,
  buildNotificationsFromFraudFlagged,
  validateSellerApplicationUpdatedEvent,
  validateFraudFlaggedEvent,
  type NotificationDraft,
} from './notification-event.builder.js';
import { toNotificationResponse } from '../notification.mapper.js';
import type { NotificationRecord } from '../notification.repository.js';
import { EmailService } from '../../email/email.service.js';

@Injectable()
export class NotificationConsumer {
  private readonly logger = new Logger(NotificationConsumer.name);

  constructor(
    private readonly realtime: Realtime,
    private readonly internalHttp: InternalHttp,
    private readonly emailService: EmailService,
  ) {}

  /**
   * Xử lý sự kiện bid.placed:
   * Tạo thông báo OUTBID nếu có previousBidderId khác newBidderId.
   */
  async handleBidPlaced(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<(() => void) | void> {
    const drafts = buildNotificationsFromBidPlaced(event);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  /**
   * Xử lý sự kiện auction.ended:
   * Tạo thông báo AUCTION_WON cho winner và AUCTION_ENDED cho seller.
   */
  async handleAuctionEnded(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<(() => void) | void> {
    const drafts = buildNotificationsFromAuctionEnded(event);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  /**
   * Xử lý sự kiện payment.succeeded:
   * Tạo thông báo PAYMENT_SUCCESS cho người mua (userId).
   */
  async handlePaymentSucceeded(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<(() => void) | void> {
    const drafts = buildNotificationsFromPaymentSucceeded(event);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  /**
   * Xử lý sự kiện order.completed:
   * Tạo thông báo ORDER_COMPLETED cho cả người mua và người bán.
   */
  async handleOrderCompleted(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<(() => void) | void> {
    const drafts = buildNotificationsFromOrderCompleted(event);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  /**
   * Chuẩn bị danh sách admin nếu đơn đăng ký Seller ở trạng thái PENDING.
   */
  async prepareSellerApplicationUpdated(
    event: IntegrationEvent,
  ): Promise<string[]> {
    const valid = validateSellerApplicationUpdatedEvent(event);
    if (valid.payload.status !== 'PENDING') {
      return [];
    }
    return this.fetchAdminRecipientIds(event.correlationId);
  }

  /**
   * Xử lý sự kiện seller.application.updated.
   */
  async handleSellerApplicationUpdated(
    tx: Transaction,
    event: IntegrationEvent,
    preloadedAdminIds?: string[],
  ): Promise<(() => void) | void> {
    const valid = validateSellerApplicationUpdatedEvent(event);
    const adminIds =
      valid.payload.status === 'PENDING'
        ? (preloadedAdminIds ??
          (await this.fetchAdminRecipientIds(event.correlationId)))
        : [];
    const drafts = buildNotificationsFromSellerApplicationUpdated(
      valid,
      adminIds,
    );
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  async handleDepositHeld(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<(() => void) | void> {
    const drafts = buildNotificationsFromDepositHeld(event);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  async handleDepositRefunded(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<(() => void) | void> {
    const drafts = buildNotificationsFromDepositRefunded(event);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  async handleDepositForfeited(
    tx: Transaction,
    event: IntegrationEvent,
  ): Promise<(() => void) | void> {
    const drafts = buildNotificationsFromDepositForfeited(event);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  /**
   * Bước chuẩn bị trước transaction cho fraud.flagged:
   * - Validate schema/payload trước để lỗi vĩnh viễn không gọi thừa sang Auth.
   * - Gọi Auth nội bộ NGOÀI DB transaction (tránh vượt quá 5s Prisma transaction timeout).
   */
  async prepareFraudFlagged(event: IntegrationEvent): Promise<string[]> {
    validateFraudFlaggedEvent(event);
    return this.fetchAdminRecipientIds(event.correlationId);
  }

  /**
   * Xử lý sự kiện fraud.flagged:
   * - Tạo thông báo FRAUD_ALERT cho từng ADMIN đang hoạt động với metadata { caseId }.
   * - Ghi DB trong transaction tx, phát socket & email best-effort sau commit.
   */
  async handleFraudFlagged(
    tx: Transaction,
    event: IntegrationEvent,
    preloadedAdminIds?: string[],
  ): Promise<(() => void) | void> {
    validateFraudFlaggedEvent(event);
    const adminIds =
      preloadedAdminIds ??
      (await this.fetchAdminRecipientIds(event.correlationId));
    const drafts = buildNotificationsFromFraudFlagged(event, adminIds);
    return this.persistAndDispatch(
      tx,
      event.eventId,
      event.correlationId,
      drafts,
    );
  }

  private async fetchAdminRecipientIds(
    correlationId: string,
  ): Promise<string[]> {
    const res =
      await this.internalHttp.adminNotificationRecipients(correlationId);
    if (!res || !Array.isArray(res.userIds)) {
      throw new Error('Invalid admin recipients response from auth-service');
    }
    return res.userIds;
  }

  /**
   * Ghi các thông báo vào DB trong transaction tx:
   * - INSERT ... ON CONFLICT ("sourceEventId","userId","type") DO NOTHING RETURNING ...
   * - Chỉ những bản ghi thực sự được insert mới được phát socket và gửi email hậu commit.
   * - Trả về callback thực thi sau khi transaction commit thành công.
   */
  private async persistAndDispatch(
    tx: Transaction,
    sourceEventId: string,
    correlationId: string,
    drafts: NotificationDraft[],
  ): Promise<(() => void) | void> {
    if (!drafts.length) {
      return;
    }

    const inserted: NotificationRecord[] = [];

    for (const draft of drafts) {
      const rows = await tx.query<NotificationRecord>(
        `INSERT INTO "Notification" ("id", "userId", "sourceEventId", "title", "message", "type", "isRead", "metadata", "createdAt")
         VALUES ($1, $2, $3, $4, $5, $6::"NotificationType", false, $7::jsonb, timezone('UTC', now()))
         ON CONFLICT ("sourceEventId", "userId", "type") DO NOTHING
         RETURNING "id", "userId", "sourceEventId", "title", "message", "type", "isRead", "metadata", "createdAt"`,
        randomUUID(),
        draft.userId,
        sourceEventId,
        draft.title,
        draft.message,
        draft.type,
        JSON.stringify(draft.metadata),
      );

      if (rows && rows.length > 0) {
        inserted.push(rows[0]);
      }
    }

    if (!inserted.length) {
      return;
    }

    // Callback thực thi sau khi platform commit transaction thành công
    return () => {
      for (const record of inserted) {
        try {
          const payload = toNotificationResponse(record);
          this.realtime.publishNotification(record.userId, payload);
        } catch (error) {
          this.logger.warn(
            `Failed to publish realtime notification to user ${record.userId}: ${error instanceof Error ? error.message : String(error)}`,
          );
        }
      }

      void this.dispatchEmails(inserted, correlationId);
    };
  }

  private async dispatchEmails(
    records: NotificationRecord[],
    correlationId: string,
  ): Promise<void> {
    try {
      if (!this.emailService.isEnabled()) {
        return;
      }

      const eligible = records.filter((record) =>
        this.emailService.shouldSendForType(record.type),
      );
      if (!eligible.length) {
        return;
      }

      const uniqueUserIds = [...new Set(eligible.map((record) => record.userId))];
      const contacts = new Map<
        string,
        { email: string; name: string; isActive: boolean }
      >();

      for (const userId of uniqueUserIds) {
        try {
          const contact = await this.internalHttp.userContact(
            userId,
            correlationId,
          );
          contacts.set(userId, contact);
        } catch (error) {
          this.logger.warn(
            `Failed to load user contact ${userId} for email notification: ${error instanceof Error ? error.message : String(error)}`,
          );
        }
      }

      for (const record of eligible) {
        const contact = contacts.get(record.userId);
        if (!contact || !contact.isActive) {
          continue;
        }
        try {
          await this.emailService.sendNotificationEmail(
            { email: contact.email, name: contact.name },
            toNotificationResponse(record),
          );
        } catch (error) {
          this.logger.warn(
            `Failed to send email notification (${record.type}) to user ${record.userId}: ${error instanceof Error ? error.message : String(error)}`,
          );
        }
      }
    } catch (error) {
      this.logger.warn(
        `Unexpected error in post-commit email dispatch: ${error instanceof Error ? error.message : String(error)}`,
      );
    }
  }
}

