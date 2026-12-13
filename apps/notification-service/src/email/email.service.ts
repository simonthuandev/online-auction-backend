import { Injectable, Logger, OnModuleDestroy } from '@nestjs/common';
import { createTransport, type Transporter } from 'nodemailer';
import type { NotificationType } from '../notification/notification.dto.js';
import { renderNotificationEmail } from './email.templates.js';
import type {
  EmailProvider,
  EmailRecipient,
  NotificationEmailPayload,
  RenderedEmail,
  SendEmailResult,
} from './email.types.js';

interface SmtpCacheEntry {
  host: string;
  port: number;
  secure: boolean;
  user: string;
  pass: string;
  transporter: Transporter;
}

@Injectable()
export class EmailService implements OnModuleDestroy {
  private readonly logger = new Logger(EmailService.name);
  private warnedUnknownProvider: string | null = null;
  private transporterCache: SmtpCacheEntry | null = null;

  onModuleDestroy(): void {
    if (
      this.transporterCache &&
      typeof this.transporterCache.transporter.close === 'function'
    ) {
      this.transporterCache.transporter.close();
    }
    this.transporterCache = null;
  }

  getProvider(): EmailProvider {
    const raw = (process.env.EMAIL_PROVIDER || '').trim().toLowerCase();
    if (!raw || raw === 'disabled') {
      return 'disabled';
    }
    if (raw === 'resend' || raw === 'smtp') {
      return raw;
    }
    if (this.warnedUnknownProvider !== raw) {
      this.warnedUnknownProvider = raw;
      this.logger.warn(
        `Unknown EMAIL_PROVIDER "${raw}"; falling back to disabled`,
      );
    }
    return 'disabled';
  }

  isEnabled(): boolean {
    return this.getProvider() !== 'disabled';
  }

  shouldSendForType(type: NotificationType): boolean {
    if (type === 'OUTBID') {
      return process.env.EMAIL_NOTIFY_OUTBID === 'true';
    }
    return true;
  }

  isTestDomain(email: string): boolean {
    const atIndex = email.lastIndexOf('@');
    if (atIndex === -1) {
      return false;
    }
    const domain = email
      .slice(atIndex + 1)
      .trim()
      .toLowerCase();
    return domain === 'test' || domain.endsWith('.test');
  }

  async sendNotificationEmail(
    recipient: EmailRecipient,
    notification: NotificationEmailPayload,
  ): Promise<SendEmailResult> {
    const provider = this.getProvider();
    if (provider === 'disabled') {
      return { sent: false, skippedReason: 'provider_disabled' };
    }

    if (!this.shouldSendForType(notification.type)) {
      return { sent: false, skippedReason: 'outbid_disabled' };
    }

    if (
      this.isTestDomain(recipient.email) &&
      process.env.EMAIL_ALLOW_TEST_DOMAINS !== 'true'
    ) {
      this.logger.debug(
        `Skipping email (${notification.type}) for .test recipient domain`,
      );
      return { sent: false, skippedReason: 'test_domain_skipped' };
    }

    const from = (process.env.EMAIL_FROM || '').trim();
    const rendered = renderNotificationEmail(recipient, notification);

    if (provider === 'resend') {
      const apiKey = (process.env.RESEND_API_KEY || '').trim();
      if (!apiKey || !from) {
        this.logger.warn(
          'Resend email provider is enabled but RESEND_API_KEY or EMAIL_FROM is missing',
        );
        return { sent: false, skippedReason: 'missing_config' };
      }
      await this.sendViaResend(apiKey, from, recipient.email, rendered);
      return { sent: true };
    }

    const host = (process.env.SMTP_HOST || '').trim();
    if (!host || !from) {
      this.logger.warn(
        'SMTP email provider is enabled but SMTP_HOST or EMAIL_FROM is missing',
      );
      return { sent: false, skippedReason: 'missing_config' };
    }
    await this.sendViaSmtp(host, from, recipient.email, rendered);
    return { sent: true };
  }

  private async sendViaResend(
    apiKey: string,
    from: string,
    to: string,
    rendered: RenderedEmail,
  ): Promise<void> {
    const response = await fetch('https://api.resend.com/emails', {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        from,
        to: [to],
        subject: rendered.subject,
        html: rendered.html,
        text: rendered.text,
      }),
      signal: AbortSignal.timeout(5000),
    });

    if (!response.ok) {
      const detail = await response.text().catch(() => '');
      throw new Error(
        `Resend API error ${response.status}${detail ? `: ${detail.slice(0, 200)}` : ''}`,
      );
    }
  }

  private async sendViaSmtp(
    host: string,
    from: string,
    to: string,
    rendered: RenderedEmail,
  ): Promise<void> {
    const rawPort = (process.env.SMTP_PORT || '').trim();
    const parsedPort = rawPort ? Number.parseInt(rawPort, 10) : 587;
    const port =
      Number.isInteger(parsedPort) && parsedPort > 0 ? parsedPort : 587;
    const secure = process.env.SMTP_SECURE === 'true';
    const user = (process.env.SMTP_USER || '').trim();
    const pass = process.env.SMTP_PASS || '';

    const transporter = this.getOrCreateTransporter(
      host,
      port,
      secure,
      user,
      pass,
    );

    await transporter.sendMail({
      from,
      to,
      subject: rendered.subject,
      html: rendered.html,
      text: rendered.text,
    });
  }

  private getOrCreateTransporter(
    host: string,
    port: number,
    secure: boolean,
    user: string,
    pass: string,
  ): Transporter {
    const cached = this.transporterCache;
    if (
      cached &&
      cached.host === host &&
      cached.port === port &&
      cached.secure === secure &&
      cached.user === user &&
      cached.pass === pass
    ) {
      return cached.transporter;
    }

    if (cached && typeof cached.transporter.close === 'function') {
      cached.transporter.close();
    }

    const transporter = createTransport({
      host,
      port,
      secure,
      connectionTimeout: 5000,
      greetingTimeout: 5000,
      socketTimeout: 5000,
      ...(user ? { auth: { user, pass } } : {}),
    });

    this.transporterCache = {
      host,
      port,
      secure,
      user,
      pass,
      transporter,
    };

    return transporter;
  }
}
