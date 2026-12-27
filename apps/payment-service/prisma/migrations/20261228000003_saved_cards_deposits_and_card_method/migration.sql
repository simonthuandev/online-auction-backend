-- AlterEnum
ALTER TYPE "PaymentMethod" ADD VALUE IF NOT EXISTS 'CARD';

-- CreateEnum
CREATE TYPE "DepositStatus" AS ENUM ('HELD', 'APPLIED', 'REFUNDED', 'FORFEITED');

-- CreateTable
CREATE TABLE "SavedCard" (
  "id" TEXT NOT NULL,
  "userId" TEXT NOT NULL,
  "cardBrand" TEXT NOT NULL,
  "cardHolderName" TEXT NOT NULL,
  "last4" TEXT NOT NULL,
  "expiryMonth" INTEGER NOT NULL,
  "expiryYear" INTEGER NOT NULL,
  "isDefault" BOOLEAN NOT NULL DEFAULT false,
  "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

  CONSTRAINT "SavedCard_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE INDEX "SavedCard_userId_createdAt_idx" ON "SavedCard"("userId", "createdAt");

-- CreateTable
CREATE TABLE "AuctionDeposit" (
  "id" TEXT NOT NULL,
  "auctionId" TEXT NOT NULL,
  "userId" TEXT NOT NULL,
  "cardId" TEXT,
  "cardBrand" TEXT NOT NULL,
  "cardLast4" TEXT NOT NULL,
  "amount" DECIMAL(18,2) NOT NULL,
  "currency" TEXT NOT NULL DEFAULT 'VND',
  "status" "DepositStatus" NOT NULL DEFAULT 'HELD',
  "providerReference" TEXT NOT NULL,
  "orderId" TEXT,
  "heldAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "settledAt" TIMESTAMP(3),
  "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "updatedAt" TIMESTAMP(3) NOT NULL,

  CONSTRAINT "AuctionDeposit_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE UNIQUE INDEX "AuctionDeposit_providerReference_key" ON "AuctionDeposit"("providerReference");

-- CreateIndex
CREATE UNIQUE INDEX "AuctionDeposit_auctionId_userId_key" ON "AuctionDeposit"("auctionId", "userId");

-- CreateIndex
CREATE INDEX "AuctionDeposit_userId_createdAt_idx" ON "AuctionDeposit"("userId", "createdAt");

-- CreateIndex
CREATE INDEX "AuctionDeposit_auctionId_status_idx" ON "AuctionDeposit"("auctionId", "status");

-- AddForeignKey
ALTER TABLE "AuctionDeposit" ADD CONSTRAINT "AuctionDeposit_cardId_fkey" FOREIGN KEY ("cardId") REFERENCES "SavedCard"("id") ON DELETE SET NULL ON UPDATE CASCADE;

-- CreateTable
CREATE TABLE "ProcessedEvent" (
  "consumerName" TEXT NOT NULL,
  "eventId" TEXT NOT NULL,
  "processedAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

  CONSTRAINT "ProcessedEvent_pkey" PRIMARY KEY ("consumerName", "eventId")
);
