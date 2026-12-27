import { describe, expect, it, vi, beforeEach } from 'vitest';
import { randomUUID } from 'node:crypto';
import { BadRequestException, NotFoundException } from '@nestjs/common';
import { SavedCardService, detectCardBrand } from './saved-card.service.js';

describe('SavedCardService', () => {
  const userId = randomUUID();
  const cardId = randomUUID();
  const now = new Date('2026-12-28T00:00:00.000Z');
  let mockPrisma: any;
  let service: SavedCardService;

  beforeEach(() => {
    mockPrisma = {
      savedCard: {
        findMany: vi.fn(),
        findUnique: vi.fn(),
      },
      $transaction: vi.fn(),
    };
    service = new SavedCardService(mockPrisma);
  });

  it('detects common card brands from prefix', () => {
    expect(detectCardBrand('4111111111114242')).toBe('VISA');
    expect(detectCardBrand('5500000000000004')).toBe('MASTERCARD');
    expect(detectCardBrand('340000000000009')).toBe('AMEX');
    expect(detectCardBrand('3530111333300000')).toBe('JCB');
    expect(detectCardBrand('6011000000000000')).toBe('CARD');
  });

  it('stores only masked brand + last4 (never full card number)', async () => {
    const createMock = vi.fn().mockResolvedValueOnce({
      id: cardId,
      userId,
      cardBrand: 'VISA',
      cardHolderName: 'Nguyen Van A',
      last4: '4242',
      expiryMonth: 12,
      expiryYear: 2029,
      isDefault: true,
      createdAt: now,
    });
    mockPrisma.$transaction.mockImplementationOnce(async (cb: any) =>
      cb({
        savedCard: {
          count: vi.fn().mockResolvedValueOnce(0),
          updateMany: vi.fn(),
          create: createMock,
        },
      }),
    );

    const res = await service.addCard(userId, {
      cardNumber: '4111 1111 1111 4242',
      cardHolderName: 'Nguyen Van A',
      expiryMonth: 12,
      expiryYear: 2029,
    });

    expect(res.cardBrand).toBe('VISA');
    expect(res.last4).toBe('4242');
    expect(res.isDefault).toBe(true);
    expect(createMock.mock.calls[0][0].data).not.toHaveProperty('cardNumber');
  });

  it('rejects expired cards and malformed card numbers with 400', async () => {
    await expect(
      service.addCard(userId, {
        cardNumber: '1234',
        cardHolderName: 'A B',
        expiryMonth: 12,
        expiryYear: 2029,
      }),
    ).rejects.toBeInstanceOf(BadRequestException);

    await expect(
      service.addCard(userId, {
        cardNumber: '4111111111114242',
        cardHolderName: 'A B',
        expiryMonth: 1,
        expiryYear: 2024,
      }),
    ).rejects.toBeInstanceOf(BadRequestException);
  });

  it('deleteCard returns 404 for another user card and promotes newest card if default deleted', async () => {
    mockPrisma.savedCard.findUnique.mockResolvedValueOnce({
      id: cardId,
      userId: randomUUID(),
      isDefault: true,
    });
    await expect(service.deleteCard(userId, cardId)).rejects.toBeInstanceOf(
      NotFoundException,
    );

    const nextId = randomUUID();
    const updateMock = vi.fn();
    mockPrisma.savedCard.findUnique.mockResolvedValueOnce({
      id: cardId,
      userId,
      isDefault: true,
    });
    mockPrisma.$transaction.mockImplementationOnce(async (cb: any) =>
      cb({
        savedCard: {
          delete: vi.fn(),
          findFirst: vi.fn().mockResolvedValueOnce({ id: nextId }),
          update: updateMock,
        },
      }),
    );

    expect(await service.deleteCard(userId, cardId)).toEqual({ deleted: true });
    expect(updateMock).toHaveBeenCalledWith({
      where: { id: nextId },
      data: { isDefault: true },
    });
  });
});
