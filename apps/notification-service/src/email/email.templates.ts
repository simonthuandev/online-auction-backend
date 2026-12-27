import type {
  EmailRecipient,
  NotificationEmailPayload,
  RenderedEmail,
} from './email.types.js';

interface EmailDetailRow {
  label: string;
  value: string;
}

export function escapeHtml(value: string): string {
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function readStringField(
  metadata: Record<string, unknown>,
  key: string,
): string | undefined {
  const value = metadata[key];
  if (typeof value !== 'string') {
    return undefined;
  }
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : undefined;
}

function formatMoney(amount: string, currency?: string): string {
  const normalizedCurrency = currency || 'VND';
  const formatted = /^\d+$/.test(amount)
    ? amount.replace(/\B(?=(\d{3})+(?!\d))/g, '.')
    : amount;
  return `${formatted} ${normalizedCurrency}`;
}

function formatPaymentMethod(method: string): string {
  if (method === 'COD') {
    return 'COD (Tiền mặt khi nhận hàng)';
  }
  if (method === 'CARD') {
    return 'Thẻ đã lưu';
  }
  return method;
}

function buildSubjectAndDetails(notification: NotificationEmailPayload): {
  subject: string;
  details: EmailDetailRow[];
} {
  const metadata = notification.metadata || {};

  switch (notification.type) {
    case 'AUCTION_WON': {
      const details: EmailDetailRow[] = [];
      const auctionId = readStringField(metadata, 'auctionId');
      const finalPrice = readStringField(metadata, 'finalPrice');
      const currency = readStringField(metadata, 'currency');
      if (auctionId) {
        details.push({ label: 'Mã phiên đấu giá', value: auctionId });
      }
      if (finalPrice) {
        details.push({
          label: 'Giá thắng cuộc',
          value: formatMoney(finalPrice, currency),
        });
      }
      return {
        subject: '[Online Auction] Chúc mừng! Bạn đã thắng phiên đấu giá',
        details,
      };
    }

    case 'AUCTION_ENDED': {
      const details: EmailDetailRow[] = [];
      const auctionId = readStringField(metadata, 'auctionId');
      const finalPrice = readStringField(metadata, 'finalPrice');
      const currency = readStringField(metadata, 'currency');
      if (auctionId) {
        details.push({ label: 'Mã phiên đấu giá', value: auctionId });
      }
      if (finalPrice) {
        details.push({
          label: 'Giá chốt',
          value: formatMoney(finalPrice, currency),
        });
      }
      return {
        subject: '[Online Auction] Phiên đấu giá của bạn đã kết thúc',
        details,
      };
    }

    case 'PAYMENT_SUCCESS': {
      const details: EmailDetailRow[] = [];
      const orderId = readStringField(metadata, 'orderId');
      const paymentId = readStringField(metadata, 'paymentId');
      const paymentMethod = readStringField(metadata, 'paymentMethod');
      if (orderId) {
        details.push({ label: 'Mã đơn hàng', value: orderId });
      }
      if (paymentId) {
        details.push({ label: 'Mã thanh toán', value: paymentId });
      }
      if (paymentMethod) {
        details.push({
          label: 'Phương thức thanh toán',
          value: formatPaymentMethod(paymentMethod),
        });
      }
      return {
        subject: '[Online Auction] Xác nhận thanh toán thành công',
        details,
      };
    }

    case 'OUTBID': {
      const details: EmailDetailRow[] = [];
      const auctionId = readStringField(metadata, 'auctionId');
      const currentPrice = readStringField(metadata, 'currentPrice');
      const currency = readStringField(metadata, 'currency');
      if (auctionId) {
        details.push({ label: 'Mã phiên đấu giá', value: auctionId });
      }
      if (currentPrice) {
        details.push({
          label: 'Giá hiện tại',
          value: formatMoney(currentPrice, currency),
        });
      }
      return {
        subject: '[Online Auction] Bạn đã bị vượt giá trong phiên đấu giá',
        details,
      };
    }

    case 'FRAUD_ALERT': {
      const details: EmailDetailRow[] = [];
      const caseId = readStringField(metadata, 'caseId');
      if (caseId) {
        details.push({ label: 'Mã hồ sơ (Case ID)', value: caseId });
      }
      return {
        subject: '[Online Auction] Cảnh báo gian lận mới cần duyệt',
        details,
      };
    }

    case 'ORDER_COMPLETED': {
      const details: EmailDetailRow[] = [];
      const orderId = readStringField(metadata, 'orderId');
      const paymentMethod = readStringField(metadata, 'paymentMethod');
      if (orderId) {
        details.push({ label: 'Mã đơn hàng', value: orderId });
      }
      if (paymentMethod) {
        details.push({
          label: 'Phương thức thanh toán',
          value: formatPaymentMethod(paymentMethod),
        });
      }
      return {
        subject: '[Online Auction] Đơn hàng đã giao thành công & hoàn tất',
        details,
      };
    }

    case 'SELLER_APPLICATION_UPDATE': {
      const details: EmailDetailRow[] = [];
      const shopName = readStringField(metadata, 'shopName');
      const status = readStringField(metadata, 'status');
      const rejectionReason = readStringField(metadata, 'rejectionReason');
      if (shopName) {
        details.push({ label: 'Tên cửa hàng', value: shopName });
      }
      if (status) {
        details.push({ label: 'Trạng thái hồ sơ', value: status });
      }
      if (rejectionReason) {
        details.push({ label: 'Lý do từ chối', value: rejectionReason });
      }
      return {
        subject: '[Online Auction] Cập nhật hồ sơ đăng ký Người bán',
        details,
      };
    }

    case 'DEPOSIT_HELD': {
      const details: EmailDetailRow[] = [];
      const amount = readStringField(metadata, 'amount');
      const auctionId = readStringField(metadata, 'auctionId');
      if (auctionId) {
        details.push({ label: 'Mã phiên đấu giá', value: auctionId });
      }
      if (amount) {
        details.push({ label: 'Số tiền tạm giữ', value: formatMoney(amount) });
      }
      return {
        subject: '[Online Auction] Đã tạm giữ tiền đặt cọc',
        details,
      };
    }

    case 'DEPOSIT_REFUNDED': {
      const details: EmailDetailRow[] = [];
      const amount = readStringField(metadata, 'amount');
      const auctionId = readStringField(metadata, 'auctionId');
      if (auctionId) {
        details.push({ label: 'Mã phiên đấu giá', value: auctionId });
      }
      if (amount) {
        details.push({ label: 'Số tiền hoàn lại', value: formatMoney(amount) });
      }
      return {
        subject: '[Online Auction] Đã hoàn lại tiền đặt cọc',
        details,
      };
    }

    case 'DEPOSIT_FORFEITED': {
      const details: EmailDetailRow[] = [];
      const amount = readStringField(metadata, 'amount');
      const orderId = readStringField(metadata, 'orderId');
      const reason = readStringField(metadata, 'reason');
      if (orderId) {
        details.push({ label: 'Mã đơn hàng', value: orderId });
      }
      if (amount) {
        details.push({ label: 'Số tiền tịch thu', value: formatMoney(amount) });
      }
      if (reason) {
        details.push({ label: 'Lý do', value: reason });
      }
      return {
        subject: '[Online Auction] Thông báo tịch thu khoản đặt cọc',
        details,
      };
    }
  }
}

export function renderNotificationEmail(
  recipient: EmailRecipient,
  notification: NotificationEmailPayload,
): RenderedEmail {
  const recipientName = recipient.name.trim() || 'Quý khách';
  const { subject, details } = buildSubjectAndDetails(notification);

  const safeName = escapeHtml(recipientName);
  const safeTitle = escapeHtml(notification.title);
  const safeMessage = escapeHtml(notification.message);
  const safeCreatedAt = escapeHtml(notification.createdAt);

  const detailRowsHtml = details
    .map(
      (row) =>
        `<tr><td style="padding:8px 12px;color:#475569;font-size:14px;border-bottom:1px solid #e2e8f0;">${escapeHtml(row.label)}</td><td style="padding:8px 12px;color:#0f172a;font-size:14px;font-weight:600;border-bottom:1px solid #e2e8f0;text-align:right;">${escapeHtml(row.value)}</td></tr>`,
    )
    .join('');

  const detailsBlockHtml =
    details.length > 0
      ? `<table role="presentation" style="width:100%;border-collapse:collapse;margin:16px 0;background-color:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;">${detailRowsHtml}</table>`
      : '';

  const html = `<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>${escapeHtml(subject)}</title>
</head>
<body style="margin:0;padding:24px;background-color:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#0f172a;">
  <table role="presentation" style="max-width:600px;width:100%;margin:0 auto;background-color:#ffffff;border-radius:8px;overflow:hidden;border:1px solid #e2e8f0;">
    <tr>
      <td style="background-color:#0f172a;padding:20px 24px;color:#ffffff;font-size:18px;font-weight:700;">
        Online Auction
      </td>
    </tr>
    <tr>
      <td style="padding:24px;">
        <p style="margin:0 0 12px;font-size:15px;line-height:1.5;">Xin chào <strong>${safeName}</strong>,</p>
        <h2 style="margin:0 0 12px;font-size:20px;line-height:1.35;color:#0f172a;">${safeTitle}</h2>
        <p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:#334155;">${safeMessage}</p>
        ${detailsBlockHtml}
        <p style="margin:16px 0 0;font-size:12px;color:#64748b;">Thời gian ghi nhận (UTC): ${safeCreatedAt}</p>
      </td>
    </tr>
    <tr>
      <td style="padding:16px 24px;background-color:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;line-height:1.5;">
        Email này được gửi tự động từ hệ thống Online Auction. Vui lòng không trả lời trực tiếp email này.
      </td>
    </tr>
  </table>
</body>
</html>`;

  const detailLinesText = details.map((row) => `- ${row.label}: ${row.value}`);
  const textParts = [
    `Xin chào ${recipientName},`,
    '',
    notification.title,
    notification.message,
    ...(detailLinesText.length > 0 ? ['', ...detailLinesText] : []),
    '',
    `Thời gian ghi nhận (UTC): ${notification.createdAt}`,
    'Email này được gửi tự động từ hệ thống Online Auction.',
  ];

  return {
    subject,
    html,
    text: textParts.join('\n'),
  };
}
