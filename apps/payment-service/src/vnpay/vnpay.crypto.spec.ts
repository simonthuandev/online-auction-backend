import { afterEach, describe, expect, it } from 'vitest';
import {
  buildVnpaySignData,
  encodeVnpayValue,
  formatVnpayGmt7Date,
  getVnpayConfig,
  isVnpayConfigured,
  normalizeIpAddr,
  normalizeQueryParams,
  parseVnpayGmt7DateToUtc,
  sanitizeProviderResponse,
  signVnpayParams,
  toVnpayAmount,
  verifyVnpaySignature,
} from './vnpay.crypto.js';
import { VnpayGateway } from '../payment/vnpay.gateway.js';

describe('VNPay crypto & helpers', () => {
  const secret = 'VNPAY_TEST_HASH_SECRET_123456';
  const originalEnv = { ...process.env };

  afterEach(() => {
    process.env = { ...originalEnv };
  });

  it('sorts vnp_ keys lexicographically, omits hash fields and empty values, and encodes spaces as +', () => {
    expect(encodeVnpayValue('Thanh toan don hang 1')).toBe(
      'Thanh+toan+don+hang+1',
    );
    const signData = buildVnpaySignData({
      vnp_TxnRef: 'ref123',
      vnp_Amount: '10000000',
      vnp_OrderInfo: 'Thanh toan don hang 1',
      vnp_SecureHash: 'should-ignore',
      vnp_SecureHashType: 'HMACSHA512',
      vnp_Empty: '',
      non_vnp: 'ignored',
    });

    expect(signData).toBe(
      'vnp_Amount=10000000&vnp_OrderInfo=Thanh+toan+don+hang+1&vnp_TxnRef=ref123',
    );
  });

  it('signs and verifies HMAC-SHA512 checksum in constant time and rejects tampered/malformed hashes', () => {
    const params: Record<string, string> = {
      vnp_Amount: '25000000',
      vnp_ResponseCode: '00',
      vnp_TxnRef: 'abc123',
    };
    const hash = signVnpayParams(params, secret);
    expect(hash).toMatch(/^[0-9a-f]{128}$/);

    expect(
      verifyVnpaySignature({ ...params, vnp_SecureHash: hash }, secret),
    ).toBe(true);
    expect(
      verifyVnpaySignature(
        { ...params, vnp_SecureHash: hash.toUpperCase() },
        secret,
      ),
    ).toBe(true);
    expect(
      verifyVnpaySignature(
        { ...params, vnp_Amount: '26000000', vnp_SecureHash: hash },
        secret,
      ),
    ).toBe(false);
    expect(
      verifyVnpaySignature({ ...params, vnp_SecureHash: 'short' }, secret),
    ).toBe(false);
    expect(
      verifyVnpaySignature({ ...params, vnp_SecureHash: 'not-hex!' }, secret),
    ).toBe(false);
    expect(verifyVnpaySignature(params, secret)).toBe(false);
  });

  it('converts whole VND amounts up to 16 digits to *100 using BigInt without precision loss', () => {
    expect(toVnpayAmount('100000')).toBe('10000000');
    expect(toVnpayAmount('9999999999999999')).toBe('999999999999999900');
    expect(() => toVnpayAmount('0')).toThrow();
    expect(() => toVnpayAmount('-500')).toThrow();
    expect(() => toVnpayAmount('100.50')).toThrow();
  });

  it('converts between UTC Date and VNPay GMT+7 YYYYMMDDHHmmss cleanly across midnight boundaries', () => {
    const utcLate = new Date('2026-11-11T18:30:45.000Z');
    const gmt7Str = formatVnpayGmt7Date(utcLate);
    expect(gmt7Str).toBe('20261112013045');

    const parsedBack = parseVnpayGmt7DateToUtc(gmt7Str);
    expect(parsedBack?.toISOString()).toBe('2026-11-11T18:30:45.000Z');

    expect(parseVnpayGmt7DateToUtc('20261301120000')).toBeNull();
    expect(parseVnpayGmt7DateToUtc('20260230120000')).toBeNull();
    expect(parseVnpayGmt7DateToUtc('bad-date')).toBeNull();
  });

  it('normalizes query parameters, client IP, and strips hash fields when sanitizing providerResponse', () => {
    const normalized = normalizeQueryParams({
      vnp_TxnRef: 'ref1',
      vnp_Amount: ['10000000', 'ignored'],
      vnp_SecureHash: 'deadbeef',
      vnp_SecureHashType: 'SHA512',
      ignored: 123,
    });
    expect(normalized).toEqual({
      vnp_TxnRef: 'ref1',
      vnp_Amount: '10000000',
      vnp_SecureHash: 'deadbeef',
      vnp_SecureHashType: 'SHA512',
    });

    expect(sanitizeProviderResponse(normalized)).toEqual({
      vnp_TxnRef: 'ref1',
      vnp_Amount: '10000000',
    });

    expect(normalizeIpAddr('::ffff:10.0.0.5')).toBe('10.0.0.5');
    expect(normalizeIpAddr('203.0.113.10, 10.0.0.1')).toBe('203.0.113.10');
    expect(normalizeIpAddr('::1')).toBe('127.0.0.1');
    expect(normalizeIpAddr(undefined)).toBe('127.0.0.1');
  });

  it('checks all four VNPay env vars including VNPAY_RETURN_URL and builds verifiable URL', () => {
    const gateway = new VnpayGateway();
    delete process.env.VNPAY_TMN_CODE;
    delete process.env.VNPAY_HASH_SECRET;
    delete process.env.VNPAY_PAY_URL;
    delete process.env.VNPAY_URL;
    delete process.env.VNPAY_RETURN_URL;
    expect(gateway.isConfigured()).toBe(false);

    process.env.VNPAY_TMN_CODE = 'TESTCODE';
    process.env.VNPAY_HASH_SECRET = secret;
    process.env.VNPAY_PAY_URL = 'https://sandbox.vnpayment.vn/paymentv2/vpcpay.html';
    expect(gateway.isConfigured()).toBe(false); // Missing VNPAY_RETURN_URL

    process.env.VNPAY_RETURN_URL = 'http://localhost:8080/api/payments/vnpay/return';
    expect(isVnpayConfigured()).toBe(true);
    expect(getVnpayConfig().tmnCode).toBe('TESTCODE');

    const createdAt = new Date('2026-11-11T10:00:00.000Z');
    const expiresAt = new Date('2026-11-11T10:15:00.000Z');
    const url = gateway.buildPaymentUrl({
      id: 'att-1',
      orderId: 'ord-1',
      amount: '500000',
      providerReference: 'ref001',
      createdAt,
      expiresAt,
      ipAddr: '::ffff:192.168.1.10',
    });

    const parsed = new URL(url);
    expect(parsed.origin + parsed.pathname).toBe(
      'https://sandbox.vnpayment.vn/paymentv2/vpcpay.html',
    );
    expect(parsed.searchParams.get('vnp_Amount')).toBe('50000000');
    expect(parsed.searchParams.get('vnp_CreateDate')).toBe('20261111170000');
    expect(parsed.searchParams.get('vnp_ExpireDate')).toBe('20261111171500');
    expect(parsed.searchParams.get('vnp_IpAddr')).toBe('192.168.1.10');

    const queryRecord: Record<string, string> = {};
    parsed.searchParams.forEach((v, k) => {
      queryRecord[k] = v;
    });
    expect(verifyVnpaySignature(queryRecord, secret)).toBe(true);
  });
});
