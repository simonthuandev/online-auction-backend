import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { escapeHtml, renderNotificationEmail } from './email.templates.js';
import type {
  EmailRecipient,
  NotificationEmailPayload,
} from './email.types.js';

const { createTransportMock, sendMailMock, closeMock } = vi.hoisted(() => {
  const sendMail = vi.fn();
  const close = vi.fn();
  const createTransport = vi.fn(() => ({
    sendMail,
    close,
  }));
  return {
    createTransportMock: createTransport,
    sendMailMock: sendMail,
    closeMock: close,
  };
});

vi.mock('nodemailer', () => ({
  createTransport: createTransportMock,
}));

import { EmailService } from './email.service.js';

describe('Email Templates & EmailService (Unit Tests)', () => {
  const originalEnv = { ...process.env };
  let emailService: EmailService;

  const recipient: EmailRecipient = {
    email: 'buyer@simonthuan.dev',
    name: 'Nguyễn Văn A',
  };

  beforeEach(() => {
    process.env = { ...originalEnv };
    delete process.env.EMAIL_PROVIDER;
    delete process.env.EMAIL_FROM;
    delete process.env.RESEND_API_KEY;
    delete process.env.SMTP_HOST;
    delete process.env.SMTP_PORT;
    delete process.env.SMTP_SECURE;
    delete process.env.SMTP_USER;
    delete process.env.SMTP_PASS;
    delete process.env.EMAIL_NOTIFY_OUTBID;
    delete process.env.EMAIL_ALLOW_TEST_DOMAINS;

    sendMailMock.mockReset().mockResolvedValue({ messageId: '<msg-1>' });
    closeMock.mockReset();
    createTransportMock.mockClear();

    emailService = new EmailService();
  });

  afterEach(() => {
    emailService.onModuleDestroy();
    process.env = { ...originalEnv };
    vi.unstubAllGlobals();
  });

  describe('renderNotificationEmail & escapeHtml', () => {
    it('escapes HTML special characters against XSS', () => {
      expect(escapeHtml('<script>alert("x")</script> & \'test\'')).toBe(
        '&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#39;test&#39;',
      );

      const rendered = renderNotificationEmail(
        {
          email: 'user@simonthuan.dev',
          name: '<img src=x onerror=alert(1)>',
        },
        {
          id: 'notif-xss',
          type: 'OUTBID',
          title: '<b>Vượt giá</b>',
          message: 'Sản phẩm "<script>evil()</script>"',
          metadata: {
            auctionId: 'auc-<bad>',
            currentPrice: '5000000',
            currency: 'VND',
          },
          createdAt: '2026-12-13T10:00:00.000Z',
        },
      );

      expect(rendered.html).not.toContain('<script>');
      expect(rendered.html).not.toContain('<img src=x');
      expect(rendered.html).toContain('&lt;img src=x onerror=alert(1)&gt;');
      expect(rendered.html).toContain('&lt;b&gt;Vượt giá&lt;/b&gt;');
      expect(rendered.html).toContain('auc-&lt;bad&gt;');
    });

    it('renders AUCTION_WON in Vietnamese with formatted VND and excludes sellerId', () => {
      const payload: NotificationEmailPayload = {
        id: 'notif-1',
        type: 'AUCTION_WON',
        title: 'Chúc mừng! Bạn đã thắng phiên đấu giá',
        message: 'Bạn đã thắng sản phẩm "Laptop".',
        metadata: {
          auctionId: 'auc-1',
          productId: 'prod-1',
          sellerId: 'secret-seller-id',
          finalPrice: '20000000',
          currency: 'VND',
        },
        createdAt: '2026-12-13T10:00:00.000Z',
      };

      const rendered = renderNotificationEmail(recipient, payload);

      expect(rendered.subject).toBe(
        '[Online Auction] Chúc mừng! Bạn đã thắng phiên đấu giá',
      );
      expect(rendered.html).toContain('Nguyễn Văn A');
      expect(rendered.html).toContain('20.000.000 VND');
      expect(rendered.html).toContain('auc-1');
      expect(rendered.html).not.toContain('secret-seller-id');
      expect(rendered.text).toContain('20.000.000 VND');
      expect(rendered.text).not.toContain('secret-seller-id');
    });

    it('renders AUCTION_ENDED with and without finalPrice and excludes winnerId', () => {
      const withWinner = renderNotificationEmail(recipient, {
        id: 'notif-2',
        type: 'AUCTION_ENDED',
        title: 'Phiên đấu giá đã kết thúc',
        message: 'Phiên đã kết thúc thành công.',
        metadata: {
          auctionId: 'auc-2',
          winnerId: 'secret-winner-id',
          finalPrice: '3500000',
          currency: 'VND',
        },
        createdAt: '2026-12-13T10:00:00.000Z',
      });

      expect(withWinner.subject).toBe(
        '[Online Auction] Phiên đấu giá của bạn đã kết thúc',
      );
      expect(withWinner.html).toContain('3.500.000 VND');
      expect(withWinner.html).not.toContain('secret-winner-id');

      const withoutWinner = renderNotificationEmail(recipient, {
        id: 'notif-3',
        type: 'AUCTION_ENDED',
        title: 'Phiên đấu giá đã kết thúc',
        message: 'Không có người trả giá.',
        metadata: {
          auctionId: 'auc-3',
        },
        createdAt: '2026-12-13T10:00:00.000Z',
      });

      expect(withoutWinner.html).toContain('auc-3');
      expect(withoutWinner.html).not.toContain('Giá chốt');
    });

    it('renders PAYMENT_SUCCESS for COD/VNPAY and strips transactionId and secrets', () => {
      const rendered = renderNotificationEmail(recipient, {
        id: 'notif-4',
        type: 'PAYMENT_SUCCESS',
        title: 'Thanh toán thành công',
        message: 'Đơn hàng đã được thanh toán.',
        metadata: {
          orderId: 'order-1',
          paymentId: 'pay-1',
          paymentMethod: 'COD',
          transactionId: 'TOP_SECRET_TXN_999',
          providerResponse: 'SECRET_PROVIDER_TOKEN',
        },
        createdAt: '2026-12-13T10:00:00.000Z',
      });

      expect(rendered.subject).toBe(
        '[Online Auction] Xác nhận thanh toán thành công',
      );
      expect(rendered.html).toContain('order-1');
      expect(rendered.html).toContain('pay-1');
      expect(rendered.html).toContain('COD (Tiền mặt khi nhận hàng)');
      expect(rendered.html).not.toContain('TOP_SECRET_TXN_999');
      expect(rendered.html).not.toContain('SECRET_PROVIDER_TOKEN');
      expect(rendered.text).not.toContain('TOP_SECRET_TXN_999');
    });

    it('renders OUTBID and excludes newBidderId', () => {
      const rendered = renderNotificationEmail(recipient, {
        id: 'notif-5',
        type: 'OUTBID',
        title: 'Bạn đã bị vượt giá!',
        message: 'Có người trả giá cao hơn.',
        metadata: {
          auctionId: 'auc-5',
          newBidderId: 'secret-new-bidder',
          currentPrice: '1500000',
          currency: 'VND',
        },
        createdAt: '2026-12-13T10:00:00.000Z',
      });

      expect(rendered.subject).toBe(
        '[Online Auction] Bạn đã bị vượt giá trong phiên đấu giá',
      );
      expect(rendered.html).toContain('1.500.000 VND');
      expect(rendered.html).not.toContain('secret-new-bidder');
    });

    it('renders FRAUD_ALERT with caseId only and excludes sensitive fraud fields', () => {
      const rendered = renderNotificationEmail(recipient, {
        id: 'notif-6',
        type: 'FRAUD_ALERT',
        title: 'Cảnh báo gian lận mới cần duyệt',
        message: 'Hệ thống AI phát hiện nghi ngờ gian lận.',
        metadata: {
          caseId: 'case-12345',
          bidderId: 'secret-bidder-id',
          score: 0.95,
          reasons: ['bid_interval'],
        },
        createdAt: '2026-12-21T10:00:00.000Z',
      });

      expect(rendered.subject).toBe(
        '[Online Auction] Cảnh báo gian lận mới cần duyệt',
      );
      expect(rendered.html).toContain('case-12345');
      expect(rendered.text).toContain('case-12345');
      expect(rendered.html).not.toContain('secret-bidder-id');
      expect(rendered.html).not.toContain('0.95');
      expect(rendered.html).not.toContain('bid_interval');
    });
  });

  describe('Provider & policy checks', () => {
    const sampleNotification: NotificationEmailPayload = {
      id: 'notif-10',
      type: 'AUCTION_WON',
      title: 'Thắng phiên',
      message: 'Bạn đã thắng.',
      metadata: { auctionId: 'auc-10', finalPrice: '100000', currency: 'VND' },
      createdAt: '2026-12-13T10:00:00.000Z',
    };

    it('treats empty, disabled, or unknown EMAIL_PROVIDER as disabled', async () => {
      expect(emailService.isEnabled()).toBe(false);
      await expect(
        emailService.sendNotificationEmail(recipient, sampleNotification),
      ).resolves.toEqual({ sent: false, skippedReason: 'provider_disabled' });

      process.env.EMAIL_PROVIDER = 'unknown-provider';
      expect(emailService.getProvider()).toBe('disabled');
      expect(emailService.isEnabled()).toBe(false);
    });

    it('controls OUTBID emails via EMAIL_NOTIFY_OUTBID', async () => {
      process.env.EMAIL_PROVIDER = 'resend';
      process.env.EMAIL_FROM = 'noreply@auction-mail.simonthuan.dev';
      process.env.RESEND_API_KEY = 're_test_123';

      const fetchMock = vi.fn().mockResolvedValue(new Response('{}', { status: 200 }));
      vi.stubGlobal('fetch', fetchMock);

      const outbidNotification: NotificationEmailPayload = {
        ...sampleNotification,
        type: 'OUTBID',
      };

      expect(emailService.shouldSendForType('OUTBID')).toBe(false);
      await expect(
        emailService.sendNotificationEmail(recipient, outbidNotification),
      ).resolves.toEqual({ sent: false, skippedReason: 'outbid_disabled' });
      expect(fetchMock).not.toHaveBeenCalled();

      process.env.EMAIL_NOTIFY_OUTBID = 'true';
      expect(emailService.shouldSendForType('OUTBID')).toBe(true);
      expect(emailService.shouldSendForType('FRAUD_ALERT')).toBe(true);
      await expect(
        emailService.sendNotificationEmail(recipient, outbidNotification),
      ).resolves.toEqual({ sent: true });
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('skips .test and .example.test domains unless EMAIL_ALLOW_TEST_DOMAINS=true', async () => {
      process.env.EMAIL_PROVIDER = 'smtp';
      process.env.EMAIL_FROM = 'noreply@auction.local';
      process.env.SMTP_HOST = 'mailpit';
      process.env.SMTP_PORT = '1025';

      const testUsers = [
        { email: 'bidder@auction.test', name: 'Bidder' },
        { email: 'qa@sub.example.test', name: 'QA' },
      ];

      for (const user of testUsers) {
        await expect(
          emailService.sendNotificationEmail(user, sampleNotification),
        ).resolves.toEqual({
          sent: false,
          skippedReason: 'test_domain_skipped',
        });
      }
      expect(sendMailMock).not.toHaveBeenCalled();

      process.env.EMAIL_ALLOW_TEST_DOMAINS = 'true';
      await expect(
        emailService.sendNotificationEmail(testUsers[0], sampleNotification),
      ).resolves.toEqual({ sent: true });
      expect(sendMailMock).toHaveBeenCalledTimes(1);
    });
  });

  describe('Resend provider', () => {
    const notification: NotificationEmailPayload = {
      id: 'notif-r1',
      type: 'PAYMENT_SUCCESS',
      title: 'Thanh toán thành công',
      message: 'Thanh toán hoàn tất.',
      metadata: {
        orderId: 'order-r1',
        paymentId: 'pay-r1',
        paymentMethod: 'VNPAY',
      },
      createdAt: '2026-12-13T10:00:00.000Z',
    };

    it('returns missing_config when RESEND_API_KEY or EMAIL_FROM is empty', async () => {
      process.env.EMAIL_PROVIDER = 'resend';
      const fetchMock = vi.fn();
      vi.stubGlobal('fetch', fetchMock);

      await expect(
        emailService.sendNotificationEmail(recipient, notification),
      ).resolves.toEqual({ sent: false, skippedReason: 'missing_config' });
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it('posts email payload to Resend REST API with Bearer auth', async () => {
      process.env.EMAIL_PROVIDER = 'resend';
      process.env.EMAIL_FROM = 'Online Auction <noreply@auction-mail.simonthuan.dev>';
      process.env.RESEND_API_KEY = 're_live_secret_token';

      const fetchMock = vi
        .fn()
        .mockResolvedValue(new Response(JSON.stringify({ id: 'em_1' }), { status: 200 }));
      vi.stubGlobal('fetch', fetchMock);

      await expect(
        emailService.sendNotificationEmail(recipient, notification),
      ).resolves.toEqual({ sent: true });

      expect(fetchMock).toHaveBeenCalledTimes(1);
      const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      expect(url).toBe('https://api.resend.com/emails');
      expect(init.method).toBe('POST');
      expect(init.headers).toEqual({
        Authorization: 'Bearer re_live_secret_token',
        'Content-Type': 'application/json',
      });
      expect(typeof init.body).toBe('string');
      const parsedBody = JSON.parse(init.body as string);
      expect(parsedBody).toEqual(
        expect.objectContaining({
          from: 'Online Auction <noreply@auction-mail.simonthuan.dev>',
          to: ['buyer@simonthuan.dev'],
          subject: '[Online Auction] Xác nhận thanh toán thành công',
        }),
      );
      expect(parsedBody.html).toContain('order-r1');
      expect(parsedBody.text).toContain('pay-r1');
    });

    it('throws error without leaking API key when Resend returns non-2xx', async () => {
      process.env.EMAIL_PROVIDER = 'resend';
      process.env.EMAIL_FROM = 'noreply@auction-mail.simonthuan.dev';
      process.env.RESEND_API_KEY = 're_super_secret_key';

      vi.stubGlobal(
        'fetch',
        vi
          .fn()
          .mockResolvedValue(new Response('Domain not verified', { status: 403 })),
      );

      await expect(
        emailService.sendNotificationEmail(recipient, notification),
      ).rejects.toThrow('Resend API error 403');
    });
  });

  describe('SMTP provider (Gmail & Mailpit)', () => {
    const notification: NotificationEmailPayload = {
      id: 'notif-s1',
      type: 'AUCTION_ENDED',
      title: 'Phiên đấu giá đã kết thúc',
      message: 'Phiên đã kết thúc.',
      metadata: { auctionId: 'auc-s1' },
      createdAt: '2026-12-13T10:00:00.000Z',
    };

    it('returns missing_config when SMTP_HOST or EMAIL_FROM is empty', async () => {
      process.env.EMAIL_PROVIDER = 'smtp';
      await expect(
        emailService.sendNotificationEmail(recipient, notification),
      ).resolves.toEqual({ sent: false, skippedReason: 'missing_config' });
      expect(createTransportMock).not.toHaveBeenCalled();
    });

    it('configures Gmail SMTP with TLS and auth, and reuses cached transporter', async () => {
      process.env.EMAIL_PROVIDER = 'smtp';
      process.env.EMAIL_FROM = 'seller@gmail.com';
      process.env.SMTP_HOST = 'smtp.gmail.com';
      process.env.SMTP_PORT = '465';
      process.env.SMTP_SECURE = 'true';
      process.env.SMTP_USER = 'seller@gmail.com';
      process.env.SMTP_PASS = 'app-password-123';

      await emailService.sendNotificationEmail(recipient, notification);
      await emailService.sendNotificationEmail(recipient, notification);

      expect(createTransportMock).toHaveBeenCalledTimes(1);
      expect(createTransportMock).toHaveBeenCalledWith(
        expect.objectContaining({
          host: 'smtp.gmail.com',
          port: 465,
          secure: true,
          auth: {
            user: 'seller@gmail.com',
            pass: 'app-password-123',
          },
        }),
      );
      expect(sendMailMock).toHaveBeenCalledTimes(2);
    });

    it('configures Mailpit without auth and recreates transporter when config changes', async () => {
      process.env.EMAIL_PROVIDER = 'smtp';
      process.env.EMAIL_FROM = 'noreply@auction.local';
      process.env.SMTP_HOST = 'mailpit';
      process.env.SMTP_PORT = '1025';
      process.env.SMTP_SECURE = 'false';

      await emailService.sendNotificationEmail(recipient, notification);

      expect(createTransportMock).toHaveBeenCalledTimes(1);
      const firstOpts = createTransportMock.mock.calls[0][0] as Record<
        string,
        unknown
      >;
      expect(firstOpts.host).toBe('mailpit');
      expect(firstOpts.port).toBe(1025);
      expect(firstOpts.secure).toBe(false);
      expect(firstOpts.auth).toBeUndefined();

      process.env.SMTP_HOST = 'localhost';
      await emailService.sendNotificationEmail(recipient, notification);

      expect(closeMock).toHaveBeenCalledTimes(1);
      expect(createTransportMock).toHaveBeenCalledTimes(2);
    });

    it('closes cached transporter on onModuleDestroy and propagates SMTP error', async () => {
      process.env.EMAIL_PROVIDER = 'smtp';
      process.env.EMAIL_FROM = 'noreply@auction.local';
      process.env.SMTP_HOST = 'mailpit';
      process.env.SMTP_PORT = '1025';
      sendMailMock.mockRejectedValueOnce(new Error('ECONNREFUSED'));

      await expect(
        emailService.sendNotificationEmail(recipient, notification),
      ).rejects.toThrow('ECONNREFUSED');

      emailService.onModuleDestroy();
      expect(closeMock).toHaveBeenCalledTimes(1);
    });
  });
});
