export const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export type Fare = { source: string; provider: string; flight: string; departure: string; arrival: string; fare_inr: number; observed_at: string };
export type RunInfo = { id: string; started_at: string; status: string; fallback_used: boolean; age_seconds: number; stale: boolean };
export type Worker = { source: string; status: string; count?: number; error?: string | null };
export type Latest = { origin: string; dest: string; date: string; available: boolean; fares: Fare[]; run: RunInfo | null; workers: Worker[]; refreshing?: boolean };
export type Point = { ts: string; min: number };
export type Card = {
  origin: string; dest: string; date: string; days_ahead: number; available: boolean; min_fare?: number; median_fare?: number;
  cheapest_source?: string; cheapest_flight?: string; change_24h_pct?: number | null; run?: RunInfo; sparkline?: Point[];
};
export type Weight = { origin: string; dest: string; days_ahead: number; base_price: number; weight: number; share_pct: number };
export type IndexData = { hours: number; method?: string; weights?: Weight[]; series: { ts: string; value: number; n: number }[]; latest: number | null; change_pct: number | null; n_series: number; definition: string };
export type History = { series: { ts: string; min: number; median: number; max: number; n: number; fallback: boolean }[]; by_source: Record<string, Point[]> };
export type Analysis = {
  available: boolean; latest_min?: number; latest_median?: number; trend?: string | null; trend_pct_per_hour?: number | null;
  volatility_pct?: number | null; change_since_window_start_pct?: number | null; position_in_24h_range?: number | null;
  window_24h?: { low: number; high: number; span_hours: number; runs: number }; fallback_share_24h?: number;
  per_source_min?: { source: string; min: number }[]; departure_windows?: { window: string; cheapest: number | null; flights: number }[];
};

export async function get<T>(path: string, params?: Record<string, string | number | undefined>): Promise<T> {
  const qs = params ? "?" + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString() : "";
  const r = await fetch(`${API}${path}${qs}`, { cache: "no-store" });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  return r.json();
}

export async function post<T>(path: string, params?: Record<string, string>, body?: unknown): Promise<T> {
  const qs = params ? "?" + new URLSearchParams(params).toString() : "";
  const r = await fetch(`${API}${path}${qs}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  return r.json();
}


export async function del<T>(
  path: string,
  params?: Record<string, string>
): Promise<T> {
  const qs = params
    ? "?" + new URLSearchParams(params).toString()
    : "";

  const r = await fetch(`${API}${path}${qs}`, {
    method: "DELETE",
  });

  if (!r.ok) {
    throw new Error(
      (await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`
    );
  }

  return r.json();
}

export const inr = (n?: number | null) => (n == null ? "–" : "₹" + Math.round(n).toLocaleString("en-IN"));
export const pct = (n?: number | null) => (n == null ? "–" : `${n > 0 ? "+" : ""}${n.toFixed(1)}%`);
export const ageText = (s?: number) => (s == null ? "" : s < 90 ? "just now" : s < 5400 ? `${Math.round(s / 60)} min ago` : `${(s / 3600).toFixed(1)} h ago`);
