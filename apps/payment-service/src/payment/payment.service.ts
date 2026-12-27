import {
    Injectable,
    Inject,
    BadRequestException,
    NotFoundException,
    ConflictException,
    ForbiddenException,
    HttpException,
    HttpStatus,
} from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import {
    PLATFORM_DB,
    enqueueEvent,
    type Database,
    type IntegrationEvent,
    type Principal,
    InternalHttp,
    InternalResponseError,
    withIdempotency,
} from '@app/common';
import { PrismaService } from '../prisma/prisma.service.js';
import { VnpayGateway } from './vnpay.gateway.js';

export interface CreatePaymentInput {
    orderId: string;
    paymentMethod: 'COD' | 'VNPAY' | 'CARD';
    cardId?: string;
}

export interface PaymentResponse {
    id: string;
    orderId: string;
    userId: string;
    amount: string;
    currency: 'VND';
    status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
    paymentUrl: string | null;
    paymentMethod?: 'COD' | 'VNPAY' | 'CARD' | null;
    expiresAt?: string | null;
}

interface PaymentRow {
    id: string;
    orderId: string;
    userId: string;
    amount: number | string;
    currency: string;
    status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
    dbNow?: string | Date;
}

interface PaymentAttemptRow {
    id: string;
    paymentId: string;
    paymentMethod: 'COD' | 'VNPAY' | 'CARD';
    providerReference: string;
    status: 'PENDING' | 'SUCCESS' | 'FAILED' | 'EXPIRED';
    expiresAt: string | Date;
    createdAt?: string | Date;
}

@Injectable()
export class PaymentService {
    constructor(
        @Inject(PLATFORM_DB) private readonly db: Database,
        private readonly prisma: PrismaService,
        private readonly internalHttp: InternalHttp,
        private readonly vnpayGateway: VnpayGateway,
    ) { }

    /**
     * Tạo hoặc tiếp tục phiên thanh toán
     */
    async createPayment(
        body: CreatePaymentInput,
        idempotencyKey: string,
        principal: Principal,
        correlationId: string,
        ipAddr?: string,
    ): Promise<PaymentResponse> {
        const { orderId, paymentMethod } = body;

        // 1. Gọi Order context BÊN NGOÀI withIdempotency để tránh lock DB > 5s
        let orderContext;
        try {
            orderContext = await this.internalHttp.paymentContext(orderId, correlationId);
        } catch (err) {
            if (err instanceof InternalResponseError) {
                if (err.status === 404) throw new NotFoundException('Order not found');
                if (err.status === 409) {
                    throw new ConflictException('Order is not in PENDING_PAYMENT status');
                }
            }
            throw err;
        }

        // Kiểm tra quyền: Chỉ buyer của đơn hàng mới được tạo thanh toán
        if (orderContext.buyerId !== principal.sub) {
            throw new ForbiddenException('You are not the buyer of this order');
        }

        // 2. Kiểm tra cấu hình VNPAY hoặc SavedCard TRƯỚC KHI tạo attempt vào DB
        if (paymentMethod === 'VNPAY' && !this.vnpayGateway.isConfigured()) {
            throw new HttpException(
                'FEATURE_NOT_IMPLEMENTED',
                HttpStatus.NOT_IMPLEMENTED,
            );
        }

        if (paymentMethod === 'CARD') {
            if (!body.cardId || typeof body.cardId !== 'string') {
                throw new BadRequestException('cardId is required for CARD payment');
            }
            const cards = await this.db.query<{ id: string; userId: string }>(
                'SELECT id, "userId" FROM "SavedCard" WHERE id = $1',
                body.cardId,
            );
            if (!cards[0] || cards[0].userId !== principal.sub) {
                throw new NotFoundException('Saved card not found');
            }
        }

        // 3. Thực hiện trong withIdempotency
        const { response } = await withIdempotency(
            this.db,
            principal.sub,
            'payment_post__api_payments',
            idempotencyKey,
            body,
            201,
            async (tx) => {
                // Đảm bảo Payment tồn tại an toàn trước khi FOR UPDATE (tránh race condition chèn trùng orderId)
                await tx.execute(
                    'INSERT INTO "Payment" (id, "orderId", "userId", amount, currency, status, "createdAt", "updatedAt") VALUES ($1, $2, $3, $4::numeric, $5, \'PENDING\', timezone(\'UTC\', now()), timezone(\'UTC\', now())) ON CONFLICT ("orderId") DO NOTHING',
                    randomUUID(),
                    orderContext.orderId,
                    orderContext.buyerId,
                    orderContext.amount,
                    orderContext.currency,
                );

                // Khóa dòng Payment và đọc UTC clock từ PostgreSQL (dạng ISO-Z tránh lệch timezone trên pg driver)
                const payments = await tx.query<PaymentRow>(
                    'SELECT id, "orderId", "userId", amount::text, currency, status, to_char(timezone(\'UTC\', now()), \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\') AS "dbNow" FROM "Payment" WHERE "orderId" = $1 FOR UPDATE',
                    orderId,
                );

                const payment = payments[0];
                if (!payment) {
                    throw new ConflictException('Payment record could not be locked');
                }

                // Nếu đã thanh toán thành công -> quăng 409 Conflict
                if (payment.status === 'SUCCESS') {
                    throw new ConflictException('Payment has already succeeded');
                }

                const dbNow = payment.dbNow ? new Date(payment.dbNow) : new Date();

                // Tìm attempt đang PENDING của Payment này
                const attempts = await tx.query<PaymentAttemptRow>(
                    'SELECT id, "paymentId", "paymentMethod", "providerReference", status, to_char("expiresAt", \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\') AS "expiresAt", to_char("createdAt", \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\') AS "createdAt" FROM "PaymentAttempt" WHERE "paymentId" = $1 AND status = \'PENDING\' FOR UPDATE',
                    payment.id,
                );

                let activeAttempt: PaymentAttemptRow | undefined = attempts[0];

                // Lazy expire: Nếu attempt cũ đã quá hạn -> đổi status thành EXPIRED theo dbNow
                if (activeAttempt && new Date(activeAttempt.expiresAt) <= dbNow) {
                    await tx.execute(
                        'UPDATE "PaymentAttempt" SET status = \'EXPIRED\', "updatedAt" = timezone(\'UTC\', now()) WHERE id = $1',
                        activeAttempt.id,
                    );
                    activeAttempt = undefined;
                }

                // Xử lý cùng / khác method theo Quyết định #8
                if (activeAttempt) {
                    if (activeAttempt.paymentMethod !== paymentMethod) {
                        // Khác phương thức khi đang có attempt PENDING -> ném 409 Conflict
                        throw new ConflictException(
                            `A pending payment attempt with method ${activeAttempt.paymentMethod} already exists`,
                        );
                    }
                    // Cùng phương thức: tái sử dụng attempt đang PENDING
                }

                // Nếu chưa có attempt hợp lệ -> Tạo attempt mới (riêng CARD hoàn tất ngay)
                if (paymentMethod === 'CARD') {
                    const attemptId = activeAttempt?.id ?? randomUUID();
                    const providerReference =
                        activeAttempt?.providerReference ??
                        randomUUID().replaceAll('-', '');
                    const transactionId = `CARD-${providerReference}`;
                    const nowIso = dbNow.toISOString();

                    if (activeAttempt) {
                        await tx.execute(
                            'UPDATE "PaymentAttempt" SET status = \'SUCCESS\', "transactionId" = $1, "paidAt" = $2::timestamp, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $3',
                            transactionId,
                            nowIso,
                            attemptId,
                        );
                    } else {
                        await tx.execute(
                            'INSERT INTO "PaymentAttempt" (id, "paymentId", "paymentMethod", "providerReference", "transactionId", status, "expiresAt", "paidAt", "createdAt", "updatedAt") VALUES ($1, $2, \'CARD\'::"PaymentMethod", $3, $4, \'SUCCESS\', $5::timestamp, $5::timestamp, timezone(\'UTC\', now()), timezone(\'UTC\', now()))',
                            attemptId,
                            payment.id,
                            providerReference,
                            transactionId,
                            nowIso,
                        );
                    }

                    await tx.execute(
                        'UPDATE "Payment" SET status = \'SUCCESS\', "paidAt" = $1::timestamp, "updatedAt" = timezone(\'UTC\', now()) WHERE id = $2',
                        nowIso,
                        payment.id,
                    );

                    const isUuid = (val?: string) =>
                        Boolean(
                            val &&
                                /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
                                    val,
                                ),
                        );
                    const amountStr = String(payment.amount).split('.')[0];
                    const event: IntegrationEvent = {
                        eventId: randomUUID(),
                        eventName: 'payment.succeeded',
                        schemaVersion: 1,
                        occurredAt: nowIso,
                        producer: 'payment',
                        aggregateId: payment.id,
                        aggregateVersion: 1,
                        correlationId: isUuid(correlationId)
                            ? correlationId
                            : randomUUID(),
                        payload: {
                            paymentId: payment.id,
                            orderId: payment.orderId,
                            userId: payment.userId,
                            amount: amountStr,
                            currency: 'VND',
                            paymentMethod: 'CARD',
                            transactionId,
                            paidAt: nowIso,
                        },
                    };
                    await enqueueEvent(tx, event);

                    return {
                        id: payment.id,
                        orderId: payment.orderId,
                        userId: payment.userId,
                        amount: amountStr,
                        currency: payment.currency as 'VND',
                        status: 'SUCCESS' as const,
                        paymentUrl: null,
                        paymentMethod: 'CARD' as const,
                        expiresAt: null,
                    };
                }

                // Nếu chưa có attempt hợp lệ -> Tạo attempt mới
                if (!activeAttempt) {
                    const attemptId = randomUUID();
                    const providerReference = randomUUID().replaceAll('-', '');
                    // Quyết định #8: COD hạn 7 ngày, VNPay 15 phút (tính từ dbNow)
                    const durationMs = paymentMethod === 'COD' ? 7 * 24 * 60 * 60 * 1000 : 15 * 60 * 1000;
                    const expiresAt = new Date(dbNow.getTime() + durationMs);

                    await tx.execute(
                        'INSERT INTO "PaymentAttempt" (id, "paymentId", "paymentMethod", "providerReference", status, "expiresAt", "createdAt", "updatedAt") VALUES ($1, $2, $3::"PaymentMethod", $4, \'PENDING\', $5::timestamp, timezone(\'UTC\', now()), timezone(\'UTC\', now()))',
                        attemptId,
                        payment.id,
                        paymentMethod,
                        providerReference,
                        expiresAt.toISOString(),
                    );

                    activeAttempt = {
                        id: attemptId,
                        paymentId: payment.id,
                        paymentMethod,
                        providerReference,
                        status: 'PENDING',
                        expiresAt,
                        createdAt: dbNow,
                    };
                }

                // Xử lý paymentUrl
                let paymentUrl: string | null = null;
                if (paymentMethod === 'VNPAY') {
                    paymentUrl = this.vnpayGateway.buildPaymentUrl({
                        id: activeAttempt.id,
                        orderId: payment.orderId,
                        amount: String(payment.amount).split('.')[0],
                        providerReference: activeAttempt.providerReference,
                        createdAt: activeAttempt.createdAt
                            ? new Date(activeAttempt.createdAt)
                            : dbNow,
                        expiresAt: new Date(activeAttempt.expiresAt),
                        ipAddr,
                    });
                }

                return {
                    id: payment.id,
                    orderId: payment.orderId,
                    userId: payment.userId,
                    amount: String(payment.amount).split('.')[0],
                    currency: payment.currency as 'VND',
                    status: payment.status,
                    paymentUrl,
                    paymentMethod: activeAttempt.paymentMethod,
                    expiresAt: new Date(activeAttempt.expiresAt).toISOString(),
                };
            },
        );

        return response;
    }

    /**
     * Lấy thông tin thanh toán theo orderId
     */
    async getPaymentByOrderId(
        orderId: string,
        principal: Principal,
        ipAddr?: string,
    ): Promise<PaymentResponse> {
        const paymentQuery = {
            where: { orderId },
            include: {
                attempts: {
                    orderBy: { createdAt: 'desc' as const },
                    take: 1,
                },
            },
        };
        let payment = await this.prisma.payment.findUnique(paymentQuery);

        if (!payment) {
            throw new NotFoundException('Payment not found');
        }

        // Chỉ người mua hoặc ADMIN mới có quyền xem
        if (payment.userId !== principal.sub && principal.role !== 'ADMIN') {
            throw new ForbiddenException('Forbidden: You do not have access to this payment');
        }

        let latestAttempt = payment.attempts[0];
        let effectiveAttemptStatus = latestAttempt?.status;

        // Quyết định #8: Lazy expire có điều kiện khi đọc (dùng UTC DB clock, tránh ghi đè SUCCESS)
        if (
            payment.status !== 'SUCCESS' &&
            latestAttempt &&
            latestAttempt.status === 'PENDING'
        ) {
            const dbTimeRows = await this.db.query<{ dbNow: Date | string }>(
                'SELECT to_char(timezone(\'UTC\', now()), \'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"\') AS "dbNow"',
            );
            const nowDate = dbTimeRows?.[0]?.dbNow
                ? new Date(dbTimeRows[0].dbNow)
                : new Date();
            if (new Date(latestAttempt.expiresAt) <= nowDate) {
                const updated = await this.prisma.paymentAttempt.updateMany({
                    where: {
                        id: latestAttempt.id,
                        status: 'PENDING',
                        expiresAt: { lte: nowDate },
                    },
                    data: { status: 'EXPIRED' },
                });
                if (updated.count > 0) {
                    effectiveAttemptStatus = 'EXPIRED';
                } else {
                    const refreshed = await this.prisma.payment.findUnique(paymentQuery);
                    if (refreshed) {
                        payment = refreshed;
                        latestAttempt = refreshed.attempts[0];
                        effectiveAttemptStatus = latestAttempt?.status;
                    }
                }
            }
        }

        const effectiveStatus: PaymentResponse['status'] =
            payment.status === 'SUCCESS'
                ? 'SUCCESS'
                : (effectiveAttemptStatus ?? payment.status);

        let paymentUrl: string | null = null;
        if (
            effectiveStatus === 'PENDING' &&
            latestAttempt &&
            latestAttempt.paymentMethod === 'VNPAY' &&
            this.vnpayGateway.isConfigured()
        ) {
            paymentUrl = this.vnpayGateway.buildPaymentUrl({
                id: latestAttempt.id,
                orderId: payment.orderId,
                amount: payment.amount.toFixed(0),
                providerReference: latestAttempt.providerReference,
                createdAt: latestAttempt.createdAt,
                expiresAt: latestAttempt.expiresAt,
                ipAddr,
            });
        }

        return {
            id: payment.id,
            orderId: payment.orderId,
            userId: payment.userId,
            amount: payment.amount.toFixed(0),
            currency: payment.currency as 'VND',
            status: effectiveStatus,
            paymentUrl,
            paymentMethod: latestAttempt?.paymentMethod ?? null,
            expiresAt: latestAttempt?.expiresAt
                ? new Date(latestAttempt.expiresAt).toISOString()
                : null,
        };
    }
}
