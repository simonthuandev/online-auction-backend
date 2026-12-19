import type { NotificationType } from '../notification/notification.dto.js';

export type EmailProvider = 'disabled' | 'resend' | 'smtp';

export interface EmailRecipient {
  email: string;
  name: string;
}

export interface NotificationEmailPayload {
  id: string;
  type: NotificationType;
  title: string;
  message: string;
  metadata: Record<string, unknown>;
  createdAt: string;
}

export interface RenderedEmail {
  subject: string;
  html: string;
  text: string;
}

export interface SendEmailResult {
  sent: boolean;
  skippedReason?:
    | 'provider_disabled'
    | 'outbid_disabled'
    | 'test_domain_skipped'
    | 'missing_config';
}
