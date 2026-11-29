import axios from "axios";

const api = axios.create({ baseURL: "/api" });

export interface JobStatus {
  status: "running" | "completed" | "failed";
  started_at: string;
  finished_at: string | null;
  error: string | null;
  result: unknown;
}

// The shapes below intentionally use loose typing for deeply-nested
// aggregate fields (category/merchant/monthly dicts) -- they mirror
// finance_analyzer/cli.py's summary_payload exactly, but re-declaring
// every nested key here would drift out of sync with the Python side.
export interface RecurringCharge {
  merchant: string;
  months_seen: number;
  average_amount: number;
  total_amount: number;
  first_amount: number;
  latest_amount: number;
  pct_change_first_to_latest: number;
  monthly_amounts: Record<string, number>;
  cadence: "monthly" | "annual" | "irregular";
  amount_pattern: "fixed" | "variable";
  last_occurrence_date: string;
  is_active: boolean;
}

export interface ManualAsset {
  id: string;
  name: string;
  value: number;
  as_of_date: string;
  notes?: string;
}

export interface HealthScoreComponent {
  score: number;
}

export interface FinancialHealthScore {
  overall_score: number | null;
  label: string;
  trailing_months: string[];
  components: {
    savings_rate?: HealthScoreComponent & { avg_savings_rate_pct: number };
    emergency_fund?: HealthScoreComponent & { months_covered: number };
    debt_load?: HealthScoreComponent & { months_of_typical_charges_owed: number };
    spend_stability?: HealthScoreComponent & { coefficient_of_variation: number };
  };
}

export interface FinancialSummary {
  metadata: Record<string, unknown>;
  breakdown_by_institution: Record<string, { account_type: string; total_transactions: number; total_inflow: number; total_outflow: number; spending_by_category: Record<string, number> }>;
  starting_balances: Record<string, { starting_balance?: number; as_of_date?: string; estimated_current_balance?: number; actual_current_balance?: number; actual_current_balance_as_of?: string; latest_statement_date?: string; latest_statement_source_file?: string }>;
  investment_balances: Record<string, { value: number; as_of_date: string; starting_value?: number; starting_as_of_date?: string }>;
  investment_balance_by_month: Record<string, Record<string, number>>;
  collective_balance_by_month: Record<string, number>;
  collective_liabilities_by_month: Record<string, number>;
  monthly_cash_flow: Record<string, { income: number; other_inflow_unclassified: number; total_inflow: number; outflow: number; net_surplus: number; savings_rate_pct: number | null }>;
  financial_health_score: FinancialHealthScore;
  category_spending_by_month: Record<string, Record<string, number>>;
  category_totals_all_time: Record<string, number>;
  top_spending_merchants: Record<string, number>;
  credit_card_balance_alerts: { month: string; status: string; confirmed: boolean; cumulative_unpaid_balance: number; interest_charged: number | null; carried_over_from_prior_cycle: number | null }[];
  likely_recurring_charges: RecurringCharge[];
  stale_accounts: { account_alias: string; account_type: string; last_activity_date: string; days_stale: number; threshold_days: number }[];
}

export interface AiSummary {
  category_totals_all_time: Record<string, number>;
  category_spending_by_month: Record<string, Record<string, number>>;
  top_spending_merchants: Record<string, number>;
  likely_recurring_charges: RecurringCharge[];
  category_changes: { merchant: string; old_category: string; new_category: string; transaction_count: number; total_amount: number }[];
}

export interface BalanceAnchor {
  anchor_date: string;
  anchor_balance: number;
  anchor_type: string;
  extrapolated_backward: boolean;
}

export interface PeriodBalances {
  start_date: string;
  end_date: string;
  anchors: Record<string, BalanceAnchor>;
  period_opening_balance: Record<string, number | null>;
  monthly_summary: Record<string, Record<string, { start_balance: number | null; end_balance: number | null }>>;
  daily_balances: Record<string, Record<string, number | null>>;
}

export interface InvestmentWindowAccount {
  start_value: number | null;
  start_as_of: string | null;
  end_value: number | null;
  end_as_of: string | null;
  net_change: number | null;
}

export interface SpendingHabits {
  total_spend: number;
  category_totals: Record<string, number>;
  top_merchants: Record<string, number>;
  monthly_spend: Record<string, number>;
  recurring_charges: { merchant: string; months_seen: number; average_amount: number; total_amount: number }[];
}

export interface BalanceReportResponse {
  period: PeriodBalances;
  credit_period: PeriodBalances;
  credit_habits: SpendingHabits;
  all_habits?: SpendingHabits;
  investments?: {
    accounts: Record<string, InvestmentWindowAccount>;
    total_start: number | null;
    total_end: number | null;
    net_change: number | null;
  };
  moved_to_investments?: number;
  investment_transfers?: {
    date: string;
    institution: string;
    merchant: string;
    amount: number;
  }[];
}

export interface TransactionRow {
  Date: string;
  Account_Alias: string;
  Account_Type: string;
  Category: string;
  Merchant: string;
  Memo: string;
  Amount: number;
  Month_Year: string;
  Is_Income: boolean;
  Is_Transfer: boolean;
}

export interface TransactionsResponse {
  total: number;
  page: number;
  page_size: number;
  rows: TransactionRow[];
}

export const getSummary = () => api.get<FinancialSummary>("/summary").then((r) => r.data);
export const getSummaryAi = () => api.get<AiSummary>("/summary-ai").then((r) => r.data);

export const getBalanceReport = (start: string, end: string) =>
  api.get<BalanceReportResponse>("/balance-report", { params: { start, end } }).then((r) => r.data);

export const getTransactions = (params: { page?: number; page_size?: number; category?: string; search?: string; start?: string; end?: string; source?: string }) =>
  api.get<TransactionsResponse>("/transactions", { params }).then((r) => r.data);

export const triggerRun = () => api.post<{ job_id: string }>("/run").then((r) => r.data);
export const triggerCategorizeAi = () => api.post<{ job_id: string }>("/categorize-ai").then((r) => r.data);
export const getJob = (jobId: string) => api.get<JobStatus>(`/jobs/${jobId}`).then((r) => r.data);

export const getManualAssets = () => api.get<ManualAsset[]>("/manual-assets").then((r) => r.data);
export const createManualAsset = (payload: Omit<ManualAsset, "id">) =>
  api.post<ManualAsset>("/manual-assets", payload).then((r) => r.data);
export const updateManualAsset = (id: string, payload: Partial<Omit<ManualAsset, "id">>) =>
  api.put<ManualAsset>(`/manual-assets/${id}`, payload).then((r) => r.data);
export const deleteManualAsset = (id: string) =>
  api.delete<{ ok: boolean }>(`/manual-assets/${id}`).then((r) => r.data);

export const uploadFiles = (files: File[]) => {
  const form = new FormData();
  files.forEach((f) => form.append("files", f));
  return api.post<{ saved: string[] }>("/upload", form, {
    headers: { "Content-Type": "multipart/form-data" },
  }).then((r) => r.data);
};

export default api;
