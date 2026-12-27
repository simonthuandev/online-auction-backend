import {
    Injectable,
    Inject,
    BadRequestException,
    NotFoundException,
    ConflictException,
    ForbiddenException,
} from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import {
    PLATFORM_DB,
    type Database,
    type Principal,
    type IntegrationEvent,
    enqueueEvent,
} from '@app/common';
import type { PaymentResponse } from '../payment.service.js';

interface PaymentRow {
    id: string;
    orderId: string;
    userId: string;
    amount: number | string;
    currency: string;
    status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
}

interface PaymentAttemptRow {
    id: string;
    paymentId: string;
    paymentMethod: 'COD' | 'VNPAY';
    providerReference: string;
    status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
    expiresAt: string | Date;
    dbNow?: string | Date;
}

export interface ListCodPaymentsQuery {
    page?: unknown;
    pageSize?: unknown;
    status?: unknown;
    search?: unknown;
}

export interface CodPaymentListItem {
    id: string;
    orderId: string;
    userId: string;
    amount: string;
    currency: 'VND';
    status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
    paymentMethod: 'COD';
    expiresAt: string | null;
    paidAt: string | null;
    createdAt: string;
}

export interface CodPaymentPageResponse {
    items: CodPaymentListItem[];
    page: number;
    pageSize: number;
    total: number;
}

interface CodPaymentListRow {
    id: string;
    orderId: string;
    userId: string;
    amount: string | number;
    currency: string;
    status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
    expiresAt: string | null;
    paidAt: string | null;
    createdAt: string;
}

const VALID_COD_STATUSES = ['PENDING', 'SUCCESS', 'FAILED', 'EXPIRED'] as const;

@Injectable()
export class CodService {
    constructor(@Inject(PLATFORM_DB) private readonly db: Database) { }

    /**
     * Danh sách giao dịch thanh toán COD dành cho Quản trị viên (ADMIN).
     * Tự động lazy-expire các attempt COD quá hạn trước khi lọc/trả danh sách.
     */
    async listCodPayments(
        query: ListCodPaymentsQuery,
        principal: Principal,
    ): Promise<CodPaymentPageResponse> {
        if (principal.role !== 'ADMIN') {
            throw new ForbiddenException('Forbidden: Only ADMIN can view COD payments');
        }

        const parsedPage = Number(query?.page);
        const page = Number.isFinite(parsedPage) && parsedPage >= 1 ? Math.floor(parsedPage) : 1;

        const parsedPageSize = Number(query?.pageSize);
        const pageSize =
            Number.isFinite(parsedPageSize) && parsedPageSize >= 1
                ? Math.min(100, Math.floor(parsedPageSize))
                : 20;

        let statusFilter: (typeof VALID_COD_STATUSES)[number] | undefined;
        if (
            query?.status !== undefined &&
            query?.status !== null &&
            query?.status !== ''
        ) {
            if (
                typeof query.status !== 'string' ||
                !VALID_COD_STATUSES.includes(
                    query.status as (typeof VALID_COD_STATUSES)[number],
                )
            ) {
                const desc =
                    typeof query.status === 'string' ? query.status : typeof query.status;
                throw new BadRequestException(
                    `Invalid COD status filter: ${desc}`,
                );
            }
            statusFilter = query.status as (typeof VALID_COD_STATUSES)[number];
        }

        const rawSearch =
            typeof query?.search === 'string' ? query.search.trim().slice(0, 100) : '';

        // Lazy-expire các yêu cầu COD đã quá hạn trước khi liệt kê
        await this.db.execute(
            'UPDATE "PaymentAttempt" SET status = \'EXPIRED\'::"PaymentStatus", "updatedAt" = timezone(\'UTC\', now()) WHERE "paymentMethod" = \'COD\'::"PaymentMethod" AND status = \'PENDING\'::"PaymentStatus" AND "expiresAt" <= timezone(\'UTC\', now())',
        );

        const conditions: string[] = [];
        const params: unknown[] = [];

        if (statusFilter) {
            params.push(statusFilter);
            conditions.push(`cv.status = $${params.length}::"PaymentStatus"`);
        }

        if (rawSearch) {
            const escapedSearch = rawSearch.replace(/[\\%_]/g, '\\$&');
            params.push(`%${escapedSearch}%`);
            const idx = params.length;
            conditions.push(
                `(cv."orderId"::text ILIKE $${idx} ESCAPE '\\' OR cv.id::text ILIKE $${idx} ESCAPE '\\')`,
            );
        }

        const whereClause =
            conditions.length > 0 ? `WHERE ${conditions.join(' AND ')}` : '';

        const baseCte = `
          WITH latest_cod AS (
            SELECT DISTINCT ON (pa."paymentId")
              pa."paymentId",
              pa.status AS attempt_status,
              pa."expiresAt",
              pa."paidAt",
              pa."createdAt"
            FROM "PaymentAttempt" pa
            WHERE pa."paymentMethod" = 'COD'::"PaymentMethod"
            ORDER BY pa."paymentId", pa."createdAt" DESC, pa.id DESC
          ),
          cod_view AS (
            SELECT
              p.id,
              p."orderId",
              p."userId",
              p.amount::text AS amount,
              p.currency,
              CASE
                WHEN p.status = 'SUCCESS'::"PaymentStatus" AND lc.attempt_status = 'SUCCESS'::"PaymentStatus"
                  THEN 'SUCCESS'::"PaymentStatus"
                ELSE lc.attempt_status
              END AS status,
              lc."expiresAt",
              COALESCE(
                lc."paidAt",
                CASE
                  WHEN p.status = 'SUCCESS'::"PaymentStatus" AND lc.attempt_status = 'SUCCESS'::"PaymentStatus"
                    THEN p."paidAt"
                  ELSE NULL
                END
              ) AS "paidAt",
              lc."createdAt"
            FROM latest_cod lc
            JOIN "Payment" p ON p.id = lc."paymentId"
          )
        `;

        const offset = (page - 1) * pageSize;
        const listParams = [...params, pageSize, offset];
        const limitIdx = params.length + 1;
        const offsetIdx = params.length + 2;

        const [rows, countRows] = await Promise.all([
            this.db.query<CodPaymentListRow>(
                `${baseCte}
                 SELECT
                   cv.id,
                   cv."orderId",
                   cv."userId",
                   cv.amount,
                   cv.currency,
                   cv.status,
                   CASE
                     WHEN cv."expiresAt" IS NOT NULL
                       THEN to_char(cv."expiresAt", 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
                     ELSE NULL
                   END AS "expiresAt",
                   CASE
                     WHEN cv."paidAt" IS NOT NULL
                       THEN to_char(cv."paidAt", 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
                     ELSE NULL
                   END AS "paidAt",
                   to_char(cv."createdAt", 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"') AS "createdAt"
                 FROM cod_view cv
                 ${whereClause}
                 ORDER BY cv."createdAt" DESC, cv.id DESC
                 LIMIT $${limitIdx} OFFSET $${offsetIdx}`,
                ...listParams,
            ),
            this.db.query<{ total: number }>(
                `${baseCte}
                 SELECT COUNT(*)::int AS total
                 FROM cod_view cv
                 ${whereClause}`,
                ...params,
            ),
        ]);

        return {
            items: rows.map((row) => ({
                id: row.id,
                orderId: row.orderId,
                userId: row.userId,
                amount: String(row.amount).split('.')[0],
                currency: 'VND',
                status: row.status,
                paymentMethod: 'COD',
                expiresAt: row.expiresAt ?? null,
                paidAt: row.paidAt ?? null,
                createdAt: row.createdAt,
            })),
            page,
            pageSize,
            total: Number(countRows[0]?.total ?? 0),
        };
    }

    /**
     * Xác nhận đã thu tiền COD cho Payment
     * - Chỉ ADMIN có quyền thực hiện
     * - Khóa FOR UPDATE tránh tranh chấp đồng thời
     * - Cập nhật SUCCESS và ghi sự kiện payment.succeeded vào Outbox
     */

    async confirmCodPayment(
        paymentId: string,
        principal: Principal,
        correlationId?: string,
    ): Promise<PaymentResponse> {
        // Kiểm tra quyền ADMIN
        if (principal.role !== 'ADMIN') {
            throw new ForbiddenException('Forbidden: Only ADMIN can confirm COD payments');
        }

        type TxResult =
            | { expired: true }
            | { expired: false; payment: PaymentResponse };

        const result = await this.db.transaction<TxResult>(async (tx) => {
            // Khóa Payment FOR UPDATE
            const payments = await tx.query<PaymentRow>(
                'SELECT id, "orderId", "userId", amount::text, currency, status FROM "Payment" WHERE id = $1 FOR UPDATE',
                paymentId,
            );

            const payment = payments[0];
            if (!payment) {
                throw new NotFoundException('Payment not found');
            }

            // Xử lý Idempotency: nếu Payment đã SUCCESS trước đó
            if (payment.status === 'SUCCESS') {
                const codSuccessAttempts = await tx.query<{ id: string }>(
                    'SELECT id FROM "PaymentAttempt" WHERE "paymentId" = $1 AND "paymentMethod" = \'COD\' AND status = \'SUCCESS\'',
                    paymentId,
                );

                if (codSuccessAttempts.length > 0) {
                    // xác nhận COD thành công trước đó -> trả về 200, KHÔNG phát event thứ hai
                    return {
                        expired: false,
                        payment: {
                            id: payment.id,
                            orderId: payment.orderId,
                            userId: payment.userId,
                            amount: String(payment.amount).split('.')[0],
                            currency: payment.currency as 'VND',
                            status: 'SUCCESS',
                            paymentUrl: null,
                            paymentMethod: 'COD',
                            expiresAt: null,
                        },
                    };
                }

                // SUCCESS nhưng bằng phương thức khác
                throw new ConflictException('Payment has already succeeded through another method');
            }

            if (payment.status !== 'PENDING') {
                throw new ConflictException(`Payment is in ${payment.status} status and cannot be confirmed`);
            }

            // Tìm attempt COD đang PENDING và lấy UTC clock từ PostgreSQL
            const attempts = await tx.query<PaymentAttemptRow>(
                'SELECT id, "paymentId", "paymentMethod", "providerReference", status, to_char("expiresAt", \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\') AS "expiresAt", to_char(timezone(\'UTC\', now()), \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\') AS "dbNow" FROM "PaymentAttempt" WHERE "paymentId" = $1 AND "paymentMethod" = \'COD\' AND status = \'PENDING\' FOR UPDATE',
                paymentId,
            );

            const attempt = attempts[0];
            if (!attempt) {
                throw new ConflictException('No pending COD attempt found for this payment');
            }

            const now = new Date(attempt.dbNow ?? Date.now());
            if (new Date(attempt.expiresAt) <= now) {
                // hết hạn -> cập nhật EXPIRED và return để transaction COMMIT trạng thái EXPIRED trước khi ném 409
                await tx.execute(
                    'UPDATE "PaymentAttempt" SET status = \'EXPIRED\', "updatedAt" = timezone(\'UTC\', now()) WHERE id = $1',
                    attempt.id,
                );
                return { expired: true };
            }

            // Cập nhật attempt và payment sang SUCCESS
            const transactionId = `COD-${attempt.providerReference}`;

            await tx.execute(
                'UPDATE "PaymentAttempt" SET status = \'SUCCESS\', "transactionId" = $1, "paidAt" = $2::timestamp, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $3',
                transactionId,
                now.toISOString(),
                attempt.id,
            );

            await tx.execute(
                'UPDATE "Payment" SET status = \'SUCCESS\', "paidAt" = $1::timestamp, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $2',
                now.toISOString(),
                payment.id,
            );

            const isUuid = (val?: string) =>
                Boolean(val && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(val));

            // Phát sự kiện payment.succeeded vào Outbox cùng transaction
            const event: IntegrationEvent = {
                eventId: randomUUID(),
                eventName: 'payment.succeeded',
                schemaVersion: 1,
                occurredAt: now.toISOString(),
                producer: 'payment',
                aggregateId: payment.id,
                aggregateVersion: 1,
                correlationId: isUuid(correlationId) ? correlationId! : randomUUID(),
                payload: {
                    paymentId: payment.id,
                    orderId: payment.orderId,
                    userId: payment.userId,
                    amount: String(payment.amount).split('.')[0],
                    currency: 'VND',
                    paymentMethod: 'COD',
                    transactionId,
                    paidAt: now.toISOString(),
                },
            };

            await enqueueEvent(tx, event);

            return {
                expired: false,
                payment: {
                    id: payment.id,
                    orderId: payment.orderId,
                    userId: payment.userId,
                    amount: String(payment.amount).split('.')[0],
                    currency: payment.currency as 'VND',
                    status: 'SUCCESS',
                    paymentUrl: null,
                    paymentMethod: 'COD',
                    expiresAt: null,
                },
            };
        });

        if (result.expired) {
            throw new ConflictException('COD payment attempt has expired');
        }

        return result.payment;
    }

    async confirmCodPaymentByOrderId(
        orderId: string,
        correlationId?: string,
    ): Promise<PaymentResponse> {
        const rows = await this.db.query<{ id: string }>(
            'SELECT id FROM "Payment" WHERE "orderId" = $1',
            orderId,
        );
        if (!rows[0]) {
            throw new NotFoundException('No payment found for this order');
        }
        return this.confirmCodPayment(
            rows[0].id,
            {
                sub: 'internal',
                role: 'ADMIN',
                type: 'access',
                exp: Math.floor(Date.now() / 1000) + 60,
            },
            correlationId,
        );
    }
}
