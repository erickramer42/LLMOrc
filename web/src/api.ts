export type Status = "queued" | "running" | "done" | "failed" | "lost" | "canceled";

export interface ReviewRow {
  record_id: string;
  status: Status;
  final_verdict: string | null;
  time_utc: string | null;
  proposal?: string;
}

export interface Blocker {
  claim?: string;
  file?: string;
  quote?: string;
}

export interface ReviewState {
  record_id: string;
  status: Status;
  final_verdict: string | null;
  round?: number | null;
  agent?: string | null;
  queue_position?: number | null;
  notes?: string[];
  findings?: {
    reviewer: { blockers: string[]; questions: string[]; nits: string[] };
    engineer: { blockers: string[]; concerns: string[]; questions: string[] };
  };
  rounds_completed?: number;
  judge_version?: string;
  record?: {
    outputs?: { round_history?: { reviewer?: { blocker_evidence?: Blocker[] } }[] };
  };
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

let onRejected: ((message: string) => void) | null = null;

export function watchRejectedTokens(listener: ((message: string) => void) | null): void {
  onRejected = listener;
}

async function call<T>(token: string, path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const message = String(body.detail ?? res.statusText);
    if (res.status === 401) onRejected?.(message);
    throw new ApiError(res.status, message);
  }
  return body as T;
}

export const listReviews = (token: string, limit = 50) =>
  call<{ reviews: ReviewRow[] }>(token, `/reviews?limit=${limit}`).then((b) => b.reviews);

export const getReview = (token: string, id: string) =>
  call<ReviewState>(token, `/reviews/${id}?record=true`);

export const submitReview = (token: string, proposal: string, diff: string) =>
  call<ReviewState>(token, "/reviews", { method: "POST", body: JSON.stringify({ proposal, diff }) });

export const cancelReview = (token: string, id: string) =>
  call<ReviewState>(token, `/reviews/${id}/cancel`, { method: "POST" });

export async function followReview(
  token: string,
  id: string,
  onState: (state: ReviewState, done: boolean) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`/api/reviews/${id}/events`, {
    headers: { Authorization: `Bearer ${token}` },
    signal,
  });
  if (!res.ok || !res.body) {
    if (res.status === 401) onRejected?.(res.statusText);
    throw new ApiError(res.status, res.statusText);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    let end: number;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const name = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (name && data) {
        onState(JSON.parse(data) as ReviewState, name === "done");
      }
    }
  }
}

export interface PoolDay {
  day: string;
  spent_usd: number;
  reads: number;
  by_side: Record<string, number>;
  stage: string | null;
}

export interface ModelRow {
  model: string;
  side: string;
  reads: number;
  not_done: number;
  cost_usd: number;
  usd_per_read: number;
}

export interface WorkerRow {
  worker: string;
  done: number;
  failed: number;
  withdrawn: number;
  other: number;
}

export interface Spread {
  n: number;
  median_minutes: number | null;
  p90_minutes: number | null;
}

export interface Saving {
  measure: string;
  kind: string;
  value: number;
  unit: string;
  against: number | null;
  against_label: string | null;
  sample: string;
  result: string;
  measurement: string;
}

export interface CostView {
  project: string;
  days: number;
  as_of: string;
  pool: {
    cap: { daily_usd: number; light_overflow_usd: number } | null;
    days: PoolDay[];
    by_model: ModelRow[];
    spent_usd: number;
    reads: number;
    done_reads: number;
    median_usd_per_done_read: number | null;
  };
  board: {
    reads_per_day: { day: string; by_family: Record<string, number> }[];
    reads_by_worker: WorkerRow[];
    time_to_claim: { all: Spread; by_worker: Record<string, Spread>; open_now: Spread };
  };
  savings: Saving[];
  saved: {
    estimate: boolean;
    per_day: { day: string; free_reads: number; saved_usd: number | null }[];
    free_reads: number;
    total_usd: number | null;
    basis: { median_usd_per_done_pool_read: number | null; pool_reads_priced: number; text: string };
  };
}

export interface UsageRow {
  day?: string;
  session?: string;
  project?: string;
  first_day?: string;
  calls: number;
  input: number;
  cache_write_5m: number;
  cache_write_1h: number;
  cache_read: number;
  output: number;
  estimate_usd: number;
  unpriced_calls: number;
}

export interface SessionView {
  days: number;
  as_of: string;
  label: string;
  folder: string;
  transcripts: number;
  per_day: UsageRow[];
  top_sessions: UsageRow[];
  sessions: number;
}

export interface ProjectList {
  projects: { name: string; pool: boolean }[];
  default: string | null;
}

export const getProjects = (token: string) => call<ProjectList>(token, "/projects");

export const getCosts = (token: string, project: string, days: number) =>
  call<CostView>(token, `/costs?project=${encodeURIComponent(project)}&days=${days}`);

export const getSessionCosts = (token: string, days: number) =>
  call<SessionView>(token, `/costs/sessions?days=${days}`);
