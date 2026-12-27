-- AlterTable: additive deposit columns on Auction
ALTER TABLE "Auction"
  ADD COLUMN "depositRateBps" INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN "depositAmount" DECIMAL(18,2) NOT NULL DEFAULT 0;

-- CreateTable: read-side deposit pass cache + ProcessedEvent inbox for auction-service
CREATE TABLE "AuctionDepositPass" (
  "id" TEXT NOT NULL,
  "auctionId" TEXT NOT NULL,
  "userId" TEXT NOT NULL,
  "depositId" TEXT NOT NULL,
  "amount" DECIMAL(18,2) NOT NULL,
  "status" TEXT NOT NULL DEFAULT 'HELD',
  "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "updatedAt" TIMESTAMP(3) NOT NULL,

  CONSTRAINT "AuctionDepositPass_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE UNIQUE INDEX "AuctionDepositPass_auctionId_userId_key" ON "AuctionDepositPass"("auctionId", "userId");

-- CreateIndex
CREATE INDEX "AuctionDepositPass_userId_idx" ON "AuctionDepositPass"("userId");

-- CreateTable
CREATE TABLE "ProcessedEvent" (
  "consumerName" TEXT NOT NULL,
  "eventId" TEXT NOT NULL,
  "processedAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

  CONSTRAINT "ProcessedEvent_pkey" PRIMARY KEY ("consumerName", "eventId")
);
