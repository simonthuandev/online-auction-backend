import {
  BadRequestException,
  Injectable,
  NotFoundException,
} from '@nestjs/common';
import type { SavedCard } from '@prisma/client/payment/index.js';
import { PrismaService } from '../prisma/prisma.service.js';

export interface AddSavedCardInput {
  cardNumber: string;
  cardHolderName: string;
  expiryMonth: number;
  expiryYear: number;
  isDefault?: boolean;
}

export interface SavedCardResponse {
  id: string;
  userId: string;
  cardBrand: string;
  cardHolderName: string;
  last4: string;
  expiryMonth: number;
  expiryYear: number;
  isDefault: boolean;
  createdAt: string;
}

const CARD_NUMBER_REGEX = /^[0-9]{13,19}$/;

export function detectCardBrand(cardNumber: string): string {
  if (cardNumber.startsWith('4')) return 'VISA';
  if (/^(5[1-5]|2[2-7])/.test(cardNumber)) return 'MASTERCARD';
  if (/^3[47]/.test(cardNumber)) return 'AMEX';
  if (cardNumber.startsWith('35')) return 'JCB';
  return 'CARD';
}

function mapSavedCard(card: SavedCard): SavedCardResponse {
  return {
    id: card.id,
    userId: card.userId,
    cardBrand: card.cardBrand,
    cardHolderName: card.cardHolderName,
    last4: card.last4,
    expiryMonth: card.expiryMonth,
    expiryYear: card.expiryYear,
    isDefault: card.isDefault,
    createdAt: card.createdAt.toISOString(),
  };
}

@Injectable()
export class SavedCardService {
  constructor(private readonly prisma: PrismaService) {}

  async listCards(userId: string): Promise<{ items: SavedCardResponse[] }> {
    const cards = await this.prisma.savedCard.findMany({
      where: { userId },
      orderBy: [{ isDefault: 'desc' }, { createdAt: 'desc' }, { id: 'desc' }],
    });
    return { items: cards.map(mapSavedCard) };
  }

  async addCard(
    userId: string,
    body: AddSavedCardInput,
  ): Promise<SavedCardResponse> {
    const rawNumber =
      typeof body?.cardNumber === 'string'
        ? body.cardNumber.replace(/\s+/g, '')
        : '';
    if (!CARD_NUMBER_REGEX.test(rawNumber)) {
      throw new BadRequestException(
        'cardNumber must contain 13 to 19 digits',
      );
    }

    const cardHolderName =
      typeof body?.cardHolderName === 'string'
        ? body.cardHolderName.trim()
        : '';
    if (cardHolderName.length < 2 || cardHolderName.length > 100) {
      throw new BadRequestException(
        'cardHolderName must be between 2 and 100 characters',
      );
    }

    const expiryMonth = Number(body?.expiryMonth);
    const expiryYear = Number(body?.expiryYear);
    if (
      !Number.isInteger(expiryMonth) ||
      expiryMonth < 1 ||
      expiryMonth > 12
    ) {
      throw new BadRequestException('expiryMonth must be between 1 and 12');
    }
    if (
      !Number.isInteger(expiryYear) ||
      expiryYear < 2024 ||
      expiryYear > 2099
    ) {
      throw new BadRequestException('expiryYear must be between 2024 and 2099');
    }

    const now = new Date();
    const currentYear = now.getUTCFullYear();
    const currentMonth = now.getUTCMonth() + 1;
    if (
      expiryYear < currentYear ||
      (expiryYear === currentYear && expiryMonth < currentMonth)
    ) {
      throw new BadRequestException('Card has expired');
    }

    // PCI-DSS demo safeguard: store ONLY brand + last4, never full card number or CVV
    const cardBrand = detectCardBrand(rawNumber);
    const last4 = rawNumber.slice(-4);

    const created = await this.prisma.$transaction(async (tx) => {
      const existingCount = await tx.savedCard.count({ where: { userId } });
      const shouldBeDefault = existingCount === 0 || body?.isDefault === true;

      if (shouldBeDefault && existingCount > 0) {
        await tx.savedCard.updateMany({
          where: { userId, isDefault: true },
          data: { isDefault: false },
        });
      }

      return tx.savedCard.create({
        data: {
          userId,
          cardBrand,
          cardHolderName,
          last4,
          expiryMonth,
          expiryYear,
          isDefault: shouldBeDefault,
        },
      });
    });

    return mapSavedCard(created);
  }

  async deleteCard(
    userId: string,
    cardId: string,
  ): Promise<{ deleted: true }> {
    const existing = await this.prisma.savedCard.findUnique({
      where: { id: cardId },
    });
    if (!existing || existing.userId !== userId) {
      throw new NotFoundException('Saved card not found');
    }

    await this.prisma.$transaction(async (tx) => {
      await tx.savedCard.delete({ where: { id: cardId } });
      if (existing.isDefault) {
        const nextCard = await tx.savedCard.findFirst({
          where: { userId },
          orderBy: [{ createdAt: 'desc' }, { id: 'desc' }],
        });
        if (nextCard) {
          await tx.savedCard.update({
            where: { id: nextCard.id },
            data: { isDefault: true },
          });
        }
      }
    });

    return { deleted: true };
  }
}
