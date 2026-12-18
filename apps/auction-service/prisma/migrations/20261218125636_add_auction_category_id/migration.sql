-- AlterTable
ALTER TABLE "Auction" ADD COLUMN     "categoryId" TEXT;

-- CreateIndex
CREATE INDEX "Auction_categoryId_status_idx" ON "Auction"("categoryId", "status");
