import { beforeEach, describe, expect, it, vi } from 'vitest';
import { randomUUID } from 'node:crypto';
import {
  InternalHttp,
  Realtime,
  type IntegrationEvent,
  type Transaction,
  PermanentMessageError,
} from '../../../../../libs/common/src/index.js';
import { NotificationConsumer } from './notification.consumer.js';
import type { NotificationRecord } from '../notification.repository.js';
import type { EmailService } from '../../email/email.service.js';

type BidPlacedEvent = Extract<IntegrationEvent, { eventName: 'bid.placed' }>;
type AuctionEndedEvent = Extract<IntegrationEvent, { eventName: 'auction.ended' }>;
type PaymentSucceededEvent = Extract<IntegrationEvent, { eventName: 'payment.succeeded' }>;
type FraudFlaggedEvent = Extract<IntegrationEvent, { eventName: 'fraud.flagged' }>;

describe('NotificationConsumer Unit Tests', () => {
  let consumer: NotificationConsumer;
  let mockTx: Transaction;
  let mockRealtime: { publishNotification: ReturnType<typeof vi.fn> };
  let mockInternalHttp: {
    userContact: ReturnType<typeof vi.fn>;
    adminNotificationRecipients: ReturnType<typeof vi.fn>;
  };
  let mockEmailService: {
    isEnabled: ReturnType<typeof vi.fn>;
    shouldSendForType: ReturnType<typeof vi.fn>;
    sendNotificationEmail: ReturnType<typeof vi.fn>;
  };

  const validBidPlacedEvent: BidPlacedEvent = {
    eventId: '30000000-0000-4000-8000-000000000001',
    eventName: 'bid.placed',
    schemaVersion: 1,
    occurredAt: '2026-11-10T10:00:00.000Z',
    producer: 'auction',
    aggregateId: '20000000-0000-4000-8000-000000000001',
    aggregateVersion: 2,
    correlationId: randomUUID(),
    payload: {
      auctionId: '20000000-0000-4000-8000-000000000001',
      productId: '10000000-0000-4000-8000-000000000001',
      productTitle: 'Điện thoại thông minh',
      newBidderId: 'buyer-02',
      previousBidderId: 'buyer-01',
      currentPrice: '5000000',
      currency: 'VND',
      bidTime: '2026-11-10T10:00:00.000Z',
    },
  };

  const validAuctionEndedEvent: AuctionEndedEvent = {
    eventId: '30000000-0000-4000-8000-000000000002',
    eventName: 'auction.ended',
    schemaVersion: 1,
    occurredAt: '2026-11-10T11:00:00.000Z',
    producer: 'auction',
    aggregateId: '20000000-0000-4000-8000-000000000002',
    aggregateVersion: 5,
    correlationId: randomUUID(),
    payload: {
      auctionId: '20000000-0000-4000-8000-000000000002',
      productId: '10000000-0000-4000-8000-000000000002',
      productTitle: 'Laptop cao cấp',
      productThumbnail: null,
      sellerId: 'seller-01',
      winnerId: 'winner-01',
      finalPrice: '20000000',
      currency: 'VND',
      endedAt: '2026-11-10T11:00:00.000Z',
    },
  };

  beforeEach(() => {
    mockRealtime = {
      publishNotification: vi.fn(),
    };
    mockInternalHttp = {
      userContact: vi.fn(),
      adminNotificationRecipients: vi.fn(),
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

    mockTx = {
      query: vi.fn(),
      execute: vi.fn(),
    };
  });

  describe('handleBidPlaced', () => {
    it('thực hiện INSERT vào DB với tham số chuẩn và trả về callback phát socket', async () => {
      const insertedRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'buyer-01',
        sourceEventId: validBidPlacedEvent.eventId,
        title: 'Bạn đã bị vượt giá!',
        message: 'Đã có người đặt giá cao hơn cho sản phẩm "Điện thoại thông minh".',
        type: 'OUTBID',
        isRead: false,
        metadata: {
          auctionId: validBidPlacedEvent.payload.auctionId,
          productId: validBidPlacedEvent.payload.productId,
          currentPrice: '5000000',
          currency: 'VND',
        },
        createdAt: new Date('2026-11-10T10:00:01.000Z'),
      };

      vi.mocked(mockTx.query).mockResolvedValueOnce([insertedRecord]);

      const callback = await consumer.handleBidPlaced(mockTx, validBidPlacedEvent);

      expect(mockTx.query).toHaveBeenCalledTimes(1);
      const [sql, ...params] = vi.mocked(mockTx.query).mock.calls[0];

      expect(sql).toContain('INSERT INTO "Notification"');
      expect(sql).toContain('ON CONFLICT ("sourceEventId", "userId", "type") DO NOTHING');
      expect(sql).toContain('RETURNING');
      expect(params[1]).toBe('buyer-01');
      expect(params[2]).toBe(validBidPlacedEvent.eventId);
      expect(params[5]).toBe('OUTBID');

      // Socket CHƯA ĐƯỢC PHÁT trong transaction
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();

      // Thực thi callback sau commit
      expect(typeof callback).toBe('function');
      callback!();

      // Socket phát thành công
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
      expect(mockRealtime.publishNotification).toHaveBeenCalledWith('buyer-01', {
        id: insertedRecord.id,
        userId: 'buyer-01',
        title: insertedRecord.title,
        message: insertedRecord.message,
        type: 'OUTBID',
        isRead: false,
        metadata: insertedRecord.metadata,
        createdAt: '2026-11-10T10:00:01.000Z',
      });
    });

    it('không ghi DB và trả về undefined khi không có previousBidder hoặc tự nâng giá', async () => {
      const selfBidEvent: BidPlacedEvent = {
        ...validBidPlacedEvent,
        payload: {
          ...validBidPlacedEvent.payload,
          previousBidderId: 'buyer-02',
          newBidderId: 'buyer-02',
        },
      };

      const result = await consumer.handleBidPlaced(mockTx, selfBidEvent);

      expect(result).toBeUndefined();
      expect(mockTx.query).not.toHaveBeenCalled();
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
    });

    it('không phát socket khi bản ghi đã tồn tại (duplicate / conflict -> 0 rows returned)', async () => {
      // ON CONFLICT DO NOTHING -> RETURNING rỗng
      vi.mocked(mockTx.query).mockResolvedValueOnce([]);

      const callback = await consumer.handleBidPlaced(mockTx, validBidPlacedEvent);

      expect(mockTx.query).toHaveBeenCalledTimes(1);
      expect(callback).toBeUndefined();
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
    });

    it('ném lỗi và không swallow khi câu lệnh ghi DB bị lỗi', async () => {
      vi.mocked(mockTx.query).mockRejectedValueOnce(new Error('DATABASE_CONNECTION_LOST'));

      await expect(consumer.handleBidPlaced(mockTx, validBidPlacedEvent)).rejects.toThrow(
        'DATABASE_CONNECTION_LOST',
      );
    });
  });

  describe('handleAuctionEnded', () => {
    it('ghi 2 bản ghi và trả về callback phát socket cho cả winner và seller khi có winner', async () => {
      const winnerRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'winner-01',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'Chúc mừng! Bạn đã thắng phiên đấu giá',
        message: 'Bạn đã thắng phiên đấu giá sản phẩm "Laptop cao cấp" với mức giá 20000000 VND.',
        type: 'AUCTION_WON',
        isRead: false,
        metadata: {
          auctionId: validAuctionEndedEvent.payload.auctionId,
          productId: validAuctionEndedEvent.payload.productId,
          finalPrice: '20000000',
          currency: 'VND',
        },
        createdAt: new Date('2026-11-10T11:00:01.000Z'),
      };

      const sellerRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'seller-01',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'Phiên đấu giá đã kết thúc',
        message: 'Phiên đấu giá sản phẩm "Laptop cao cấp" đã kết thúc thành công với người thắng cuộc.',
        type: 'AUCTION_ENDED',
        isRead: false,
        metadata: {
          auctionId: validAuctionEndedEvent.payload.auctionId,
          productId: validAuctionEndedEvent.payload.productId,
          finalPrice: '20000000',
          currency: 'VND',
        },
        createdAt: new Date('2026-11-10T11:00:01.000Z'),
      };

      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([winnerRecord])
        .mockResolvedValueOnce([sellerRecord]);

      const callback = await consumer.handleAuctionEnded(mockTx, validAuctionEndedEvent);

      expect(mockTx.query).toHaveBeenCalledTimes(2);
      expect(typeof callback).toBe('function');

      // Chạy callback sau commit
      callback!();

      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
      expect(mockRealtime.publishNotification).toHaveBeenCalledWith('winner-01', expect.objectContaining({
        type: 'AUCTION_WON',
        userId: 'winner-01',
      }));
      expect(mockRealtime.publishNotification).toHaveBeenCalledWith('seller-01', expect.objectContaining({
        type: 'AUCTION_ENDED',
        userId: 'seller-01',
      }));
    });

    it('ghi 1 bản ghi cho seller khi không có người thắng (winnerId = null)', async () => {
      const noWinnerEvent: AuctionEndedEvent = {
        ...validAuctionEndedEvent,
        payload: {
          ...validAuctionEndedEvent.payload,
          winnerId: null,
          finalPrice: null,
        },
      };

      const sellerRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'seller-01',
        sourceEventId: noWinnerEvent.eventId,
        title: 'Phiên đấu giá đã kết thúc',
        message: 'Phiên đấu giá sản phẩm "Laptop cao cấp" đã kết thúc mà không có người trả giá thành công.',
        type: 'AUCTION_ENDED',
        isRead: false,
        metadata: {
          auctionId: noWinnerEvent.payload.auctionId,
          productId: noWinnerEvent.payload.productId,
        },
        createdAt: new Date('2026-11-10T11:00:01.000Z'),
      };

      vi.mocked(mockTx.query).mockResolvedValueOnce([sellerRecord]);

      const callback = await consumer.handleAuctionEnded(mockTx, noWinnerEvent);

      expect(mockTx.query).toHaveBeenCalledTimes(1);
      expect(typeof callback).toBe('function');

      callback!();

      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
      expect(mockRealtime.publishNotification).toHaveBeenCalledWith('seller-01', expect.objectContaining({
        type: 'AUCTION_ENDED',
        userId: 'seller-01',
      }));
    });
  });

  describe('Realtime error resilience in callback', () => {
    it('bắt lỗi khi socket emit thất bại, ghi log và tiếp tục phát các thông báo còn lại', async () => {
      const record1: NotificationRecord = {
        id: randomUUID(),
        userId: 'user-01',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'T1',
        message: 'M1',
        type: 'AUCTION_WON',
        isRead: false,
        metadata: {},
        createdAt: new Date(),
      };
      const record2: NotificationRecord = {
        id: randomUUID(),
        userId: 'user-02',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'T2',
        message: 'M2',
        type: 'AUCTION_ENDED',
        isRead: false,
        metadata: {},
        createdAt: new Date(),
      };

      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([record1])
        .mockResolvedValueOnce([record2]);

      // Giả lập user-01 bị lỗi kết nối socket/redis
      mockRealtime.publishNotification.mockImplementationOnce(() => {
        throw new Error('REDIS_SOCKET_BROKEN');
      });

      const callback = await consumer.handleAuctionEnded(mockTx, validAuctionEndedEvent);
      expect(typeof callback).toBe('function');

      // Callback không được throw exception
      expect(() => callback!()).not.toThrow();

      // Vẫn tiếp tục phát cho user-02
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
      expect(mockRealtime.publishNotification).toHaveBeenLastCalledWith('user-02', expect.objectContaining({
        userId: 'user-02',
      }));
    });
  });

  describe('handlePaymentSucceeded', () => {
    const validPaymentEvent: PaymentSucceededEvent = {
      eventId: '40000000-0000-4000-8000-000000000001',
      eventName: 'payment.succeeded',
      schemaVersion: 1,
      occurredAt: '2026-11-12T10:00:00.000Z',
      producer: 'payment',
      aggregateId: '20000000-0000-4000-8000-000000000001',
      aggregateVersion: 1,
      correlationId: randomUUID(),
      payload: {
        paymentId: '20000000-0000-4000-8000-000000000001',
        orderId: '30000000-0000-4000-8000-000000000001',
        userId: 'buyer-01',
        amount: '1000000',
        currency: 'VND',
        paymentMethod: 'VNPAY',
        transactionId: 'TXN123',
        paidAt: '2026-11-12T10:00:00.000Z',
      },
    };

    it('thực hiện INSERT vào DB với type = PAYMENT_SUCCESS và trả về callback phát socket', async () => {
      const insertedRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'buyer-01',
        sourceEventId: validPaymentEvent.eventId,
        title: 'Thanh toán thành công',
        message: 'Đơn hàng của bạn đã được thanh toán thành công qua VNPAY.',
        type: 'PAYMENT_SUCCESS',
        isRead: false,
        metadata: {
          orderId: validPaymentEvent.payload.orderId,
          paymentId: validPaymentEvent.payload.paymentId,
          paymentMethod: 'VNPAY',
        },
        createdAt: new Date('2026-11-12T10:00:01.000Z'),
      };

      vi.mocked(mockTx.query).mockResolvedValueOnce([insertedRecord]);

      const callback = await consumer.handlePaymentSucceeded(mockTx, validPaymentEvent);

      expect(mockTx.query).toHaveBeenCalledTimes(1);
      const [sql, ...params] = vi.mocked(mockTx.query).mock.calls[0];
      expect(sql).toContain('INSERT INTO "Notification"');
      expect(sql).toContain('ON CONFLICT ("sourceEventId", "userId", "type") DO NOTHING');
      expect(params[1]).toBe('buyer-01');
      expect(params[2]).toBe(validPaymentEvent.eventId);
      expect(params[5]).toBe('PAYMENT_SUCCESS');

      // Callback chưa chạy -> socket chưa được gọi
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();

      // Khi commit xong -> gọi callback phát socket
      expect(typeof callback).toBe('function');
      callback!();

      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
      expect(mockRealtime.publishNotification).toHaveBeenCalledWith('buyer-01', {
        id: insertedRecord.id,
        userId: 'buyer-01',
        title: 'Thanh toán thành công',
        message: 'Đơn hàng của bạn đã được thanh toán thành công qua VNPAY.',
        type: 'PAYMENT_SUCCESS',
        isRead: false,
        metadata: {
          orderId: validPaymentEvent.payload.orderId,
          paymentId: validPaymentEvent.payload.paymentId,
          paymentMethod: 'VNPAY',
        },
        createdAt: '2026-11-12T10:00:01.000Z',
      });
    });

    it('hỗ trợ phương thức thanh toán COD', async () => {
      const codEvent: PaymentSucceededEvent = {
        ...validPaymentEvent,
        payload: {
          ...validPaymentEvent.payload,
          paymentMethod: 'COD',
          transactionId: 'COD_RECEIPT_888',
        },
      };

      const insertedRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'buyer-01',
        sourceEventId: codEvent.eventId,
        title: 'Thanh toán thành công',
        message: 'Đơn hàng của bạn đã được xác nhận thanh toán thành công (COD - Tiền mặt khi nhận hàng).',
        type: 'PAYMENT_SUCCESS',
        isRead: false,
        metadata: {
          orderId: codEvent.payload.orderId,
          paymentId: codEvent.payload.paymentId,
          paymentMethod: 'COD',
        },
        createdAt: new Date('2026-11-12T10:00:01.000Z'),
      };

      vi.mocked(mockTx.query).mockResolvedValueOnce([insertedRecord]);

      const callback = await consumer.handlePaymentSucceeded(mockTx, codEvent);
      expect(typeof callback).toBe('function');
      callback!();

      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(1);
      expect(mockRealtime.publishNotification).toHaveBeenCalledWith('buyer-01', expect.objectContaining({
        type: 'PAYMENT_SUCCESS',
        metadata: expect.objectContaining({ paymentMethod: 'COD' }),
      }));
    });

    it('idempotent: khi nhận lại cùng event (replay) -> DB trả về 0 dòng và không phát socket', async () => {
      // Giả lập ON CONFLICT DO NOTHING -> 0 dòng được insert
      vi.mocked(mockTx.query).mockResolvedValueOnce([]);

      const callback = await consumer.handlePaymentSucceeded(mockTx, validPaymentEvent);

      expect(mockTx.query).toHaveBeenCalledTimes(1);
      expect(callback).toBeUndefined();
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
    });

    it('ném lỗi khi DB query thất bại để transaction rollback và retry', async () => {
      vi.mocked(mockTx.query).mockRejectedValueOnce(new Error('DATABASE_CONNECTION_LOST'));

      await expect(
        consumer.handlePaymentSucceeded(mockTx, validPaymentEvent),
      ).rejects.toThrow('DATABASE_CONNECTION_LOST');

      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
    });

    it('ném PermanentMessageError khi payload thiếu trường bắt buộc', async () => {
      const invalidEvent = {
        ...validPaymentEvent,
        payload: {
          ...validPaymentEvent.payload,
          userId: '',
        },
      };

      await expect(
        consumer.handlePaymentSucceeded(mockTx, invalidEvent as any),
      ).rejects.toThrow(PermanentMessageError);

      expect(mockTx.query).not.toHaveBeenCalled();
    });
  });

  describe('Post-commit best-effort email dispatch [EXT-03]', () => {
    it('không gọi userContact hoặc gửi email khi EmailService đang disabled', async () => {
      const winnerRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'winner-01',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'Thắng',
        message: 'M1',
        type: 'AUCTION_WON',
        isRead: false,
        metadata: {},
        createdAt: new Date(),
      };
      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([winnerRecord])
        .mockResolvedValueOnce([]);

      mockEmailService.isEnabled.mockReturnValue(false);
      const callback = await consumer.handleAuctionEnded(
        mockTx,
        validAuctionEndedEvent,
      );
      callback!();

      await Promise.resolve();
      expect(mockInternalHttp.userContact).not.toHaveBeenCalled();
      expect(mockEmailService.sendNotificationEmail).not.toHaveBeenCalled();
    });

    it('gửi email hậu commit cho các bản ghi đã insert, dedupe userContact và bỏ qua user không active', async () => {
      const winnerRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'winner-01',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'Chúc mừng! Bạn đã thắng phiên đấu giá',
        message: 'Bạn đã thắng.',
        type: 'AUCTION_WON',
        isRead: false,
        metadata: { auctionId: validAuctionEndedEvent.payload.auctionId },
        createdAt: new Date('2026-12-13T10:00:00.000Z'),
      };
      const sellerRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'seller-01',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'Phiên đấu giá đã kết thúc',
        message: 'Đã kết thúc.',
        type: 'AUCTION_ENDED',
        isRead: false,
        metadata: { auctionId: validAuctionEndedEvent.payload.auctionId },
        createdAt: new Date('2026-12-13T10:00:00.000Z'),
      };

      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([winnerRecord])
        .mockResolvedValueOnce([sellerRecord]);

      mockEmailService.isEnabled.mockReturnValue(true);
      mockInternalHttp.userContact
        .mockResolvedValueOnce({
          id: 'winner-01',
          email: 'winner@simonthuan.dev',
          name: 'Winner',
          isActive: true,
        })
        .mockResolvedValueOnce({
          id: 'seller-01',
          email: 'seller@simonthuan.dev',
          name: 'Inactive Seller',
          isActive: false,
        });

      const callback = await consumer.handleAuctionEnded(
        mockTx,
        validAuctionEndedEvent,
      );

      // Trong transaction chưa được gọi auth contact hay gửi email
      expect(mockInternalHttp.userContact).not.toHaveBeenCalled();
      expect(mockEmailService.sendNotificationEmail).not.toHaveBeenCalled();

      callback!();

      await vi.waitFor(() => {
        expect(mockEmailService.sendNotificationEmail).toHaveBeenCalledTimes(1);
      });

      expect(mockInternalHttp.userContact).toHaveBeenCalledTimes(2);
      expect(mockInternalHttp.userContact).toHaveBeenCalledWith(
        'winner-01',
        validAuctionEndedEvent.correlationId,
      );
      expect(mockEmailService.sendNotificationEmail).toHaveBeenCalledWith(
        { email: 'winner@simonthuan.dev', name: 'Winner' },
        expect.objectContaining({ type: 'AUCTION_WON' }),
      );
    });

    it('bỏ qua OUTBID khi shouldSendForType returns false và gửi khi returns true', async () => {
      const outbidRecord: NotificationRecord = {
        id: randomUUID(),
        userId: 'buyer-01',
        sourceEventId: validBidPlacedEvent.eventId,
        title: 'Bạn đã bị vượt giá!',
        message: 'Có người trả giá cao hơn.',
        type: 'OUTBID',
        isRead: false,
        metadata: { currentPrice: '5000000' },
        createdAt: new Date('2026-12-13T10:00:00.000Z'),
      };

      mockEmailService.isEnabled.mockReturnValue(true);
      mockEmailService.shouldSendForType.mockReturnValue(false);
      vi.mocked(mockTx.query).mockResolvedValueOnce([outbidRecord]);

      const cb1 = await consumer.handleBidPlaced(mockTx, validBidPlacedEvent);
      cb1!();
      await Promise.resolve();
      expect(mockInternalHttp.userContact).not.toHaveBeenCalled();

      mockEmailService.shouldSendForType.mockReturnValue(true);
      mockInternalHttp.userContact.mockResolvedValueOnce({
        id: 'buyer-01',
        email: 'buyer@simonthuan.dev',
        name: 'Buyer One',
        isActive: true,
      });
      vi.mocked(mockTx.query).mockResolvedValueOnce([outbidRecord]);

      const cb2 = await consumer.handleBidPlaced(mockTx, validBidPlacedEvent);
      cb2!();
      await vi.waitFor(() => {
        expect(mockEmailService.sendNotificationEmail).toHaveBeenCalledTimes(1);
      });
    });

    it('cô lập lỗi userContact (404/network) và lỗi SMTP/Resend để không ảnh hưởng người nhận khác hoặc throw', async () => {
      const r1: NotificationRecord = {
        id: randomUUID(),
        userId: 'user-missing',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'T1',
        message: 'M1',
        type: 'AUCTION_WON',
        isRead: false,
        metadata: {},
        createdAt: new Date(),
      };
      const r2: NotificationRecord = {
        id: randomUUID(),
        userId: 'user-smtp-fail',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'T2',
        message: 'M2',
        type: 'AUCTION_ENDED',
        isRead: false,
        metadata: {},
        createdAt: new Date(),
      };
      const r3: NotificationRecord = {
        id: randomUUID(),
        userId: 'user-smtp-fail',
        sourceEventId: validAuctionEndedEvent.eventId,
        title: 'T3',
        message: 'M3',
        type: 'AUCTION_WON',
        isRead: false,
        metadata: {},
        createdAt: new Date(),
      };

      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([r1])
        .mockResolvedValueOnce([r2]);

      mockEmailService.isEnabled.mockReturnValue(true);
      mockInternalHttp.userContact
        .mockRejectedValueOnce(new Error('404 Not Found'))
        .mockResolvedValueOnce({
          id: 'user-smtp-fail',
          email: 'seller@simonthuan.dev',
          name: 'Seller',
          isActive: true,
        });
      mockEmailService.sendNotificationEmail.mockRejectedValueOnce(
        new Error('SMTP_TIMEOUT'),
      );

      const callback = await consumer.handleAuctionEnded(
        mockTx,
        validAuctionEndedEvent,
      );
      expect(() => callback!()).not.toThrow();

      await vi.waitFor(() => {
        expect(mockEmailService.sendNotificationEmail).toHaveBeenCalledTimes(1);
      });

      // Kiểm tra dedupe userContact khi có nhiều record cùng userId
      mockInternalHttp.userContact.mockClear().mockResolvedValueOnce({
        id: 'user-smtp-fail',
        email: 'seller@simonthuan.dev',
        name: 'Seller',
        isActive: true,
      });
      mockEmailService.sendNotificationEmail.mockClear().mockResolvedValue({
        sent: true,
      });
      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([r2])
        .mockResolvedValueOnce([r3]);

      const cbSameUser = await consumer.handleAuctionEnded(
        mockTx,
        validAuctionEndedEvent,
      );
      cbSameUser!();

      await vi.waitFor(() => {
        expect(mockEmailService.sendNotificationEmail).toHaveBeenCalledTimes(2);
      });
      expect(mockInternalHttp.userContact).toHaveBeenCalledTimes(1);
    });

    it('không gửi email khi event bị replay (0 dòng insert)', async () => {
      mockEmailService.isEnabled.mockReturnValue(true);
      vi.mocked(mockTx.query).mockResolvedValueOnce([]);

      const callback = await consumer.handleBidPlaced(mockTx, validBidPlacedEvent);
      expect(callback).toBeUndefined();
      expect(mockInternalHttp.userContact).not.toHaveBeenCalled();
      expect(mockEmailService.sendNotificationEmail).not.toHaveBeenCalled();
    });
  });

  describe('prepareFraudFlagged & handleFraudFlagged [P07]', () => {
    const validFraudEvent: FraudFlaggedEvent = {
      eventId: '50000000-0000-4000-8000-000000000001',
      eventName: 'fraud.flagged',
      schemaVersion: 1,
      occurredAt: '2026-12-21T10:00:00.000Z',
      producer: 'ai',
      aggregateId: '60000000-0000-4000-8000-000000000001',
      aggregateVersion: 1,
      correlationId: randomUUID(),
      payload: {
        caseId: '60000000-0000-4000-8000-000000000001',
        auctionId: '20000000-0000-4000-8000-000000000001',
        bidderId: '10000000-0000-4000-8000-000000000003',
        score: 0.87,
        reasons: ['bid_interval'],
        modelVersion: 'rules-v1',
        flaggedAt: '2026-12-21T10:00:00.000Z',
      },
    };

    it('prepareFraudFlagged gọi Auth internal admin-recipients ngoài transaction và ném lỗi khi Auth lỗi', async () => {
      mockInternalHttp.adminNotificationRecipients.mockResolvedValueOnce({
        userIds: ['admin-1', 'admin-2'],
      });

      const ids = await consumer.prepareFraudFlagged(validFraudEvent);
      expect(ids).toEqual(['admin-1', 'admin-2']);
      expect(mockInternalHttp.adminNotificationRecipients).toHaveBeenCalledWith(
        validFraudEvent.correlationId,
      );

      mockInternalHttp.adminNotificationRecipients.mockRejectedValueOnce(
        new Error('Auth unavailable'),
      );
      await expect(consumer.prepareFraudFlagged(validFraudEvent)).rejects.toThrow(
        'Auth unavailable',
      );
    });

    it('prepareFraudFlagged ném PermanentMessageError cho payload sai mà không gọi Auth', async () => {
      await expect(
        consumer.prepareFraudFlagged({
          ...validFraudEvent,
          payload: { ...validFraudEvent.payload, caseId: '' },
        } as never),
      ).rejects.toThrow(PermanentMessageError);

      expect(mockInternalHttp.adminNotificationRecipients).not.toHaveBeenCalled();
    });

    it('ghi FRAUD_ALERT cho từng admin trong tx và phát socket + email sau commit', async () => {
      const admin1 = '10000000-0000-4000-8000-000000000001';
      const admin2 = '10000000-0000-4000-8000-000000000008';

      const record1: NotificationRecord = {
        id: randomUUID(),
        userId: admin1,
        sourceEventId: validFraudEvent.eventId,
        title: 'Cảnh báo gian lận mới cần duyệt',
        message: 'Hệ thống AI vừa phát hiện một trường hợp nghi ngờ gian lận cần quản trị viên xem xét.',
        type: 'FRAUD_ALERT',
        isRead: false,
        metadata: { caseId: validFraudEvent.payload.caseId },
        createdAt: new Date('2026-12-21T10:00:01.000Z'),
      };
      const record2: NotificationRecord = {
        ...record1,
        id: randomUUID(),
        userId: admin2,
      };

      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([record1])
        .mockResolvedValueOnce([record2]);

      mockEmailService.isEnabled.mockReturnValue(true);
      mockInternalHttp.userContact
        .mockResolvedValueOnce({
          id: admin1,
          email: 'admin1@simonthuan.dev',
          name: 'Admin One',
          isActive: true,
        })
        .mockResolvedValueOnce({
          id: admin2,
          email: 'admin2@simonthuan.dev',
          name: 'Admin Two',
          isActive: true,
        });

      const callback = await consumer.handleFraudFlagged(
        mockTx,
        validFraudEvent,
        [admin1, admin2],
      );

      expect(mockInternalHttp.adminNotificationRecipients).not.toHaveBeenCalled();
      expect(mockTx.query).toHaveBeenCalledTimes(2);
      const [sql, ...params] = vi.mocked(mockTx.query).mock.calls[0];
      expect(sql).toContain('INSERT INTO "Notification"');
      expect(params[5]).toBe('FRAUD_ALERT');
      expect(JSON.parse(String(params[6]))).toEqual({
        caseId: validFraudEvent.payload.caseId,
      });

      // Chưa phát socket/email trước khi commit
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();
      expect(mockEmailService.sendNotificationEmail).not.toHaveBeenCalled();

      expect(typeof callback).toBe('function');
      callback!();

      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
      expect(mockRealtime.publishNotification).toHaveBeenCalledWith(
        admin1,
        expect.objectContaining({
          type: 'FRAUD_ALERT',
          metadata: { caseId: validFraudEvent.payload.caseId },
        }),
      );

      await vi.waitFor(() => {
        expect(mockEmailService.sendNotificationEmail).toHaveBeenCalledTimes(2);
      });
    });

    it('không phát socket khi replay (0 dòng insert) và cô lập lỗi socket giữa các admin', async () => {
      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([])
        .mockResolvedValueOnce([]);

      const replayCb = await consumer.handleFraudFlagged(
        mockTx,
        validFraudEvent,
        ['admin-1', 'admin-2'],
      );
      expect(replayCb).toBeUndefined();
      expect(mockRealtime.publishNotification).not.toHaveBeenCalled();

      const r1: NotificationRecord = {
        id: randomUUID(),
        userId: 'admin-1',
        sourceEventId: validFraudEvent.eventId,
        title: 'T1',
        message: 'M1',
        type: 'FRAUD_ALERT',
        isRead: false,
        metadata: { caseId: validFraudEvent.payload.caseId },
        createdAt: new Date(),
      };
      const r2: NotificationRecord = { ...r1, id: randomUUID(), userId: 'admin-2' };

      vi.mocked(mockTx.query)
        .mockResolvedValueOnce([r1])
        .mockResolvedValueOnce([r2]);
      mockRealtime.publishNotification.mockImplementationOnce(() => {
        throw new Error('REDIS_DOWN');
      });

      const cb = await consumer.handleFraudFlagged(mockTx, validFraudEvent, [
        'admin-1',
        'admin-2',
      ]);
      expect(() => cb!()).not.toThrow();
      expect(mockRealtime.publishNotification).toHaveBeenCalledTimes(2);
    });
  });
});

