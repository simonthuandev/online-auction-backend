import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { randomUUID } from 'node:crypto';
import { VnpayService } from './vnpay.service.js';
import { signVnpayParams } from './vnpay.crypto.js';

describe('VnpayService', () => {
  const originalEnv = { ...process.env };
  const secret = 'UNIT_TEST_VNPAY_SECRET_12345';
  const tmnCode = 'TESTTMN1';

  let mockDb: {
    query: ReturnType<typeof vi.fn>;
    execute: ReturnType<typeof vi.fn>;
    transaction: ReturnType<typeof vi.fn>;
  };
  let mockTx: {
    query: ReturnType<typeof vi.fn>;
    execute: ReturnType<typeof vi.fn>;
  };
  let service: VnpayService;

  const paymentId = randomUUID();
  const orderId = randomUUID();
  const userId = randomUUID();
  const attemptId = randomUUID();
  const txnRef = randomUUID().replaceAll('-', '');

  function makeSignedQuery(overrides: Record<string, string> = {}) {
    const base: Record<string, string> = {
      vnp_TmnCode: tmnCode,
      vnp_Amount: '25000000',
      vnp_TxnRef: txnRef,
      vnp_ResponseCode: '00',
      vnp_TransactionStatus: '00',
      vnp_TransactionNo: '14009988',
      vnp_PayDate: '20261111173000',
      ...overrides,
    };
    const vnp_SecureHash = signVnpayParams(base, secret);
    return { ...base, vnp_SecureHash };
  }

  beforeEach(() => {
    process.env.VNPAY_TMN_CODE = tmnCode;
    process.env.VNPAY_HASH_SECRET = secret;

    mockTx = {
      query: vi.fn(),
      execute: vi.fn().mockResolvedValue(1),
    };
    mockDb = {
      query: vi.fn(),
      execute: vi.fn(),
      transaction: vi.fn(async (fn: (tx: typeof mockTx) => Promise<unknown>) =>
        fn(mockTx),
      ),
    };
    service = new VnpayService(mockDb as never);
  });

  afterEach(() => {
    process.env = { ...originalEnv };
  });

  describe('handleIpn', () => {
    it('returns RspCode 99 when VNPay is not configured', async () => {
      delete process.env.VNPAY_HASH_SECRET;
      const res = await service.handleIpn({ vnp_TxnRef: txnRef });
      expect(res).toEqual({ RspCode: '99', Message: 'VNPay is not configured' });
      expect(mockDb.transaction).not.toHaveBeenCalled();
    });

    it('returns RspCode 97 on invalid checksum without touching DB', async () => {
      const res = await service.handleIpn({
        ...makeSignedQuery(),
        vnp_SecureHash: 'f'.repeat(128),
      });
      expect(res).toEqual({ RspCode: '97', Message: 'Invalid checksum' });
      expect(mockDb.transaction).not.toHaveBeenCalled();
    });

    it('returns RspCode 01 when attempt is not found', async () => {
      mockTx.query.mockResolvedValueOnce([]);
      const res = await service.handleIpn(makeSignedQuery());
      expect(res).toEqual({ RspCode: '01', Message: 'Order not found' });
    });

    it('returns RspCode 04 when vnp_Amount mismatches Payment.amount * 100', async () => {
      mockTx.query
        .mockResolvedValueOnce([{ id: attemptId, paymentId }])
        .mockResolvedValueOnce([
          {
            id: paymentId,
            orderId,
            userId,
            amount: '250000.00',
            currency: 'VND',
            status: 'PENDING',
            dbNow: new Date('2026-11-11T10:35:00.000Z'),
          },
        ])
        .mockResolvedValueOnce([
          {
            id: attemptId,
            paymentId,
            paymentMethod: 'VNPAY',
            providerReference: txnRef,
            status: 'PENDING',
            expiresAt: new Date('2026-11-11T10:45:00.000Z'),
          },
        ]);

      const res = await service.handleIpn(
        makeSignedQuery({ vnp_Amount: '20000000' }),
      );
      expect(res).toEqual({ RspCode: '04', Message: 'Invalid amount' });
      expect(mockTx.execute).not.toHaveBeenCalled();
    });

    it('returns RspCode 02 idempotently when attempt was already confirmed', async () => {
      mockTx.query
        .mockResolvedValueOnce([{ id: attemptId, paymentId }])
        .mockResolvedValueOnce([
          {
            id: paymentId,
            orderId,
            userId,
            amount: '250000.00',
            currency: 'VND',
            status: 'SUCCESS',
            dbNow: new Date('2026-11-11T10:35:00.000Z'),
          },
        ])
        .mockResolvedValueOnce([
          {
            id: attemptId,
            paymentId,
            paymentMethod: 'VNPAY',
            providerReference: txnRef,
            status: 'SUCCESS',
            expiresAt: new Date('2026-11-11T10:45:00.000Z'),
          },
        ]);

      const res = await service.handleIpn(makeSignedQuery());
      expect(res).toEqual({ RspCode: '02', Message: 'Order already confirmed' });
      expect(mockTx.execute).not.toHaveBeenCalled();
    });

    it('marks attempt FAILED without changing Payment status or emitting event when responseCode != 00', async () => {
      mockTx.query
        .mockResolvedValueOnce([{ id: attemptId, paymentId }])
        .mockResolvedValueOnce([
          {
            id: paymentId,
            orderId,
            userId,
            amount: '250000.00',
            currency: 'VND',
            status: 'PENDING',
            dbNow: new Date('2026-11-11T10:35:00.000Z'),
          },
        ])
        .mockResolvedValueOnce([
          {
            id: attemptId,
            paymentId,
            paymentMethod: 'VNPAY',
            providerReference: txnRef,
            status: 'PENDING',
            expiresAt: new Date('2026-11-11T10:45:00.000Z'),
          },
        ]);

      const res = await service.handleIpn(
        makeSignedQuery({
          vnp_ResponseCode: '24',
          vnp_TransactionStatus: '02',
        }),
      );
      expect(res).toEqual({ RspCode: '00', Message: 'Confirm Success' });
      expect(mockTx.execute).toHaveBeenCalledTimes(1);
      expect(mockTx.execute.mock.calls[0][0]).toContain("status = 'FAILED'");
    });

    it('updates attempt & payment to SUCCESS and enqueues payment.succeeded with UTC paidAt even on late EXPIRED callback', async () => {
      mockTx.query
        .mockResolvedValueOnce([{ id: attemptId, paymentId }])
        .mockResolvedValueOnce([
          {
            id: paymentId,
            orderId,
            userId,
            amount: '250000.00',
            currency: 'VND',
            status: 'PENDING',
            dbNow: new Date('2026-11-11T10:50:00.000Z'),
          },
        ])
        .mockResolvedValueOnce([
          {
            id: attemptId,
            paymentId,
            paymentMethod: 'VNPAY',
            providerReference: txnRef,
            status: 'EXPIRED',
            expiresAt: new Date('2026-11-11T10:45:00.000Z'),
          },
        ]);

      const correlationId = randomUUID();
      const res = await service.handleIpn(makeSignedQuery(), correlationId);
      expect(res).toEqual({ RspCode: '00', Message: 'Confirm Success' });
      expect(mockTx.execute).toHaveBeenCalledTimes(3);

      const attemptSql = mockTx.execute.mock.calls[0][0] as string;
      const attemptArgs = mockTx.execute.mock.calls[0].slice(1);
      expect(attemptSql).toContain('UPDATE "PaymentAttempt"');
      expect(attemptArgs[0]).toBe('14009988');
      expect(attemptArgs[1]).toBe('2026-11-11T10:30:00.000Z'); // GMT+7 17:30 -> UTC 10:30

      const paymentSql = mockTx.execute.mock.calls[1][0] as string;
      expect(paymentSql).toContain('UPDATE "Payment"');

      const outboxSql = mockTx.execute.mock.calls[2][0] as string;
      const outboxArgs = mockTx.execute.mock.calls[2].slice(1);
      expect(outboxSql).toContain('INSERT INTO "OutboxEvent"');
      const envelope = JSON.parse(String(outboxArgs[5]));
      expect(envelope.eventName).toBe('payment.succeeded');
      expect(envelope.correlationId).toBe(correlationId);
      expect(envelope.payload).toMatchObject({
        paymentId,
        orderId,
        userId,
        amount: '250000',
        currency: 'VND',
        paymentMethod: 'VNPAY',
        transactionId: '14009988',
        paidAt: '2026-11-11T10:30:00.000Z',
      });
    });

    it('flags manualRefundRequired without emitting duplicate event when Payment is already SUCCESS via another attempt', async () => {
      mockTx.query
        .mockResolvedValueOnce([{ id: attemptId, paymentId }])
        .mockResolvedValueOnce([
          {
            id: paymentId,
            orderId,
            userId,
            amount: '250000.00',
            currency: 'VND',
            status: 'SUCCESS',
            dbNow: new Date('2026-11-11T10:50:00.000Z'),
          },
        ])
        .mockResolvedValueOnce([
          {
            id: attemptId,
            paymentId,
            paymentMethod: 'VNPAY',
            providerReference: txnRef,
            status: 'EXPIRED',
            expiresAt: new Date('2026-11-11T10:45:00.000Z'),
          },
        ]);

      const res = await service.handleIpn(makeSignedQuery());
      expect(res).toEqual({ RspCode: '02', Message: 'Order already confirmed' });
      expect(mockTx.execute).toHaveBeenCalledTimes(1);
      const savedJson = JSON.parse(String(mockTx.execute.mock.calls[0][3]));
      expect(savedJson.manualRefundRequired).toBe(true);
      expect(savedJson.reason).toBe('PAYMENT_ALREADY_SUCCEEDED');
    });

    it('returns RspCode 99 instead of throwing when unexpected DB error occurs', async () => {
      mockDb.transaction.mockRejectedValueOnce(new Error('DB down'));
      const res = await service.handleIpn(makeSignedQuery());
      expect(res).toEqual({ RspCode: '99', Message: 'Unknown error' });
    });
  });

  describe('handleReturn', () => {
    it('verifies valid checksum without touching DB', () => {
      const res = service.handleReturn(makeSignedQuery());
      expect(res).toEqual({ RspCode: '00', Message: 'Payment verified' });
      expect(mockDb.transaction).not.toHaveBeenCalled();
    });

    it('returns non-00 code when checksum is valid and payment failed', () => {
      const res = service.handleReturn(
        makeSignedQuery({ vnp_ResponseCode: '24', vnp_TransactionStatus: '02' }),
      );
      expect(res).toEqual({ RspCode: '24', Message: 'Payment failed' });
      expect(mockDb.transaction).not.toHaveBeenCalled();
    });

    it('returns RspCode 97 when return checksum is invalid', () => {
      const res = service.handleReturn({
        ...makeSignedQuery(),
        vnp_SecureHash: '0'.repeat(128),
      });
      expect(res).toEqual({ RspCode: '97', Message: 'Invalid checksum' });
      expect(mockDb.transaction).not.toHaveBeenCalled();
    });
  });
});
