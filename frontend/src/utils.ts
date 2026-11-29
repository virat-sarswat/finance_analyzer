export function money(x: number | null | undefined): string {
  if (x === null || x === undefined || Number.isNaN(x)) return "-";
  const sign = x < 0 ? "-" : "";
  return `${sign}$${Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtMonth(m: string): string {
  const [y, mo] = m.split("-");
  if (!y || !mo) return m;
  const d = new Date(Number(y), Number(mo) - 1, 1);
  return d.toLocaleDateString(undefined, { month: "short", year: "numeric" });
}

export const CHART_COLORS = ["#5b8cff", "#3ecf8e", "#f4b740", "#ff6b6b", "#c792ea", "#4fd1c5", "#f78fb3", "#a3e635"];

export const STALE_DATA_THRESHOLD_DAYS = 7;

export function formatDurationDays(days: number): string {
  if (days < 30) return `${days}d`;
  if (days < 365) {
    const months = Math.floor(days / 30);
    const remDays = days % 30;
    return remDays > 0 ? `${months}mo ${remDays}d` : `${months}mo`;
  }
  const years = Math.floor(days / 365);
  const remMonths = Math.floor((days % 365) / 30);
  return remMonths > 0 ? `${years}y ${remMonths}mo` : `${years}y`;
}

export function getDataStaleness(dateRange: unknown, now = new Date()): { days: number; label: string; endDate: string } | null {
  const match = String(dateRange ?? "").match(/(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) return null;
  const end = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const days = Math.round((today.getTime() - end.getTime()) / 86_400_000);
  if (days <= STALE_DATA_THRESHOLD_DAYS) return null;
  return {
    days,
    label: formatDurationDays(days),
    endDate: match[0],
  };
}
