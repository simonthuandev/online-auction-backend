import { Injectable, HttpException, HttpStatus } from '@nestjs/common';
import {
  buildVnpaySignData,
  formatVnpayGmt7Date,
  getVnpayConfig,
  isVnpayConfigured,
  normalizeIpAddr,
  signVnpayParams,
  toVnpayAmount,
} from '../vnpay/vnpay.crypto.js';

export interface VnpayAttemptInput {
  id: string;
  orderId: string;
  amount: string | number;
  providerReference: string;
  createdAt?: Date;
  expiresAt: Date;
  ipAddr?: string;
}

@Injectable()
export class VnpayGateway {
  /**
   * Check whether all required VNPay env vars are configured.
   */
  isConfigured(): boolean {
    return isVnpayConfigured();
  }

  /**
   * Build HMAC-SHA512 signed VNPay v2.1.0 payment redirect URL.
   * Throws 501 before DB write when VNPay env configuration is incomplete.
   */
  buildPaymentUrl(attempt: VnpayAttemptInput): string {
    const config = getVnpayConfig();
    if (!this.isConfigured()) {
      throw new HttpException(
        'FEATURE_NOT_IMPLEMENTED',
        HttpStatus.NOT_IMPLEMENTED,
      );
    }

    const wholeAmount = String(attempt.amount).split('.')[0];
    const createdAt = attempt.createdAt ?? new Date();
    const params: Record<string, string> = {
      vnp_Version: '2.1.0',
      vnp_Command: 'pay',
      vnp_TmnCode: config.tmnCode,
      vnp_Amount: toVnpayAmount(wholeAmount),
      vnp_CurrCode: 'VND',
      vnp_TxnRef: attempt.providerReference,
      vnp_OrderInfo: `Thanh toan don hang ${attempt.orderId}`,
      vnp_OrderType: 'other',
      vnp_Locale: 'vn',
      vnp_ReturnUrl: config.returnUrl,
      vnp_IpAddr: normalizeIpAddr(attempt.ipAddr),
      vnp_CreateDate: formatVnpayGmt7Date(createdAt),
      vnp_ExpireDate: formatVnpayGmt7Date(attempt.expiresAt),
    };

    const signData = buildVnpaySignData(params);
    const secureHash = signVnpayParams(params, config.hashSecret);
    const separator = config.payUrl.includes('?') ? '&' : '?';
    return `${config.payUrl}${separator}${signData}&vnp_SecureHash=${secureHash}`;
  }
}
