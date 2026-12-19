export function formatIdr(amount: number | null | undefined, compact = false): string {
  const val = Number(amount ?? 0);
  if (compact) {
    const abs = Math.abs(val);
    const sign = val < 0 ? '-' : '';
    if (abs >= 1_000_000_000) {
      return `${sign}Rp ${(abs / 1_000_000_000).toLocaleString('id-ID', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      })} M`;
    }
    if (abs >= 1_000_000) {
      return `${sign}Rp ${(abs / 1_000_000).toLocaleString('id-ID', {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      })} Jt`;
    }
  }
  return `Rp ${Math.round(val).toLocaleString('id-ID')}`;
}

export function formatUsd(amount: number | null | undefined, digits = 2): string {
  const val = Number(amount ?? 0);
  const sign = val < 0 ? '-' : '';
  return `${sign}$${Math.abs(val).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
}

export function formatPct(val: number | null | undefined, digits = 1, showPlus = false): string {
  const num = Number(val ?? 0);
  const prefix = showPlus && num > 0 ? '+' : '';
  return `${prefix}${num.toFixed(digits)}%`;
}

export function formatCountdown(expiresAtIso: string): { text: string; secondsLeft: number; expired: boolean } {
  const diffMs = new Date(expiresAtIso).getTime() - Date.now();
  const secs = Math.max(0, Math.floor(diffMs / 1000));
  const mins = Math.floor(secs / 60);
  const rem = secs % 60;
  return {
    text: `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`,
    secondsLeft: secs,
    expired: secs <= 0,
  };
}
