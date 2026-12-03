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

async function call<T>(token: string, path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new ApiError(res.status, String(body.detail ?? res.statusText));
  }
  return body as T;
}

export const listReviews = (token: string) =>
  call<{ reviews: ReviewRow[] }>(token, "/reviews?limit=50").then((b) => b.reviews);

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
