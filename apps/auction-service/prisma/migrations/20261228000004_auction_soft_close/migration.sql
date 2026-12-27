-- AlterTable: additive soft-close anti-sniping columns on Auction
ALTER TABLE "Auction"
  ADD COLUMN "softCloseWindowSeconds" INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN "softCloseExtendSeconds" INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN "extensionCount" INTEGER NOT NULL DEFAULT 0,
  ADD COLUMN "maxExtensions" INTEGER NOT NULL DEFAULT 10;
