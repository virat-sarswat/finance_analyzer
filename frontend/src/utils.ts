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
