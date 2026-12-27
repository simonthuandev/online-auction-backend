export const RMQ_EXCHANGES = {
  AUTH: 'auth_exchange',
  AUCTION: 'auction_exchange',
  PAYMENT: 'payment_exchange',
  ORDER: 'order_exchange',
  AI: 'ai_exchange',
} as const;
export const RMQ_ROUTING_KEYS = {
  SELLER_APPLICATION_UPDATED: 'seller.application.updated',
  AUCTION_STARTED: 'auction.started',
  BID_PLACED: 'bid.placed',
  AUCTION_ENDED: 'auction.ended',
  PAYMENT_SUCCEEDED: 'payment.succeeded',
  DEPOSIT_HELD: 'deposit.held',
  DEPOSIT_APPLIED: 'deposit.applied',
  DEPOSIT_REFUNDED: 'deposit.refunded',
  DEPOSIT_FORFEITED: 'deposit.forfeited',
  ORDER_COMPLETED: 'order.completed',
  ORDER_CANCELLED: 'order.cancelled',
  FRAUD_FLAGGED: 'fraud.flagged',
} as const;
export const RMQ_BINDINGS = [
  {
    service: 'product',
    queue: 'queue.product.auction-events',
    bindings: [
      ['auction_exchange', 'auction.started'],
      ['auction_exchange', 'auction.ended'],
      ['order_exchange', 'order.cancelled'],
    ],
  },
  {
    service: 'auction',
    queue: 'queue.auction.events',
    bindings: [
      ['payment_exchange', 'deposit.held'],
      ['payment_exchange', 'deposit.refunded'],
      ['payment_exchange', 'deposit.forfeited'],
    ],
  },
  {
    service: 'order',
    queue: 'queue.order.events',
    bindings: [
      ['auction_exchange', 'auction.ended'],
      ['payment_exchange', 'payment.succeeded'],
      ['payment_exchange', 'deposit.applied'],
    ],
  },
  {
    service: 'payment',
    queue: 'queue.payment.events',
    bindings: [
      ['auction_exchange', 'auction.ended'],
      ['order_exchange', 'order.cancelled'],
    ],
  },
  {
    service: 'notification',
    queue: 'queue.notification.events',
    bindings: [
      ['auction_exchange', 'bid.placed'],
      ['auction_exchange', 'auction.ended'],
      ['payment_exchange', 'payment.succeeded'],
      ['payment_exchange', 'deposit.held'],
      ['payment_exchange', 'deposit.refunded'],
      ['payment_exchange', 'deposit.forfeited'],
      ['order_exchange', 'order.completed'],
      ['auth_exchange', 'seller.application.updated'],
      ['ai_exchange', 'fraud.flagged'],
    ],
  },
] as const;
export const RMQ_QUEUES = {
  PRODUCT: 'queue.product.auction-events',
  AUCTION: 'queue.auction.events',
  ORDER: 'queue.order.events',
  PAYMENT: 'queue.payment.events',
  NOTIFICATION: 'queue.notification.events',
} as const;
