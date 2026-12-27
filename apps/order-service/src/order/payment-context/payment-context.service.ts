import {
    Injectable,
    NotFoundException,
    ConflictException,
} from '@nestjs/common';
import { PrismaService } from '../../prisma/prisma.service.js';
import { OrderStatus } from '@prisma/client/order/index.js';

export interface PaymentContextResponse {
    orderId: string;
    buyerId: string;
    sellerId: string;
    amount: string;
    depositAmount?: string;
    payableAmount?: string;
    currency: 'VND';
    status: 'PENDING_PAYMENT';
}

@Injectable()
export class PaymentContextService {
    constructor(private readonly prisma: PrismaService) { }

    /**
     * Lấy ngữ cảnh thanh toán của đơn hàng cho payment-service.
     * - Trả về amount = payableAmount (totalAmount - depositAmount).
     * - Chỉ đính kèm depositAmount/payableAmount khi depositAmount > 0 để tương thích contract/test cũ.
     */
    async getPaymentContext(orderId: string): Promise<PaymentContextResponse> {
        const order = await this.prisma.order.findUnique({
            where: { id: orderId },
        });

        if (!order) {
            throw new NotFoundException('Order not found');
        }

        if (order.status !== OrderStatus.PENDING_PAYMENT) {
            throw new ConflictException(
                `Order is not in PENDING_PAYMENT status (current: ${order.status})`,
            );
        }

        const totalBig = BigInt(order.totalAmount.toFixed(0));
        const depositBig = order.depositAmount
            ? BigInt(order.depositAmount.toFixed(0))
            : 0n;
        const payableBig = order.payableAmount
            ? BigInt(order.payableAmount.toFixed(0))
            : totalBig > depositBig
                ? totalBig - depositBig
                : 0n;
        const payableStr = payableBig.toString();

        return {
            orderId: order.id,
            buyerId: order.buyerId,
            sellerId: order.sellerId,
            amount: payableStr,
            ...(depositBig > 0n
                ? {
                    depositAmount: depositBig.toString(),
                    payableAmount: payableStr,
                }
                : {}),
            currency: 'VND',
            status: 'PENDING_PAYMENT',
        };
    }
}
