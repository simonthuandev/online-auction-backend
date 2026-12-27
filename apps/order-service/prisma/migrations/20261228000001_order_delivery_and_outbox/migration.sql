-- AlterTable: additive delivery, paymentMethod, deposit, and cancellation columns on Order
ALTER TABLE "Order"
  ADD COLUMN "depositAmount" DECIMAL(18,2) NOT NULL DEFAULT 0,
  ADD COLUMN "payableAmount" DECIMAL(18,2),
  ADD COLUMN "paymentMethod" TEXT,
  ADD COLUMN "deliveredAt" TIMESTAMP(3),
  ADD COLUMN "completedAt" TIMESTAMP(3),
  ADD COLUMN "deliveredBy" TEXT,
  ADD COLUMN "deliveryNote" TEXT,
  ADD COLUMN "cancelledAt" TIMESTAMP(3),
  ADD COLUMN "cancelledBy" TEXT,
  ADD COLUMN "cancellationReason" TEXT;

-- CreateIndex
CREATE INDEX "Order_status_createdAt_idx" ON "Order"("status", "createdAt");

-- CreateTable: OutboxEvent for reliable domain event publishing from order-service
CREATE TABLE "OutboxEvent" (
  "id" TEXT NOT NULL,
  "aggregateId" TEXT NOT NULL,
  "aggregateVersion" INTEGER NOT NULL,
  "exchange" TEXT NOT NULL,
  "routingKey" TEXT NOT NULL,
  "envelope" JSONB NOT NULL,
  "status" TEXT NOT NULL DEFAULT 'PENDING',
  "attempts" INTEGER NOT NULL DEFAULT 0,
  "availableAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "leaseUntil" TIMESTAMP(3),
  "leaseOwner" TEXT,
  "lastError" TEXT,
  "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
  "sentAt" TIMESTAMP(3),

  CONSTRAINT "OutboxEvent_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE UNIQUE INDEX "OutboxEvent_aggregateId_aggregateVersion_key" ON "OutboxEvent"("aggregateId", "aggregateVersion");

-- CreateIndex
CREATE INDEX "OutboxEvent_status_availableAt_idx" ON "OutboxEvent"("status", "availableAt");
