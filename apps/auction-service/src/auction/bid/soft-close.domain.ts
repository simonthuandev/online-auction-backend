export interface SoftCloseInput {
  now: Date | string;
  endTime: Date | string;
  softCloseWindowSeconds?: number | null;
  softCloseExtendSeconds?: number | null;
  extensionCount?: number | null;
  maxExtensions?: number | null;
}

export interface SoftCloseResult {
  extended: boolean;
  nextEndTime: Date;
  nextExtensionCount: number;
}

/**
 * Pure anti-sniping (soft-close) extension rule:
 * When a valid bid lands within the final `softCloseWindowSeconds` of an auction
 * and `extensionCount < maxExtensions`, extend `endTime` to `max(endTime, now + softCloseExtendSeconds)`.
 */
export function computeSoftCloseExtension(
  input: SoftCloseInput,
): SoftCloseResult {
  const nowDate = input.now instanceof Date ? input.now : new Date(input.now);
  const endDate =
    input.endTime instanceof Date ? input.endTime : new Date(input.endTime);

  const windowSec = Math.max(0, Number(input.softCloseWindowSeconds ?? 0));
  const extendSec = Math.max(0, Number(input.softCloseExtendSeconds ?? 0));
  const currentCount = Math.max(0, Number(input.extensionCount ?? 0));
  const maxCount = Math.max(0, Number(input.maxExtensions ?? 10));

  if (windowSec <= 0 || extendSec <= 0 || currentCount >= maxCount) {
    return {
      extended: false,
      nextEndTime: endDate,
      nextExtensionCount: currentCount,
    };
  }

  const remainingMs = endDate.getTime() - nowDate.getTime();
  if (remainingMs <= 0 || remainingMs > windowSec * 1000) {
    return {
      extended: false,
      nextEndTime: endDate,
      nextExtensionCount: currentCount,
    };
  }

  const candidateEnd = new Date(nowDate.getTime() + extendSec * 1000);
  if (candidateEnd.getTime() <= endDate.getTime()) {
    return {
      extended: false,
      nextEndTime: endDate,
      nextExtensionCount: currentCount,
    };
  }

  return {
    extended: true,
    nextEndTime: candidateEnd,
    nextExtensionCount: currentCount + 1,
  };
}
