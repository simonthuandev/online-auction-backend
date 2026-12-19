import { createHmac, timingSafeEqual } from 'node:crypto';

export interface VnpayConfig {
  tmnCode: string;
  hashSecret: string;
  payUrl: string;
  returnUrl: string;
}

const GMT7_OFFSET_MS = 7 * 60 * 60 * 1000;

export function getVnpayConfig(
  env: Record<string, string | undefined> = process.env,
): VnpayConfig {
  return {
    tmnCode: (env.VNPAY_TMN_CODE || '').trim(),
    hashSecret: (env.VNPAY_HASH_SECRET || '').trim(),
    payUrl: (env.VNPAY_PAY_URL || env.VNPAY_URL || '').trim(),
    returnUrl: (env.VNPAY_RETURN_URL || '').trim(),
  };
}

export function isVnpayConfigured(
  env: Record<string, string | undefined> = process.env,
): boolean {
  const config = getVnpayConfig(env);
  return Boolean(
    config.tmnCode &&
      config.hashSecret &&
      config.payUrl &&
      config.returnUrl,
  );
}

/**
 * Encode value following VNPay v2.1.0 form-urlencoded convention (space -> '+').
 */
export function encodeVnpayValue(value: string): string {
  return encodeURIComponent(value).replace(/%20/g, '+');
}

/**
 * Build canonical sign data from sorted `vnp_*` parameters (excluding hash fields).
 */
export function buildVnpaySignData(params: Record<string, string>): string {
  const keys = Object.keys(params)
    .filter(
      (key) =>
        key.startsWith('vnp_') &&
        key !== 'vnp_SecureHash' &&
        key !== 'vnp_SecureHashType' &&
        params[key] !== undefined &&
        params[key] !== '',
    )
    .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));

  return keys
    .map((key) => `${key}=${encodeVnpayValue(params[key])}`)
    .join('&');
}

export function signVnpayParams(
  params: Record<string, string>,
  hashSecret: string,
): string {
  const signData = buildVnpaySignData(params);
  return createHmac('sha512', hashSecret)
    .update(Buffer.from(signData, 'utf8'))
    .digest('hex');
}

/**
 * Constant-time HMAC-SHA512 signature verification for VNPay callbacks.
 */
export function verifyVnpaySignature(
  params: Record<string, string>,
  hashSecret: string,
): boolean {
  const receivedHash = params.vnp_SecureHash;
  if (!receivedHash || !/^[0-9a-f]+$/i.test(receivedHash) || !hashSecret) {
    return false;
  }

  const expectedHash = signVnpayParams(params, hashSecret);
  const receivedBuf = Buffer.from(receivedHash.toLowerCase(), 'utf8');
  const expectedBuf = Buffer.from(expectedHash.toLowerCase(), 'utf8');
  if (receivedBuf.length !== expectedBuf.length) {
    return false;
  }
  return timingSafeEqual(receivedBuf, expectedBuf);
}

/**
 * Convert whole-VND integer string to VNPay amount (* 100) using BigInt.
 */
export function toVnpayAmount(wholeVndAmount: string): string {
  const trimmed = wholeVndAmount.trim();
  if (!/^[1-9][0-9]*$/.test(trimmed)) {
    throw new Error(`Invalid whole VND amount: ${wholeVndAmount}`);
  }
  return (BigInt(trimmed) * 100n).toString();
}

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

/**
 * Format a UTC Date into VNPay GMT+7 timestamp (YYYYMMDDHHmmss) independent of OS timezone.
 */
export function formatVnpayGmt7Date(utcDate: Date): string {
  const gmt7 = new Date(utcDate.getTime() + GMT7_OFFSET_MS);
  const year = gmt7.getUTCFullYear();
  const month = pad2(gmt7.getUTCMonth() + 1);
  const day = pad2(gmt7.getUTCDate());
  const hours = pad2(gmt7.getUTCHours());
  const minutes = pad2(gmt7.getUTCMinutes());
  const seconds = pad2(gmt7.getUTCSeconds());
  return `${year}${month}${day}${hours}${minutes}${seconds}`;
}

/**
 * Parse VNPay GMT+7 timestamp (YYYYMMDDHHmmss) to a UTC Date, returning null if invalid.
 */
export function parseVnpayGmt7DateToUtc(vnpPayDate: string): Date | null {
  const match = /^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$/.exec(
    vnpPayDate.trim(),
  );
  if (!match) {
    return null;
  }

  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hours = Number(match[4]);
  const minutes = Number(match[5]);
  const seconds = Number(match[6]);

  const gmt7Ms = Date.UTC(year, month - 1, day, hours, minutes, seconds);
  const check = new Date(gmt7Ms);
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() !== month - 1 ||
    check.getUTCDate() !== day ||
    check.getUTCHours() !== hours ||
    check.getUTCMinutes() !== minutes ||
    check.getUTCSeconds() !== seconds
  ) {
    return null;
  }

  return new Date(gmt7Ms - GMT7_OFFSET_MS);
}

export function normalizeQueryParams(
  rawQuery: Record<string, unknown> | undefined,
): Record<string, string> {
  if (!rawQuery) {
    return {};
  }
  const normalized: Record<string, string> = {};
  for (const [key, value] of Object.entries(rawQuery)) {
    if (typeof value === 'string') {
      normalized[key] = value;
    } else if (Array.isArray(value) && typeof value[0] === 'string') {
      normalized[key] = value[0];
    }
  }
  return normalized;
}

/**
 * Strip cryptographic signature fields before persisting providerResponse JSON.
 */
export function sanitizeProviderResponse(
  params: Record<string, string>,
): Record<string, string> {
  const sanitized: Record<string, string> = {};
  for (const [key, value] of Object.entries(params)) {
    if (
      key.startsWith('vnp_') &&
      key !== 'vnp_SecureHash' &&
      key !== 'vnp_SecureHashType'
    ) {
      sanitized[key] = value;
    }
  }
  return sanitized;
}

export function normalizeIpAddr(rawIp?: string): string {
  if (!rawIp) {
    return '127.0.0.1';
  }
  const first = rawIp.split(',')[0]?.trim() || '';
  if (!first || first === '::1') {
    return '127.0.0.1';
  }
  if (first.startsWith('::ffff:')) {
    return first.slice('::ffff:'.length);
  }
  return first.slice(0, 45);
}
