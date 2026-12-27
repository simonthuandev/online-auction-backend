import {
  PermanentMessageError,
  type IntegrationEvent,
} from '@app/common';
import type { NotificationType } from '../notification.dto.js';

export type BidPlacedEvent = Extract<
  IntegrationEvent,
  { eventName: 'bid.placed' }
>;
export type AuctionEndedEvent = Extract<
  IntegrationEvent,
  { eventName: 'auction.ended' }
>;
export type PaymentSucceededEvent = Extract<
  IntegrationEvent,
  { eventName: 'payment.succeeded' }
>;
export type OrderCompletedEvent = Extract<
  IntegrationEvent,
  { eventName: 'order.completed' }
>;
export type SellerApplicationUpdatedEvent = Extract<
  IntegrationEvent,
  { eventName: 'seller.application.updated' }
>;
export type DepositHeldEvent = Extract<
  IntegrationEvent,
  { eventName: 'deposit.held' }
>;
export type DepositRefundedEvent = Extract<
  IntegrationEvent,
  { eventName: 'deposit.refunded' }
>;
export type DepositForfeitedEvent = Extract<
  IntegrationEvent,
  { eventName: 'deposit.forfeited' }
>;
export type FraudFlaggedEvent = Extract<
  IntegrationEvent,
  { eventName: 'fraud.flagged' }
>;

export interface NotificationDraft {
  userId: string;
  type: NotificationType;
  title: string;
  message: string;
  metadata: Record<string, unknown>;
}

/**
 * Hàm thuần tạo bản nháp thông báo từ sự kiện bid.placed:
 * - previousBidderId khác null và khác newBidderId -> tạo 1 thông báo OUTBID cho previousBidder.
 * - Ngược lại (không có người trước hoặc người trước tự nâng giá) -> không tạo gì ([]).
 * - Không chứa thông tin nhạy cảm: không email, không ID của người trả giá mới.
 */
export function buildNotificationsFromBidPlaced(
  event: IntegrationEvent,
): NotificationDraft[] {
  if (!event || typeof event !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT: Event is missing');
  }
  if (event.eventName !== 'bid.placed') {
    throw new PermanentMessageError(
      `INVALID_EVENT_NAME: Expected bid.placed but got ${event.eventName}`,
    );
  }

  const payload = (event as BidPlacedEvent).payload;
  if (!payload || typeof payload !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT_PAYLOAD: Payload is missing');
  }

  const {
    auctionId,
    productId,
    productTitle,
    newBidderId,
    previousBidderId,
    currentPrice,
    currency,
  } = payload;

  if (
    !auctionId ||
    !productId ||
    !productTitle ||
    !newBidderId ||
    !currentPrice ||
    previousBidderId === undefined
  ) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing required fields in bid.placed',
    );
  }

  // Không có người trước hoặc tự nâng giá chính mình -> không thông báo OUTBID
  if (previousBidderId === null || previousBidderId === newBidderId) {
    return [];
  }

  return [
    {
      userId: previousBidderId,
      type: 'OUTBID',
      title: 'Bạn đã bị vượt giá!',
      message: `Đã có người đặt giá cao hơn cho sản phẩm "${productTitle}".`,
      metadata: {
        auctionId,
        productId,
        currentPrice,
        currency: currency || 'VND',
      },
    },
  ];
}

/**
 * Hàm thuần tạo bản nháp thông báo từ sự kiện auction.ended:
 * - Có winner: tạo AUCTION_WON cho winner và AUCTION_ENDED cho seller.
 * - Không có winner: chỉ tạo AUCTION_ENDED cho seller.
 * - Không chứa thông tin nhạy cảm (không PII, không chéo user ID trong message/metadata).
 */
export function buildNotificationsFromAuctionEnded(
  event: IntegrationEvent,
): NotificationDraft[] {
  if (!event || typeof event !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT: Event is missing');
  }
  if (event.eventName !== 'auction.ended') {
    throw new PermanentMessageError(
      `INVALID_EVENT_NAME: Expected auction.ended but got ${event.eventName}`,
    );
  }

  const payload = (event as AuctionEndedEvent).payload;
  if (!payload || typeof payload !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT_PAYLOAD: Payload is missing');
  }

  const {
    auctionId,
    productId,
    productTitle,
    sellerId,
    winnerId,
    finalPrice,
    currency,
  } = payload;

  if (
    !auctionId ||
    !productId ||
    !productTitle ||
    !sellerId ||
    winnerId === undefined ||
    finalPrice === undefined
  ) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing required fields in auction.ended',
    );
  }

  const drafts: NotificationDraft[] = [];

  if (winnerId !== null) {
    if (!finalPrice) {
      throw new PermanentMessageError(
        'INVALID_EVENT_PAYLOAD: finalPrice cannot be null or empty when winner exists',
      );
    }

    // 1. Thông báo AUCTION_WON cho người thắng cuộc (không chứa sellerId)
    drafts.push({
      userId: winnerId,
      type: 'AUCTION_WON',
      title: 'Chúc mừng! Bạn đã thắng phiên đấu giá',
      message: `Bạn đã thắng phiên đấu giá sản phẩm "${productTitle}" với mức giá ${finalPrice} ${currency || 'VND'}.`,
      metadata: {
        auctionId,
        productId,
        finalPrice,
        currency: currency || 'VND',
      },
    });

    // 2. Thông báo AUCTION_ENDED cho người bán (không chứa winnerId)
    drafts.push({
      userId: sellerId,
      type: 'AUCTION_ENDED',
      title: 'Phiên đấu giá đã kết thúc',
      message: `Phiên đấu giá sản phẩm "${productTitle}" đã kết thúc thành công với người thắng cuộc.`,
      metadata: {
        auctionId,
        productId,
        finalPrice,
        currency: currency || 'VND',
      },
    });
  } else {
    // Không có người thắng cuộc -> chỉ gửi AUCTION_ENDED cho seller
    drafts.push({
      userId: sellerId,
      type: 'AUCTION_ENDED',
      title: 'Phiên đấu giá đã kết thúc',
      message: `Phiên đấu giá sản phẩm "${productTitle}" đã kết thúc mà không có người trả giá thành công.`,
      metadata: {
        auctionId,
        productId,
      },
    });
  }

  return drafts;
}

/**
 * Hàm thuần tạo bản nháp thông báo từ sự kiện payment.succeeded:
 * - Tạo đúng 1 thông báo PAYMENT_SUCCESS cho người mua (userId).
 * - metadata CHỈ gồm: orderId, paymentId, paymentMethod.
 * - Tuyệt đối không chứa: transactionId, providerResponse, token/chữ ký, mã tham chiếu nhà cung cấp hay bí mật thanh toán.
 * - Hỗ trợ cả 2 phương thức COD và VNPAY.
 * - Lỗi thiếu trường bắt buộc hoặc sai phương thức -> ném PermanentMessageError.
 */
export function buildNotificationsFromPaymentSucceeded(
  event: IntegrationEvent,
): NotificationDraft[] {
  if (!event || typeof event !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT: Event is missing');
  }
  if (event.eventName !== 'payment.succeeded') {
    throw new PermanentMessageError(
      `INVALID_EVENT_NAME: Expected payment.succeeded but got ${event.eventName}`,
    );
  }

  const payload = (event as PaymentSucceededEvent).payload;
  if (!payload || typeof payload !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT_PAYLOAD: Payload is missing');
  }

  const {
    paymentId,
    orderId,
    userId,
    amount,
    currency,
    paymentMethod,
    transactionId,
    paidAt,
  } = payload;

  if (
    !paymentId ||
    typeof paymentId !== 'string' ||
    !paymentId.trim() ||
    !orderId ||
    typeof orderId !== 'string' ||
    !orderId.trim() ||
    !userId ||
    typeof userId !== 'string' ||
    !userId.trim() ||
    !amount ||
    typeof amount !== 'string' ||
    !amount.trim() ||
    currency !== 'VND' ||
    !paymentMethod ||
    !transactionId ||
    typeof transactionId !== 'string' ||
    !transactionId.trim() ||
    !paidAt ||
    typeof paidAt !== 'string' ||
    !paidAt.trim()
  ) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing required fields in payment.succeeded',
    );
  }

  if (
    paymentMethod !== 'COD' &&
    paymentMethod !== 'VNPAY' &&
    paymentMethod !== 'CARD'
  ) {
    throw new PermanentMessageError(
      `INVALID_EVENT_PAYLOAD: Unsupported paymentMethod ${String(paymentMethod)}`,
    );
  }

  const message =
    paymentMethod === 'COD'
      ? 'Đơn hàng của bạn đã được xác nhận thanh toán thành công (COD - Tiền mặt khi nhận hàng).'
      : paymentMethod === 'CARD'
        ? 'Đơn hàng của bạn đã được thanh toán thành công bằng thẻ đã lưu.'
        : 'Đơn hàng của bạn đã được thanh toán thành công qua VNPAY.';

  return [
    {
      userId,
      type: 'PAYMENT_SUCCESS',
      title: 'Thanh toán thành công',
      message,
      metadata: {
        orderId,
        paymentId,
        paymentMethod,
      },
    },
  ];
}

/**
 * Hàm thuần tạo bản nháp thông báo ORDER_COMPLETED cho cả người mua và người bán.
 */
export function buildNotificationsFromOrderCompleted(
  event: IntegrationEvent,
): NotificationDraft[] {
  if (!event || typeof event !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT: Event is missing');
  }
  if (event.eventName !== 'order.completed') {
    throw new PermanentMessageError(
      `INVALID_EVENT_NAME: Expected order.completed but got ${event.eventName}`,
    );
  }

  const payload = (event as OrderCompletedEvent).payload;
  if (!payload || typeof payload !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT_PAYLOAD: Payload is missing');
  }

  const {
    orderId,
    auctionId,
    productId,
    productTitle,
    buyerId,
    sellerId,
    totalAmount,
    currency,
    paymentMethod,
    deliveredAt,
    completedAt,
  } = payload;

  const hasRequiredStrings = [
    orderId,
    auctionId,
    productId,
    productTitle,
    buyerId,
    sellerId,
    totalAmount,
    deliveredAt,
    completedAt,
  ].every((val) => typeof val === 'string' && val.trim().length > 0);

  if (!hasRequiredStrings || currency !== 'VND') {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing required fields in order.completed',
    );
  }

  const metadata = {
    orderId,
    auctionId,
    productId,
    paymentMethod: paymentMethod ?? null,
  };

  return [
    {
      userId: buyerId,
      type: 'ORDER_COMPLETED',
      title: 'Đơn hàng đã giao thành công',
      message: `Đơn hàng "${productTitle}" đã được giao và hoàn tất.`,
      metadata,
    },
    {
      userId: sellerId,
      type: 'ORDER_COMPLETED',
      title: 'Đơn hàng đã hoàn tất',
      message: `Đơn hàng "${productTitle}" đã được giao đến người mua và hoàn tất.`,
      metadata,
    },
  ];
}

/**
 * Kiểm tra cấu trúc sự kiện seller.application.updated.
 */
export function validateSellerApplicationUpdatedEvent(
  event: IntegrationEvent,
): SellerApplicationUpdatedEvent {
  if (!event || typeof event !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT: Event is missing');
  }
  if (event.eventName !== 'seller.application.updated') {
    throw new PermanentMessageError(
      `INVALID_EVENT_NAME: Expected seller.application.updated but got ${event.eventName}`,
    );
  }
  const payload = (event as SellerApplicationUpdatedEvent).payload;
  if (!payload || typeof payload !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT_PAYLOAD: Payload is missing');
  }
  const { applicationId, userId, shopName, status, updatedAt } = payload;
  if (
    !applicationId ||
    !userId ||
    !shopName ||
    !updatedAt ||
    (status !== 'PENDING' && status !== 'APPROVED' && status !== 'REJECTED')
  ) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing or invalid fields in seller.application.updated',
    );
  }
  return event as SellerApplicationUpdatedEvent;
}

/**
 * Hàm thuần tạo danh sách thông báo SELLER_APPLICATION_UPDATE:
 * - PENDING -> gửi cho tất cả ADMIN đang hoạt động
 * - APPROVED / REJECTED -> gửi cho chính userId nộp đơn
 */
export function buildNotificationsFromSellerApplicationUpdated(
  event: IntegrationEvent,
  adminUserIds: string[] = [],
): NotificationDraft[] {
  const validEvent = validateSellerApplicationUpdatedEvent(event);
  const { applicationId, userId, shopName, status, rejectionReason } =
    validEvent.payload;

  if (status === 'PENDING') {
    const uniqueAdminIds = [
      ...new Set(
        adminUserIds
          .filter((id): id is string => typeof id === 'string')
          .map((id) => id.trim())
          .filter((id) => id.length > 0),
      ),
    ];
    return uniqueAdminIds.map((adminId) => ({
      userId: adminId,
      type: 'SELLER_APPLICATION_UPDATE',
      title: 'Có đơn đăng ký Người bán mới',
      message: `Cửa hàng "${shopName}" vừa gửi hồ sơ đăng ký trở thành Người bán cần xét duyệt.`,
      metadata: {
        applicationId,
        status: 'PENDING',
        shopName,
      },
    }));
  }

  if (status === 'APPROVED') {
    return [
      {
        userId,
        type: 'SELLER_APPLICATION_UPDATE',
        title: 'Đơn đăng ký Người bán đã được duyệt',
        message: `Chúc mừng! Hồ sơ cửa hàng "${shopName}" đã được duyệt. Tài khoản của bạn đã được nâng cấp lên quyền Người bán.`,
        metadata: {
          applicationId,
          status: 'APPROVED',
          shopName,
        },
      },
    ];
  }

  return [
    {
      userId,
      type: 'SELLER_APPLICATION_UPDATE',
      title: 'Đơn đăng ký Người bán bị từ chối',
      message: rejectionReason
        ? `Hồ sơ cửa hàng "${shopName}" đã bị từ chối. Lý do: ${rejectionReason}`
        : `Hồ sơ cửa hàng "${shopName}" đã bị từ chối.`,
      metadata: {
        applicationId,
        status: 'REJECTED',
        shopName,
        ...(rejectionReason ? { rejectionReason } : {}),
      },
    },
  ];
}

export function buildNotificationsFromDepositHeld(
  event: IntegrationEvent,
): NotificationDraft[] {
  if (!event || event.eventName !== 'deposit.held') {
    throw new PermanentMessageError('INVALID_EVENT: Expected deposit.held');
  }
  const { depositId, auctionId, userId, amount, cardBrand, cardLast4 } =
    (event as DepositHeldEvent).payload;
  if (!depositId || !auctionId || !userId || !amount) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing fields in deposit.held',
    );
  }
  return [
    {
      userId,
      type: 'DEPOSIT_HELD',
      title: 'Đã tạm giữ tiền đặt cọc',
      message: `Hệ thống đã tạm giữ ${amount} VND từ thẻ ${cardBrand} •••• ${cardLast4}. Bạn đã có thể đặt giá trong phiên đấu giá này.`,
      metadata: {
        depositId,
        auctionId,
        amount,
        cardBrand,
        cardLast4,
      },
    },
  ];
}

export function buildNotificationsFromDepositRefunded(
  event: IntegrationEvent,
): NotificationDraft[] {
  if (!event || event.eventName !== 'deposit.refunded') {
    throw new PermanentMessageError('INVALID_EVENT: Expected deposit.refunded');
  }
  const { depositId, auctionId, userId, amount, cardBrand, cardLast4 } =
    (event as DepositRefundedEvent).payload;
  if (!depositId || !auctionId || !userId || !amount) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing fields in deposit.refunded',
    );
  }
  return [
    {
      userId,
      type: 'DEPOSIT_REFUNDED',
      title: 'Đã hoàn lại tiền đặt cọc',
      message: `Phiên đấu giá đã kết thúc. Khoản cọc ${amount} VND đã được hoàn về thẻ ${cardBrand} •••• ${cardLast4}.`,
      metadata: {
        depositId,
        auctionId,
        amount,
        cardBrand,
        cardLast4,
      },
    },
  ];
}

export function buildNotificationsFromDepositForfeited(
  event: IntegrationEvent,
): NotificationDraft[] {
  if (!event || event.eventName !== 'deposit.forfeited') {
    throw new PermanentMessageError(
      'INVALID_EVENT: Expected deposit.forfeited',
    );
  }
  const { depositId, auctionId, orderId, userId, amount, reason } =
    (event as DepositForfeitedEvent).payload;
  if (!depositId || !auctionId || !orderId || !userId || !amount) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Missing fields in deposit.forfeited',
    );
  }
  return [
    {
      userId,
      type: 'DEPOSIT_FORFEITED',
      title: 'Khoản đặt cọc đã bị tịch thu',
      message: `Đơn hàng bị hủy do quá hạn thanh toán (${reason}). Khoản cọc ${amount} VND đã bị tịch thu theo quy định.`,
      metadata: {
        depositId,
        auctionId,
        orderId,
        amount,
        reason,
      },
    },
  ];
}

/**
 * Kiểm tra cấu trúc sự kiện fraud.flagged theo contracts/events/fraud.flagged.v1.json.
 * Lỗi schema/thiếu trường bắt buộc -> ném PermanentMessageError để đưa vào DLQ.
 */
export function validateFraudFlaggedEvent(
  event: IntegrationEvent,
): FraudFlaggedEvent {
  if (!event || typeof event !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT: Event is missing');
  }
  if (event.eventName !== 'fraud.flagged') {
    throw new PermanentMessageError(
      `INVALID_EVENT_NAME: Expected fraud.flagged but got ${event.eventName}`,
    );
  }

  const payload = (event as FraudFlaggedEvent).payload;
  if (!payload || typeof payload !== 'object') {
    throw new PermanentMessageError('INVALID_EVENT_PAYLOAD: Payload is missing');
  }

  const {
    caseId,
    auctionId,
    bidderId,
    score,
    reasons,
    modelVersion,
    flaggedAt,
  } = payload;

  const hasNonEmptyStrings = [
    caseId,
    auctionId,
    bidderId,
    modelVersion,
    flaggedAt,
  ].every((val) => typeof val === 'string' && val.trim().length > 0);

  if (
    !hasNonEmptyStrings ||
    typeof score !== 'number' ||
    !Number.isFinite(score) ||
    score < 0 ||
    score > 1 ||
    !Array.isArray(reasons) ||
    reasons.length === 0 ||
    !reasons.every((r) => typeof r === 'string' && r.trim().length > 0)
  ) {
    throw new PermanentMessageError(
      'INVALID_EVENT_PAYLOAD: Invalid or missing fields in fraud.flagged',
    );
  }

  return event as FraudFlaggedEvent;
}

/**
 * Hàm thuần tạo danh sách thông báo FRAUD_ALERT cho từng ADMIN đang hoạt động.
 * - Chỉ gửi thông báo chung kèm metadata { caseId } theo D01.
 * - Tuyệt đối không lộ bidderId, score, reasons, modelVersion, auctionId hay thông tin duyệt.
 */
export function buildNotificationsFromFraudFlagged(
  event: IntegrationEvent,
  adminUserIds: string[],
): NotificationDraft[] {
  const validEvent = validateFraudFlaggedEvent(event);

  if (!Array.isArray(adminUserIds)) {
    throw new PermanentMessageError(
      'INVALID_ADMIN_RECIPIENTS: adminUserIds must be an array',
    );
  }

  const uniqueAdminIds = [
    ...new Set(
      adminUserIds
        .filter((id): id is string => typeof id === 'string')
        .map((id) => id.trim())
        .filter((id) => id.length > 0),
    ),
  ];

  return uniqueAdminIds.map((userId) => ({
    userId,
    type: 'FRAUD_ALERT',
    title: 'Cảnh báo gian lận mới cần duyệt',
    message:
      'Hệ thống AI vừa phát hiện một trường hợp nghi ngờ gian lận cần quản trị viên xem xét.',
    metadata: {
      caseId: validEvent.payload.caseId,
    },
  }));
}
