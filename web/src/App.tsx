import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  Blocker,
  ReviewRow,
  ReviewState,
  cancelReview,
  followReview,
  getReview,
  listReviews,
  submitReview,
  watchRejectedTokens,
} from "./api";
import { Costs } from "./Costs";

const RULES: Record<string, string> = {
  APPROVED_FOR_MERGE: "Neither agent holds a blocker or an open item.",
  APPROVED_WITH_OPEN_QUESTIONS: "No blocker survived the guardrails; open items remain.",
};

function rule(verdict: string | null): string {
  if (!verdict) return "No verdict: the review did not finish.";
  if (RULES[verdict]) return RULES[verdict];
  if (verdict.includes("MAX_ROUNDS")) return "A blocker held through the last round.";
  if (verdict.includes("AGENT_FAILURE")) return "An agent failed; the review fails closed.";
  if (verdict.includes("INPUT")) return "The input was refused before any model call.";
  return "A person must review this change.";
}

export const SETTLE_MS = 600;

function useSettled<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

const LOOPBACK = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
const tokenStore = LOOPBACK ? localStorage : sessionStorage;

function useToken(): [string, (t: string) => void, string] {
  const [typed, setTyped] = useState(() => tokenStore.getItem("llmorch-token") ?? "");
  const token = useSettled(typed, SETTLE_MS);
  useEffect(() => tokenStore.setItem("llmorch-token", token), [token]);
  return [typed, (t: string) => setTyped(t.trim()), token];
}

function usePage(): [string, (p: string) => void] {
  const [page, setPage] = useState(() => (location.hash === "#costs" ? "costs" : "reviews"));
  const go = (p: string) => {
    location.hash = p === "costs" ? "costs" : "";
    setPage(p);
  };
  return [page, go];
}

export function App() {
  const [typed, setTyped, token] = useToken();
  const [page, setPage] = usePage();
  const [tokenError, setTokenError] = useState<string | null>(null);
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(() => {
    if (!token || page !== "reviews") return;
    listReviews(token)
      .then((r) => {
        setRows(r);
        setError(null);
      })
      .catch((e: ApiError) => setError(e.status === 401 ? null : `${e.status}: ${e.message}`));
  }, [token, page]);

  useEffect(() => {
    setTokenError(null);
    if (!token) return;
    watchRejectedTokens((message) => setTokenError(`Token rejected: ${message}`));
    listReviews(token, 1).catch(() => undefined);
    return () => watchRejectedTokens(null);
  }, [token]);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 5000);
    return () => clearInterval(timer);
  }, [refresh]);

  return (
    <main>
      <header>
        <nav>
          {["reviews", "costs"].map((p) => (
            <button key={p} className={p === page ? "chosen" : ""} onClick={() => setPage(p)}>
              {p === "costs" ? "Costs" : "Reviews"}</button>
          ))}
        </nav>
        <input
          type="password"
          placeholder="Bearer token (python -m mcp_server token add)"
          aria-invalid={tokenError !== null}
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
        {tokenError && <span className="error token-error" role="alert">{tokenError}</span>}
      </header>
      {page === "costs" && <Costs token={token} />}
      {page === "reviews" && error && <p className="error">{error}</p>}
      {page === "reviews" && <div className="layout">
        <section>
          <Submit token={token} onSubmitted={(id) => { setSelected(id); refresh(); }} />
          <table>
            <thead>
              <tr><th>Review</th><th>Status</th><th>Verdict</th><th>Time (UTC)</th></tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.record_id} className={r.record_id === selected ? "selected" : ""}
                    onClick={() => setSelected(r.record_id)}>
                  <td title={r.proposal}>{r.record_id.slice(-6)}</td>
                  <td>{r.status}</td>
                  <td>{r.final_verdict ?? ""}</td>
                  <td>{r.time_utc?.slice(0, 19).replace("T", " ") ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
        {selected && <Detail key={selected} token={token} id={selected} onChange={refresh} />}
      </div>}
    </main>
  );
}

function Submit({ token, onSubmitted }: { token: string; onSubmitted: (id: string) => void }) {
  const [proposal, setProposal] = useState("");
  const [diff, setDiff] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const send = () =>
    submitReview(token, proposal, diff)
      .then((s) => {
        setMessage(null);
        onSubmitted(s.record_id);
      })
      .catch((e: ApiError) => setMessage(`${e.status}: ${e.message}`));
  return (
    <details>
      <summary>Submit a review</summary>
      <input placeholder="What the change does and why" value={proposal}
             onChange={(e) => setProposal(e.target.value)} />
      <textarea placeholder="Unified diff" rows={8} value={diff}
                onChange={(e) => setDiff(e.target.value)} />
      <button disabled={!token || !proposal || !diff} onClick={send}>Submit</button>
      {message && <p className="error">{message}</p>}
    </details>
  );
}

function Detail({ token, id, onChange }: { token: string; id: string; onChange: () => void }) {
  const [state, setState] = useState<ReviewState | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    followReview(token, id, (s, done) => {
      setState(s);
      if (done) {
        getReview(token, id).then(setState).catch(() => undefined);
        onChange();
      }
    }, abort.signal).catch((e: Error) => {
      if (!abort.signal.aborted) setError(e.message);
    });
    return () => abort.abort();
  }, [token, id, onChange]);

  if (error) return <section className="error">{error}</section>;
  if (!state) return <section>Loading {id}</section>;
  const live = state.status === "queued" || state.status === "running";
  const history = state.record?.outputs?.round_history ?? [];
  const evidence: Blocker[] = history[history.length - 1]?.reviewer?.blocker_evidence ?? [];
  const reviewer = state.findings?.reviewer;
  return (
    <section className="detail">
      <h2>{state.record_id}</h2>
      <p>
        <strong>{state.status}</strong>
        {live && state.round ? ` round ${state.round}, ${state.agent}` : ""}
        {state.queue_position ? `, position ${state.queue_position} in the queue` : ""}
      </p>
      {live && (
        <button onClick={() => cancelReview(token, id).then(setState).catch(
          (e: ApiError) => setError(e.message))}>Cancel</button>
      )}
      {!live && (
        <>
          <p className="verdict">{state.final_verdict ?? "no verdict"}</p>
          <p>{rule(state.final_verdict)}</p>
        </>
      )}
      {state.notes?.map((n) => <p key={n} className="note">{n}</p>)}
      {reviewer && (
        <>
          <h3>Blockers ({reviewer.blockers.length})</h3>
          {reviewer.blockers.map((b, i) => (
            <div key={i} className="blocker">
              <p>{evidence[i]?.claim ?? b}</p>
              {evidence[i]?.quote && (
                <pre title={evidence[i]?.file}>{evidence[i]?.file}{"\n"}{evidence[i]?.quote}</pre>
              )}
            </div>
          ))}
          <h3>Open items</h3>
          <ul>
            {[...reviewer.questions, ...(state.findings?.engineer.concerns ?? [])].map((q, i) => (
              <li key={i}>{q}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
