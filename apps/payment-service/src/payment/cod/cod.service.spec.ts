import { describe, it, expect, vi, beforeEach } from 'vitest';
import { randomUUID } from 'node:crypto';
import {
    BadRequestException,
    ForbiddenException,
    NotFoundException,
    ConflictException,
} from '@nestjs/common';
import { CodService } from './cod.service.js';

describe('CodService', () => {
    let service: CodService;
    let mockDb: any;

    const paymentId = randomUUID();
    const orderId = randomUUID();
    const userId = randomUUID();
    const attemptId = randomUUID();
    const providerRef = randomUUID().replaceAll('-', '');

    const mockAdmin = { sub: randomUUID(), role: 'ADMIN' } as any;
    const mockUser = { sub: randomUUID(), role: 'USER' } as any;

    beforeEach(() => {
        mockDb = {
            transaction: vi.fn(async (cb: any) => {
                const mockTx = {
                    execute: vi.fn(),
                    query: vi.fn(),
                };
                return cb(mockTx);
            }),
        };

        service = new CodService(mockDb);
    });

    it('throws ForbiddenException (403) when user is not ADMIN', async () => {
        await expect(
            service.confirmCodPayment(paymentId, mockUser),
        ).rejects.toBeInstanceOf(ForbiddenException);

        expect(mockDb.transaction).not.toHaveBeenCalled();
    });

    it('throws NotFoundException (404) when payment does not exist', async () => {
        mockDb.transaction = vi.fn(async (cb: any) => {
            const mockTx = {
                query: vi.fn().mockResolvedValueOnce([]), // Payment không tồn tại
                execute: vi.fn(),
            };
            return cb(mockTx);
        });

        await expect(
            service.confirmCodPayment(paymentId, mockAdmin),
        ).rejects.toBeInstanceOf(NotFoundException);
    });

    it('returns 200 with same result when payment was already SUCCESS by COD (idempotent)', async () => {
        mockDb.transaction = vi.fn(async (cb: any) => {
            const mockTx = {
                query: vi.fn()
                    .mockResolvedValueOnce([
                        { id: paymentId, orderId, userId, amount: '350000', currency: 'VND', status: 'SUCCESS' },
                    ])
                    .mockResolvedValueOnce([{ id: attemptId }]), // Có attempt COD SUCCESS
                execute: vi.fn(),
            };
            return cb(mockTx);
        });

        const result = await service.confirmCodPayment(paymentId, mockAdmin);

        expect(result.id).toBe(paymentId);
        expect(result.status).toBe('SUCCESS');
        expect(result.amount).toBe('350000');
        expect(result.paymentMethod).toBe('COD');
        expect(result.expiresAt).toBeNull();
    });

    it('throws ConflictException (409) when no pending COD attempt exists', async () => {
        mockDb.transaction = vi.fn(async (cb: any) => {
            const mockTx = {
                query: vi.fn()
                    .mockResolvedValueOnce([
                        { id: paymentId, orderId, userId, amount: '350000', currency: 'VND', status: 'PENDING' },
                    ])
                    .mockResolvedValueOnce([]), // Không có attempt COD PENDING
                execute: vi.fn(),
            };
            return cb(mockTx);
        });

        await expect(
            service.confirmCodPayment(paymentId, mockAdmin),
        ).rejects.toBeInstanceOf(ConflictException);
    });

    it('throws ConflictException (409) and commits EXPIRED update when attempt is expired', async () => {
        const expiredDate = new Date(Date.now() - 1000); // Đã hết hạn 1s trước
        let executedSql = '';
        let txCommitted = false;

        mockDb.transaction = vi.fn(async (cb: any) => {
            const mockTx = {
                query: vi.fn()
                    .mockResolvedValueOnce([
                        { id: paymentId, orderId, userId, amount: '350000', currency: 'VND', status: 'PENDING' },
                    ])
                    .mockResolvedValueOnce([
                        {
                            id: attemptId,
                            paymentId,
                            paymentMethod: 'COD',
                            providerReference: providerRef,
                            status: 'PENDING',
                            expiresAt: expiredDate,
                            dbNow: new Date(),
                        },
                    ]),
                execute: vi.fn().mockImplementation(async (sql) => {
                    executedSql = sql;
                }),
            };
            const txRes = await cb(mockTx);
            txCommitted = true;
            return txRes;
        });

        await expect(
            service.confirmCodPayment(paymentId, mockAdmin),
        ).rejects.toBeInstanceOf(ConflictException);

        expect(txCommitted).toBe(true);
        expect(executedSql).toContain('UPDATE "PaymentAttempt" SET status = \'EXPIRED\'');
    });

    it('confirms COD payment successfully: updates SUCCESS and enqueues payment.succeeded', async () => {
        const validDate = new Date(Date.now() + 60 * 60 * 1000); // Còn hạn 1 tiếng
        const executedSqls: string[] = [];

        mockDb.transaction = vi.fn(async (cb: any) => {
            const mockTx = {
                query: vi.fn()
                    .mockResolvedValueOnce([
                        { id: paymentId, orderId, userId, amount: '350000', currency: 'VND', status: 'PENDING' },
                    ])
                    .mockResolvedValueOnce([
                        {
                            id: attemptId,
                            paymentId,
                            paymentMethod: 'COD',
                            providerReference: providerRef,
                            status: 'PENDING',
                            expiresAt: validDate,
                        },
                    ]),
                execute: vi.fn().mockImplementation(async (sql) => {
                    executedSqls.push(sql);
                }),
            };
            return cb(mockTx);
        });

        const result = await service.confirmCodPayment(paymentId, mockAdmin, randomUUID());

        expect(result.id).toBe(paymentId);
        expect(result.status).toBe('SUCCESS');
        expect(result.amount).toBe('350000');
        expect(result.paymentUrl).toBeNull();
        expect(result.paymentMethod).toBe('COD');
        expect(result.expiresAt).toBeNull();

        // Kiểm tra đã execute cập nhật attempt, payment và chèn OutboxEvent
        expect(executedSqls.some((s) => s.includes('UPDATE "PaymentAttempt"'))).toBe(true);
        expect(executedSqls.some((s) => s.includes('UPDATE "Payment"'))).toBe(true);
        expect(executedSqls.some((s) => s.includes('INSERT INTO "OutboxEvent"'))).toBe(true);
    });

    describe('listCodPayments', () => {
        it('throws ForbiddenException (403) when user is not ADMIN', async () => {
            await expect(
                service.listCodPayments({ page: 1, pageSize: 20 }, mockUser),
            ).rejects.toBeInstanceOf(ForbiddenException);
        });

        it('throws BadRequestException (400) when status filter is invalid', async () => {
            await expect(
                service.listCodPayments({ status: 'UNKNOWN' }, mockAdmin),
            ).rejects.toBeInstanceOf(BadRequestException);
        });

        it('lazy-expires overdue COD attempts and returns paginated formatted COD items', async () => {
            mockDb.execute = vi.fn().mockResolvedValue(undefined);
            mockDb.query = vi
                .fn()
                .mockResolvedValueOnce([
                    {
                        id: paymentId,
                        orderId,
                        userId,
                        amount: '1500000.00',
                        currency: 'VND',
                        status: 'PENDING',
                        expiresAt: '2026-12-25T10:00:00.000Z',
                        paidAt: null,
                        createdAt: '2026-12-18T10:00:00.000Z',
                    },
                ])
                .mockResolvedValueOnce([{ total: 1 }]);

            const result = await service.listCodPayments(
                { page: '2', pageSize: '15', status: 'PENDING', search: orderId.slice(0, 8) },
                mockAdmin,
            );

            expect(mockDb.execute).toHaveBeenCalledTimes(1);
            expect(mockDb.execute.mock.calls[0][0]).toContain('UPDATE "PaymentAttempt"');
            expect(mockDb.query).toHaveBeenCalledTimes(2);
            expect(result).toEqual({
                items: [
                    {
                        id: paymentId,
                        orderId,
                        userId,
                        amount: '1500000',
                        currency: 'VND',
                        status: 'PENDING',
                        paymentMethod: 'COD',
                        expiresAt: '2026-12-25T10:00:00.000Z',
                        paidAt: null,
                        createdAt: '2026-12-18T10:00:00.000Z',
                    },
                ],
                page: 2,
                pageSize: 15,
                total: 1,
            });
        });
    });

    describe('confirmCodPaymentByOrderId', () => {
        it('throws NotFoundException when order has no payment', async () => {
            mockDb.query = vi.fn().mockResolvedValueOnce([]);
            await expect(
                service.confirmCodPaymentByOrderId(orderId, randomUUID()),
            ).rejects.toBeInstanceOf(NotFoundException);
        });

        it('delegates to confirmCodPayment with resolved paymentId', async () => {
            mockDb.query = vi.fn().mockResolvedValueOnce([{ id: paymentId }]);
            const spy = vi.spyOn(service, 'confirmCodPayment').mockResolvedValueOnce({
                id: paymentId,
                orderId,
                userId,
                amount: '350000',
                currency: 'VND',
                status: 'SUCCESS',
                paymentUrl: null,
                paymentMethod: 'COD',
                expiresAt: null,
            });

            const corrId = randomUUID();
            const res = await service.confirmCodPaymentByOrderId(orderId, corrId);
            expect(spy).toHaveBeenCalledWith(
                paymentId,
                expect.objectContaining({ sub: 'internal', role: 'ADMIN', type: 'access' }),
                corrId,
            );
            expect(res.status).toBe('SUCCESS');
        });
    });
});
