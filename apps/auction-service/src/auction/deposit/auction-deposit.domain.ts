/**
 * 4-tier deposit policy based on auction startingPrice (exact BigInt VND, no float math):
 *  - < 10,000,000 VND         ->  5% (500 bps)
 *  - 10M .. < 50,000,000 VND  -> 10% (1000 bps)
 *  - 50M .. < 150,000,000 VND -> 15% (1500 bps)
 *  - >= 150,000,000 VND       -> 20% (2000 bps)
 */
export function resolveTieredDepositRateBps(startingPrice: bigint): number {
  if (startingPrice < 10_000_000n) return 500;
  if (startingPrice < 50_000_000n) return 1000;
  if (startingPrice < 150_000_000n) return 1500;
  return 2000;
}

/**
 * Computes deposit amount rounded up to the exact single integer VND dong.
 */
export function calculateDepositAmount(
  startingPrice: bigint,
  rateBps: number,
): bigint {
  if (rateBps <= 0) return 0n;
  return (startingPrice * BigInt(rateBps) + 9999n) / 10000n;
}
