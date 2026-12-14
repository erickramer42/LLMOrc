import { useEffect, useState } from "react";
import {
  ApiError,
  CostView,
  ProjectList,
  SessionView,
  Spread,
  getCosts,
  getProjects,
  getSessionCosts,
} from "./api";

const SIDES: { key: string; label: string }[] = [
  { key: "single", label: "One reader" },
  { key: "A", label: "Side A" },
  { key: "B", label: "Side B" },
];
const RANGES = [7, 14, 30];

const usd = (n: number) => `$${n.toFixed(2)}`;
const tokens = (n: number) =>
  n >= 1e9 ? `${(n / 1e9).toFixed(2)}B` : n >= 1e6 ? `${(n / 1e6).toFixed(1)}M`
    : n >= 1e3 ? `${(n / 1e3).toFixed(0)}K` : `${n}`;
const minutes = (n: number | null) => (n === null ? "none" : `${n} min`);

function explain(e: ApiError): string | null {
  if (e.status === 401) return null;
  if (e.status === 403) return "This token has no admin scope; the Costs page needs one (token add --scope admin).";
  return `${e.status}: ${e.message}`;
}

interface Segment {
  key: string;
  label: string;
  value: number;
}

interface Column {
  label: string;
  title: string;
  segments: Segment[];
}

interface Rule {
  value: number;
  label: string;
}

const RULE_SCALE = 4;

function niceMax(top: number): number {
  if (top <= 0) return 1;
  const step = 10 ** Math.floor(Math.log10(top));
  return Math.ceil(top / step) * step;
}

function StackedBars({ columns, rules = [], format, name }: {
  columns: Column[];
  rules?: Rule[];
  format: (n: number) => string;
  name: string;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const width = 640;
  const height = 220;
  const pad = { left: 52, right: 96, top: 10, bottom: 26 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const totals = columns.map((c) => c.segments.reduce((s, g) => s + g.value, 0));
  const dataTop = Math.max(...totals, 0);
  const onScale = rules.filter((r) => dataTop === 0 || r.value <= RULE_SCALE * dataTop);
  const offScale = rules.filter((r) => !onScale.includes(r));
  const top = niceMax(Math.max(dataTop, ...onScale.map((r) => r.value)) * 1.05);
  const y = (v: number) => pad.top + plotH - (v / top) * plotH;
  const slot = plotW / Math.max(columns.length, 1);
  const barW = Math.max(4, Math.min(32, slot - 6));
  const every = Math.ceil(columns.length / 10);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => t * top);
  const shown = hover === null ? null : columns[hover];
  return (
    <div className="chart" onPointerLeave={() => setHover(null)}>
      <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={name}>
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid" x1={pad.left} x2={pad.left + plotW} y1={y(t)} y2={y(t)} />
            <text className="tick" x={pad.left - 6} y={y(t) + 4} textAnchor="end">{format(t)}</text>
          </g>
        ))}
        {columns.map((c, i) => {
          const x = pad.left + i * slot + (slot - barW) / 2;
          let base = 0;
          const filled = c.segments.filter((g) => g.value > 0);
          return (
            <g key={c.title} className={hover === i ? "lifted" : ""}>
              {filled.map((g, j) => {
                const y0 = y(base);
                base += g.value;
                const h = Math.max(0, y0 - y(base) - (j < filled.length - 1 ? 2 : 0));
                const r = j === filled.length - 1 ? Math.min(4, h, barW / 2) : 0;
                const yt = y0 - h;
                return (
                  <path key={g.key} className={`fill-${g.key}`}
                        d={`M${x},${y0} V${yt + r} Q${x},${yt} ${x + r},${yt} H${x + barW - r}
                            Q${x + barW},${yt} ${x + barW},${yt + r} V${y0} Z`} />
                );
              })}
              {i % every === 0 && (
                <text className="tick" x={x + barW / 2} y={height - 8} textAnchor="middle">{c.label}</text>
              )}
              <rect className="hit" x={pad.left + i * slot} y={pad.top} width={slot} height={plotH}
                    tabIndex={0} aria-label={`${c.title}: ${format(totals[i])}`}
                    onPointerMove={() => setHover(i)} onFocus={() => setHover(i)}
                    onBlur={() => setHover(null)} />
            </g>
          );
        })}
        {onScale.map((r) => (
          <g key={r.label}>
            <line className="rule" x1={pad.left} x2={pad.left + plotW} y1={y(r.value)} y2={y(r.value)} />
            <text className="tick" x={pad.left + plotW + 4} y={y(r.value) + 4}>{r.label}</text>
          </g>
        ))}
        <line className="axis" x1={pad.left} x2={pad.left + plotW} y1={y(0)} y2={y(0)} />
      </svg>
      {offScale.length > 0 && (
        <p className="note">Above this chart's scale: {offScale.map((r) => r.label).join(", ")}.</p>
      )}
      {shown && hover !== null && (
        <div className="tooltip" style={{ left: `${((pad.left + (hover + 0.5) * slot) / width) * 100}%` }}>
          <div className="tip-title">{shown.title}</div>
          <div><strong>{format(totals[hover])}</strong> total</div>
          {shown.segments.length > 1 && shown.segments.map((g) => (
            <div key={g.key}><span className={`key key-${g.key}`} /> <strong>{format(g.value)}</strong> {g.label}</div>
          ))}
        </div>
      )}
    </div>
  );
}

function Legend({ keys }: { keys: { key: string; label: string }[] }) {
  return (
    <p className="legend">
      {keys.map((k) => (
        <span key={k.key}><span className={`swatch fill-${k.key}`} />{k.label}</span>
      ))}
    </p>
  );
}

function SpreadCells({ spread }: { spread: Spread }) {
  return (
    <>
      <td className="num">{spread.n}</td>
      <td className="num">{minutes(spread.median_minutes)}</td>
      <td className="num">{minutes(spread.p90_minutes)}</td>
    </>
  );
}

const FAMILY_SLOTS = 5;

function familyColumns(view: CostView): { columns: Column[]; legend: { key: string; label: string }[] } {
  const totals: Record<string, number> = {};
  for (const d of view.board.reads_per_day) {
    for (const [family, n] of Object.entries(d.by_family)) totals[family] = (totals[family] ?? 0) + n;
  }
  const ranked = Object.keys(totals).sort((a, b) => totals[b] - totals[a] || a.localeCompare(b));
  const slot = (family: string) => {
    const i = ranked.indexOf(family);
    return i < FAMILY_SLOTS ? `f${i}` : `f${FAMILY_SLOTS}`;
  };
  const legend = ranked.slice(0, FAMILY_SLOTS).map((f, i) => ({ key: `f${i}`, label: f }));
  if (ranked.length > FAMILY_SLOTS) legend.push({ key: `f${FAMILY_SLOTS}`, label: "other workers" });
  const columns: Column[] = view.board.reads_per_day.map((d) => ({
    label: d.day.slice(5),
    title: `${d.day}: ${Object.values(d.by_family).reduce((s, n) => s + n, 0)} reads done`,
    segments: legend.map((g) => ({
      key: g.key,
      label: g.label,
      value: Object.entries(d.by_family)
        .filter(([family]) => slot(family) === g.key)
        .reduce((s, [, n]) => s + n, 0),
    })),
  }));
  return { columns, legend };
}

function Pool({ view }: { view: CostView }) {
  const { pool, board } = view;
  const cap = pool.cap;
  const sides = SIDES.filter((s) => pool.days.some((d) => d.by_side[s.key]));
  const columns: Column[] = pool.days.map((d) => ({
    label: d.day.slice(5),
    title: `${d.day}: ${d.reads} reads${d.stage ? `, ${d.stage}` : ""}`,
    segments: sides.map((s) => ({ key: s.key, label: s.label, value: d.by_side[s.key] ?? 0 })),
  }));
  const rules: Rule[] = cap
    ? [{ value: cap.daily_usd, label: `cap ${usd(cap.daily_usd)}` },
       ...(cap.light_overflow_usd
         ? [{ value: cap.daily_usd + cap.light_overflow_usd,
              label: `light to ${usd(cap.daily_usd + cap.light_overflow_usd)}` }]
         : [])]
    : [];
  const today = pool.days[pool.days.length - 1];
  const topPerRead = Math.max(...pool.by_model.map((m) => m.usd_per_read), 0.01);
  const topDone = Math.max(...board.reads_by_worker.map((w) => w.done), 1);
  const { columns: readColumns, legend: readLegend } = familyColumns(view);
  const { saved } = view;
  const savedColumns: Column[] = saved.per_day.map((d) => ({
    label: d.day.slice(5),
    title: `${d.day}: ${d.free_reads} free reads`,
    segments: [{ key: "single", label: "estimated saved", value: d.saved_usd ?? 0 }],
  }));
  return (
    <>
      <div className="tiles">
        <div className="tile"><span className="tile-value">{usd(today?.spent_usd ?? 0)}</span>
          spent today{cap ? ` of ${usd(cap.daily_usd)}` : ""}{today?.stage ? `, ${today.stage}` : ""}</div>
        <div className="tile"><span className="tile-value">{usd(pool.spent_usd)}</span>
          over {view.days} days, {pool.reads} reads</div>
        <div className="tile"><span className="tile-value">
          {pool.reads ? usd(pool.spent_usd / pool.reads) : "none"}</span> per read</div>
        <div className="tile"><span className="tile-value">
          {minutes(board.time_to_claim.all.median_minutes)}</span> median time to claim</div>
        <div className="tile"><span className="tile-value">
          {saved.total_usd === null ? "none" : `~${usd(saved.total_usd)}`}</span>
          estimated saved by {saved.free_reads} free reads</div>
      </div>

      <h2 id="spend">Pool spend per day</h2>
      {sides.length > 1 && <Legend keys={sides} />}
      <StackedBars name="Pool spend per day against the cap" columns={columns} rules={rules}
                   format={(n) => `$${Math.round(n)}`} />
      {!cap && <p className="note">No pool in projects.json for {view.project}: no cap shown.</p>}

      <h2 id="reads">Reads done per day by worker</h2>
      <Legend keys={readLegend} />
      <StackedBars name="Reads done per day by worker family" columns={readColumns}
                   format={(n) => `${Math.round(n)}`} />

      <h2 id="saved">Estimated saved per day (an estimate, not a bill)</h2>
      <p className="note">{saved.basis.text}.{" "}
        {saved.basis.median_usd_per_done_pool_read === null
          ? `The pool has no done read in the last ${view.days} days to price against, so no dollars are shown.`
          : `Basis: median ${usd(saved.basis.median_usd_per_done_pool_read)} per done pool read over `
            + `${saved.basis.pool_reads_priced} reads.`}</p>
      <StackedBars name="Estimated saved per day" columns={savedColumns}
                   format={(n) => `$${Number(n.toFixed(1))}`} />

      <h2 id="per-read">Dollars per read by model</h2>
      <table>
        <thead><tr><th>Model</th><th>Reader</th><th className="num">Reads</th>
          <th className="num">Not done</th><th className="num">Spent</th><th>Per read</th></tr></thead>
        <tbody>
          {pool.by_model.map((m) => (
            <tr key={`${m.model}-${m.side}`}>
              <td>{m.model}</td>
              <td>{SIDES.find((s) => s.key === m.side)?.label ?? m.side}</td>
              <td className="num">{m.reads}</td><td className="num">{m.not_done}</td>
              <td className="num">{usd(m.cost_usd)}</td>
              <td><span className="inline-bar fill-single"
                        style={{ width: `${(m.usd_per_read / topPerRead) * 8}rem` }} /> {usd(m.usd_per_read)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2 id="workers">Reads by worker</h2>
      <table>
        <thead><tr><th>Worker</th><th>Done</th><th className="num">Failed</th>
          <th className="num">Withdrawn</th><th className="num">Other</th></tr></thead>
        <tbody>
          {board.reads_by_worker.map((w) => (
            <tr key={w.worker}>
              <td>{w.worker}</td>
              <td><span className="inline-bar fill-single" style={{ width: `${(w.done / topDone) * 8}rem` }} /> {w.done}</td>
              <td className="num">{w.failed}</td><td className="num">{w.withdrawn}</td>
              <td className="num">{w.other}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h2 id="claim">Time to first claim</h2>
      <table>
        <thead><tr><th>First claimed by</th><th className="num">Tasks</th>
          <th className="num">Median</th><th className="num">p90</th></tr></thead>
        <tbody>
          {Object.entries(board.time_to_claim.by_worker).map(([worker, spread]) => (
            <tr key={worker}><td>{worker}</td><SpreadCells spread={spread} /></tr>
          ))}
          <tr className="total"><td>All</td><SpreadCells spread={board.time_to_claim.all} /></tr>
          <tr><td>Open now, waiting so far</td><SpreadCells spread={board.time_to_claim.open_now} /></tr>
        </tbody>
      </table>

      <h2 id="savings">Measured savings and baselines (ADR-0002)</h2>
      <table>
        <thead><tr><th>Figure</th><th className="num">Value</th><th>Against</th><th>Sample</th>
          <th>Result</th></tr></thead>
        <tbody>
          {view.savings.map((s) => (
            <tr key={s.measure} title={s.measurement}>
              <td>{s.measure} <span className="note">({s.kind})</span></td>
              <td className="num">{s.value.toLocaleString()} {s.unit}</td>
              <td>{s.against === null ? "" : `${s.against.toLocaleString()} ${s.unit}, ${s.against_label}`}</td>
              <td>{s.sample}</td><td>{s.result}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function Sessions({ token, days }: { token: string; days: number }) {
  const [view, setView] = useState<SessionView | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setError(null);
    getSessionCosts(token, days)
      .then((v) => live && setView(v))
      .catch((e: ApiError) => live && setError(explain(e) ?? "needs a valid token"));
    return () => {
      live = false;
    };
  }, [token, days]);
  if (error) return <p className="note">Session usage: {error}</p>;
  if (!view) return <p className="note">Loading session usage</p>;
  if (!view.sessions) {
    return <p className="note">No session calls in this range: {view.transcripts} transcripts
      found in {view.folder} and the project folders directly under it.</p>;
  }
  const columns: Column[] = view.per_day.map((d) => ({
    label: (d.day ?? "").slice(5),
    title: `${d.day}: ${d.calls} calls`,
    segments: [{ key: "single", label: "estimate", value: d.estimate_usd }],
  }));
  const unpriced = view.per_day.reduce((s, d) => s + d.unpriced_calls, 0);
  return (
    <>
      <p className="note">{view.label}: list prices per token, no plan or discount. {view.sessions} sessions.
        {unpriced ? ` ${unpriced} calls of an unlisted model are not priced.` : ""}</p>
      <StackedBars name="Session usage per day, list-price estimate" columns={columns}
                   format={(n) => `$${Math.round(n)}`} />
      <table>
        <thead><tr><th>Day</th><th className="num">Calls</th><th className="num">Cache read</th>
          <th className="num">Cache write</th><th className="num">Output</th><th className="num">Estimate</th></tr></thead>
        <tbody>
          {view.per_day.map((d) => (
            <tr key={d.day}><td>{d.day}</td><td className="num">{d.calls}</td>
              <td className="num">{tokens(d.cache_read)}</td>
              <td className="num">{tokens(d.cache_write_5m + d.cache_write_1h)}</td>
              <td className="num">{tokens(d.output)}</td><td className="num">{usd(d.estimate_usd)}</td></tr>
          ))}
        </tbody>
      </table>
      <h3>Costliest sessions</h3>
      <table>
        <thead><tr><th>Session</th><th>Project</th><th>First day</th><th className="num">Calls</th>
          <th className="num">Estimate</th></tr></thead>
        <tbody>
          {view.top_sessions.map((s) => (
            <tr key={s.session}><td title={s.session}>{s.session?.slice(0, 8)}</td><td>{s.project}</td><td>{s.first_day}</td>
              <td className="num">{s.calls}</td><td className="num">{usd(s.estimate_usd)}</td></tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

export function Costs({ token }: { token: string }) {
  const [project, setProject] = useState(() => sessionStorage.getItem("llmorch-project") ?? "");
  const [projects, setProjects] = useState<ProjectList | null>(null);
  const [days, setDays] = useState(14);
  const [view, setView] = useState<CostView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setProjects(null);
    if (!token) return;
    let live = true;
    getProjects(token)
      .then((list) => {
        if (!live) return;
        setProjects(list);
        setProject((now) => (list.projects.some((p) => p.name === now) ? now : list.default ?? ""));
        setError(null);
      })
      .catch((e: ApiError) => live && setError(explain(e)));
    return () => {
      live = false;
    };
  }, [token]);

  useEffect(() => sessionStorage.setItem("llmorch-project", project), [project]);

  useEffect(() => {
    if (!token || !project) return;
    let live = true;
    const load = () => {
      setBusy(true);
      getCosts(token, project, days)
        .then((v) => {
          if (!live) return;
          setView(v);
          setError(null);
        })
        .catch((e: ApiError) => live && setError(explain(e)))
        .finally(() => live && setBusy(false));
    };
    load();
    const timer = setInterval(load, 60000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [token, project, days]);

  return (
    <section className={`costs ${view && view.project !== project ? "stale" : ""}`}>
      <div className="filters">
        <select aria-label="Project" value={project} disabled={!projects?.projects.length}
                onChange={(e) => setProject(e.target.value)}>
          {!projects && <option value="">{token ? "Loading projects" : "Paste a token first"}</option>}
          {projects?.projects.map((p) => (
            <option key={p.name} value={p.name}>{p.name}{p.pool ? "" : " (no pool)"}</option>
          ))}
        </select>
        {RANGES.map((r) => (
          <button key={r} className={r === days ? "chosen" : ""} onClick={() => setDays(r)}>
            Last {r} days</button>
        ))}
        {view && <span className="note">as of {view.as_of.slice(0, 16).replace("T", " ")}</span>}
      </div>
      {!token && <p className="note">Paste a bearer token in the box at the top to see costs. Mint one with
        python -m mcp_server token add &lt;id&gt; --scope admin.</p>}
      {error && <p className="error">{error}</p>}
      {busy && !view && <p className="note">Loading the cost view; the first load can take a few seconds.</p>}
      {view && <Pool view={view} />}
      {token && (
        <>
          <h2 id="sessions">Session usage (estimate)</h2>
          <Sessions token={token} days={Math.min(days, 14)} />
        </>
      )}
    </section>
  );
}
