import { Injectable, OnModuleInit } from '@nestjs/common';
import { HttpHandlers, EventHandlers } from '@app/common';
import { NotificationService } from './notification/notification.service.js';
import { NotificationConsumer } from './notification/consumers/notification.consumer.js';

/** Register service-owned business handlers here; infrastructure is already wired. */
@Injectable()
export class ServiceHandlers implements OnModuleInit {
  constructor(
    private readonly http: HttpHandlers,
    private readonly events: EventHandlers,
    private readonly notifications: NotificationService,
    private readonly consumer: NotificationConsumer,
  ) { }
  onModuleInit() {
    this.http.register('notification_get__api_notifications', async (request) =>
      this.notifications.list(
        request.principal?.sub,
        request.query as Record<string, string>,
      ),
    );
    this.http.register(
      'notification_patch__api_notifications_id_read',
      async (request) =>
        this.notifications.markAsRead(
          String(request.params.id),
          request.principal?.sub,
        ),
    );
    this.http.register(
      'notification_patch__api_notifications_read_all',
      async (request) =>
        this.notifications.markAllAsRead(request.principal?.sub),
    );
    this.http.register(
      'notification_delete__api_notifications_id',
      async (request) =>
        this.notifications.delete(
          String(request.params.id),
          request.principal?.sub,
        ),
    );
    this.http.register(
      'notification_delete__api_notifications',
      async (request) =>
        this.notifications.deleteAll(request.principal?.sub),
    );

    // Event consumers
    this.events.register('bid.placed', async (tx, event) =>
      this.consumer.handleBidPlaced(tx, event),
    );
    this.events.register('auction.ended', async (tx, event) =>
      this.consumer.handleAuctionEnded(tx, event),
    );
    this.events.register('payment.succeeded', async (tx, event) =>
      this.consumer.handlePaymentSucceeded(tx, event),
    );
    this.events.register('deposit.held', async (tx, event) =>
      this.consumer.handleDepositHeld(tx, event),
    );
    this.events.register('deposit.refunded', async (tx, event) =>
      this.consumer.handleDepositRefunded(tx, event),
    );
    this.events.register('deposit.forfeited', async (tx, event) =>
      this.consumer.handleDepositForfeited(tx, event),
    );
    this.events.register('order.completed', async (tx, event) =>
      this.consumer.handleOrderCompleted(tx, event),
    );
    this.events.register(
      'seller.application.updated',
      async (tx, event, prepared) =>
        this.consumer.handleSellerApplicationUpdated(
          tx,
          event,
          prepared as string[] | undefined,
        ),
      {
        prepare: async (event) =>
          this.consumer.prepareSellerApplicationUpdated(event),
      },
    );
    this.events.register(
      'fraud.flagged',
      async (tx, event, prepared) =>
        this.consumer.handleFraudFlagged(
          tx,
          event,
          prepared as string[] | undefined,
        ),
      {
        prepare: async (event) => this.consumer.prepareFraudFlagged(event),
      },
    );
  }
}
