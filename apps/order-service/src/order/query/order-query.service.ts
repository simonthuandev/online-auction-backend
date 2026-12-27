import {
    Injectable,
    NotFoundException,
    BadRequestException,
} from '@nestjs/common';
import { PrismaService } from '../../prisma/prisma.service.js';
import {
    OrderStatus,
    type Order,
    type Prisma,
} from '@prisma/client/order/index.js';

export interface ListOrdersQuery {
    page?: unknown;
    pageSize?: unknown;
    status?: unknown;
}

export interface ListAdminOrdersQuery extends ListOrdersQuery {
    paymentMethod?: unknown;
    search?: unknown;
}

export interface OrderResponse {
    id: string;
    auctionId: string;
    productId: string;
    buyerId: string;
    sellerId: string;
    totalAmount: string;
    depositAmount: string;
    payableAmount: string;
    currency: 'VND';
    status: OrderStatus;
    productTitle: string;
    productThumbnail: string | null;
    paymentMethod: 'COD' | 'VNPAY' | 'CARD' | null;
    paidAt: string | null;
    deliveredAt: string | null;
    completedAt: string | null;
    deliveryNote: string | null;
    cancelledAt: string | null;
    cancellationReason: string | null;
    createdAt?: string | null;
    updatedAt?: string | null;
}

export interface OrderPageResponse {
    items: OrderResponse[];
    page: number;
    pageSize: number;
    total: number;
}

const VALID_PAYMENT_METHODS = ['COD', 'VNPAY', 'CARD'] as const;

@Injectable()
export class OrderQueryService {
    constructor(private readonly prisma: PrismaService) { }

    /**
     * Lấy danh sách đơn hàng của người dùng hiện tại (là buyer hoặc seller)
     * - Lọc: buyerId = userId OR sellerId = userId
     * - Lọc status nếu có (nếu status sai -> quăng 400 BadRequest)
     * - Phân trang & sắp xếp createdAt desc
     */
    async listOrders(
        userId: string,
        query: ListOrdersQuery,
    ): Promise<OrderPageResponse> {
        const page = Math.max(1, Number(query.page) || 1);
        const pageSize = Math.min(100, Math.max(1, Number(query.pageSize) || 20));

        const where: Prisma.OrderWhereInput = {
            OR: [{ buyerId: userId }, { sellerId: userId }],
        };

        // Kiểm tra và lọc theo status nếu có truyền vào
        if (
            query.status !== undefined &&
            query.status !== null &&
            query.status !== ''
        ) {
            if (typeof query.status !== 'string') {
                throw new BadRequestException('Invalid order status');
            }
            const statusStr = query.status;
            if (!Object.values(OrderStatus).includes(statusStr as OrderStatus)) {
                throw new BadRequestException(`Invalid order status: ${statusStr}`);
            }
            where.status = statusStr as OrderStatus;
        }

        const [orders, total] = await Promise.all([
            this.prisma.order.findMany({
                where,
                orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
                skip: (page - 1) * pageSize,
                take: pageSize,
            }),
            this.prisma.order.count({ where }),
        ]);

        return {
            items: orders.map(mapOrderToResponse),
            page,
            pageSize,
            total,
        };
    }

    /**
     * Danh sách đơn hàng toàn hệ thống dành cho ADMIN (quản lý giao hàng & hoàn tất đơn).
     * Hỗ trợ lọc theo status, paymentMethod (COD/VNPAY/CARD) và tìm kiếm theo title/id.
     */
    async listAdminOrders(
        query: ListAdminOrdersQuery,
    ): Promise<OrderPageResponse> {
        const parsedPage = Number(query.page);
        const page =
            Number.isFinite(parsedPage) && parsedPage >= 1
                ? Math.floor(parsedPage)
                : 1;
        const parsedPageSize = Number(query.pageSize);
        const pageSize =
            Number.isFinite(parsedPageSize) && parsedPageSize >= 1
                ? Math.min(100, Math.floor(parsedPageSize))
                : 20;

        const where: Prisma.OrderWhereInput = {};

        if (
            query.status !== undefined &&
            query.status !== null &&
            query.status !== ''
        ) {
            if (
                typeof query.status !== 'string' ||
                !Object.values(OrderStatus).includes(query.status as OrderStatus)
            ) {
                throw new BadRequestException(
                    `Invalid order status: ${typeof query.status === 'string' ? query.status : typeof query.status}`,
                );
            }
            where.status = query.status as OrderStatus;
        }

        if (
            query.paymentMethod !== undefined &&
            query.paymentMethod !== null &&
            query.paymentMethod !== ''
        ) {
            if (
                typeof query.paymentMethod !== 'string' ||
                !(VALID_PAYMENT_METHODS as readonly string[]).includes(
                    query.paymentMethod,
                )
            ) {
                throw new BadRequestException(
                    `Invalid paymentMethod filter: ${typeof query.paymentMethod === 'string' ? query.paymentMethod : typeof query.paymentMethod}`,
                );
            }
            where.paymentMethod = query.paymentMethod;
        }

        const rawSearch =
            typeof query.search === 'string'
                ? query.search.trim().slice(0, 120)
                : '';
        if (rawSearch) {
            where.OR = [
                { productTitle: { contains: rawSearch, mode: 'insensitive' } },
                { id: { contains: rawSearch, mode: 'insensitive' } },
            ];
        }

        const [orders, total] = await Promise.all([
            this.prisma.order.findMany({
                where,
                orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
                skip: (page - 1) * pageSize,
                take: pageSize,
            }),
            this.prisma.order.count({ where }),
        ]);

        return {
            items: orders.map(mapOrderToResponse),
            page,
            pageSize,
            total,
        };
    }

    /**
     * Xem chi tiết đơn hàng:
     * - Nếu không tồn tại: 404 Not Found
     * - Nếu người gọi KHÔNG PHẢI buyer và KHÔNG PHẢI seller: 404 Not Found (để không lộ sự tồn tại của đơn)
     */
    async getOrderById(userId: string, orderId: string): Promise<OrderResponse> {
        const order = await this.prisma.order.findUnique({
            where: { id: orderId },
        });

        if (!order || (order.buyerId !== userId && order.sellerId !== userId)) {
            throw new NotFoundException('Order not found');
        }

        return mapOrderToResponse(order);
    }
}

/**
 * Format dữ liệu trả về theo đúng chuẩn OpenAPI:
 * - Các trường tiền tệ được chuyển đổi thành chuỗi số nguyên đồng (string)
 */
export function mapOrderToResponse(order: Order): OrderResponse {
    const totalAmount = order.totalAmount.toFixed(0);
    return {
        id: order.id,
        auctionId: order.auctionId,
        productId: order.productId,
        buyerId: order.buyerId,
        sellerId: order.sellerId,
        totalAmount,
        depositAmount: order.depositAmount ? order.depositAmount.toFixed(0) : '0',
        payableAmount: order.payableAmount
            ? order.payableAmount.toFixed(0)
            : totalAmount,
        currency: 'VND',
        status: order.status,
        productTitle: order.productTitle,
        productThumbnail: order.productThumbnail ?? null,
        paymentMethod:
            (order.paymentMethod as 'COD' | 'VNPAY' | 'CARD' | null) ?? null,
        paidAt: order.paidAt ? order.paidAt.toISOString() : null,
        deliveredAt: order.deliveredAt ? order.deliveredAt.toISOString() : null,
        completedAt: order.completedAt ? order.completedAt.toISOString() : null,
        deliveryNote: order.deliveryNote ?? null,
        cancelledAt: order.cancelledAt ? order.cancelledAt.toISOString() : null,
        cancellationReason: order.cancellationReason ?? null,
        createdAt: order.createdAt ? order.createdAt.toISOString() : null,
        updatedAt: order.updatedAt ? order.updatedAt.toISOString() : null,
    };
}
