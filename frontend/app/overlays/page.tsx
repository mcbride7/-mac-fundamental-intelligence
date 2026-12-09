"use client";

import { useEffect, useRef, useState } from "react";

import { Empty, ErrorBox, Loading, PageTitle, Panel } from "@/components/ui";
import { useApi } from "@/lib/api";

type Pt = [string, number];
type Series = { key: string; name: string; unit: string; points: Pt[]; error?: string; first?: string | null; stats?: any; read?: string };
type Chart = { asset: { key: string; name: string; points: Pt[] }; overlays: Series[]; years: number };
type Preset = { group: string; label: string; overlays: string[]; why?: string };
type Opt = { key: string; name: string; country?: string | null };

const TABS: { id: string; label: string; groups: string[] }[] = [
  { id: "pmi", label: "Price vs PMI", groups: ["PMI"] },
  { id: "rates", label: "Rate differential", groups: ["Interest rates"] },
  { id: "commod", label: "Commodities", groups: ["Commodities"] },
  { id: "sent", label: "Consumer sentiment", groups: ["Consumer sentiment"] },
  { id: "more", label: "Recommended", groups: ["Recommended", "Inflation"] },
  { id: "custom", label: "Build your own", groups: [] },
];
const COLORS = ["var(--color-line-a)", "var(--color-line-b)", "var(--color-dove)", "var(--color-hawk)"];
const YEARS = [1, 2, 3, 5, 10];
const fmt = (v: number | null | undefined, dp = 2) => (v == null || !isFinite(v) ? "—" : Math.abs(v) >= 1000 ? v.toFixed(0) : v.toFixed(dp));
const sgn = (v: number | null | undefined) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(2)}`);

function readUrl() {
  if (typeof window === "undefined") return { asset: "AUDUSD", o: [] as string[], y: 5, tab: "pmi" };
  const q = new URLSearchParams(window.location.search);
  return { asset: q.get("asset") || "AUDUSD", o: (q.get("o") || "").split(",").filter(Boolean), y: Number(q.get("y")) || 5, tab: q.get("tab") || "pmi" };
}

/** Price on the left axis, up to four drivers on the right; hover or tap for the values at that date. */
function OverlayChart({ data, mode, lead }: { data: Chart; mode: "actual" | "std"; lead: number }) {
  const W = 920, H = 380, L = 62, R = 62, T = 16, B = 34;
  const [hover, setHover] = useState<number | null>(null);
  const ref = useRef<SVGSVGElement>(null);
  const t = (s: string) => new Date(s + "T00:00:00Z").getTime();
  const shift = (s: string) => { const d = new Date(s + "T00:00:00Z"); d.setUTCMonth(d.getUTCMonth() + lead); return d.getTime(); };
  const price = data.asset.points.map(([d, v]) => [t(d), v] as [number, number]);
  const x0 = price[0]?.[0] ?? 0, x1 = price[price.length - 1]?.[0] ?? 1;
  const ovs = data.overlays.filter((o) => o.points.length).map((o, i) => {
    let pts = o.points.map(([d, v]) => [shift(d), v] as [number, number]).filter(([x]) => x >= x0 && x <= x1 + 1);
    if (mode === "std" && pts.length > 2) {
      const vs = pts.map((p) => p[1]); const m = vs.reduce((a, b) => a + b, 0) / vs.length;
      const sd = Math.sqrt(vs.reduce((a, b) => a + (b - m) ** 2, 0) / vs.length) || 1;
      pts = pts.map(([x, v]) => [x, (v - m) / sd]);
    }
    return { ...o, color: COLORS[data.overlays.indexOf(o) % 4] || COLORS[i], xy: pts };
  });
  let pv = price.map((p) => p[1]);
  if (mode === "std" && pv.length > 2) {
    const m = pv.reduce((a, b) => a + b, 0) / pv.length; const sd = Math.sqrt(pv.reduce((a, b) => a + (b - m) ** 2, 0) / pv.length) || 1;
    pv = pv.map((v) => (v - m) / sd);
  }
  const range = (vs: number[]) => { const lo = Math.min(...vs), hi = Math.max(...vs); const pad = (hi - lo || 1) * 0.06; return [lo - pad, hi + pad]; };
  const [pl, ph] = range(pv);
  const allR = ovs.flatMap((o) => o.xy.map((p) => p[1]));
  const [rl, rh] = mode === "std" ? [Math.min(pl, ...(allR.length ? allR : [pl])), Math.max(ph, ...(allR.length ? allR : [ph]))] : allR.length ? range(allR) : [0, 1];
  const [yl, yh] = mode === "std" ? [rl, rh] : [pl, ph];
  const X = (x: number) => L + ((x - x0) / (x1 - x0 || 1)) * (W - L - R);
  const Yl = (v: number) => T + (1 - (v - yl) / (yh - yl || 1)) * (H - T - B);
  const Yr = (v: number) => T + (1 - (v - rl) / (rh - rl || 1)) * (H - T - B);
  const path = (xy: [number, number][], Y: (v: number) => number) => xy.map(([x, v], i) => `${i ? "L" : "M"}${X(x).toFixed(1)},${Y(v).toFixed(1)}`).join("");
  const priceXY = price.map(([x], i) => [x, pv[i]] as [number, number]);
  const ticks = (lo: number, hi: number) => Array.from({ length: 5 }, (_, i) => lo + ((hi - lo) * i) / 4);
  const years: number[] = [];
  for (let y = new Date(x0).getUTCFullYear() + 1; y <= new Date(x1).getUTCFullYear(); y++) years.push(Date.UTC(y, 0, 1));
  const near = (xy: [number, number][], x: number) => {
    let best: [number, number] | null = null;
    for (const p of xy) { if (p[0] <= x) best = p; else break; }
    return best;
  };
  const [pinned, setPinned] = useState(false);
  const toX = (clientX: number) => {
    const r = ref.current?.getBoundingClientRect(); if (!r) return null;
    const px = ((clientX - r.left) / r.width) * W;
    if (px < L || px > W - R) return null;
    return x0 + ((px - L) / (W - L - R)) * (x1 - x0);
  };
  // mouse: follow the pointer; finger or pen: a tap shows that point and keeps it until the next tap
  const onMove = (e: React.PointerEvent) => { if (e.pointerType === "mouse" && !pinned) setHover(toX(e.clientX)); };
  const onDown = (e: React.PointerEvent) => {
    const x = toX(e.clientX);
    if (x == null) { setHover(null); setPinned(false); return; }
    setHover(x); setPinned(e.pointerType !== "mouse" || !pinned);
  };
  const hp = hover != null ? near(priceXY, hover) : null;
  const rawPrice = hover != null ? near(price, hover) : null;
  const dateOf = (ms: number) => new Date(ms).toISOString().slice(0, 10);
  // the tooltip: date, price, and each driver's latest figure at that date (with when it came out)
  const tip = hover != null && rawPrice ? [
    { color: "var(--color-text)", label: data.asset.name, value: fmt(rawPrice[1], rawPrice[1] < 10 ? 4 : 2), when: "" },
    ...ovs.map((o) => {
      const raw = near(o.points.map(([d, v]) => [shift(d), v] as [number, number]), hover);
      const sparse = o.points.length > 1 && (t(o.points[o.points.length - 1][0]) - t(o.points[0][0])) / o.points.length > 8 * 864e5;
      const orig = raw ? o.points.find(([d]) => shift(d) === raw[0]) : null;
      return { color: o.color, label: o.name, value: raw ? fmt(raw[1]) + (o.unit && o.unit !== "index" && o.unit !== "ratio" ? ` ${o.unit}` : "") : "—",
               when: raw && sparse && orig ? `released ${orig[0]}` : "" };
    }),
  ] : [];
  const cut = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + "…" : s);
  const TW = 400, TH = 26 + tip.length * 19;
  const tx = hover != null ? (X(hover) + 14 + TW > W - R ? X(hover) - 14 - TW : X(hover) + 14) : 0;
  return (
    <div>
      <svg ref={ref} viewBox={`0 0 ${W} ${H}`} className="w-full min-w-[40rem] cursor-crosshair select-none" role="img"
        onPointerMove={onMove} onPointerDown={onDown} onPointerLeave={(e) => { if (e.pointerType === "mouse" && !pinned) setHover(null); }}
        aria-label={`${data.asset.name} price against ${data.overlays.map((o) => o.name).join(", ")}`}>
        {ticks(yl, yh).map((v, i) => (
          <g key={i}>
            <line x1={L} x2={W - R} y1={Yl(v)} y2={Yl(v)} stroke="var(--color-line)" strokeWidth="1" opacity="0.6" />
            <text x={L - 6} y={Yl(v) + 4} textAnchor="end" fontSize="11" fill="var(--color-muted)">{mode === "std" ? v.toFixed(1) : fmt(v, v < 10 ? 4 : 2)}</text>
          </g>
        ))}
        {mode === "actual" && allR.length > 0 && ticks(rl, rh).map((v, i) => (
          <text key={i} x={W - R + 6} y={Yr(v) + 4} fontSize="11" fill={ovs.length === 1 ? ovs[0].color : "var(--color-muted)"}>{fmt(v)}</text>
        ))}
        {years.map((x) => (
          <g key={x}>
            <line x1={X(x)} x2={X(x)} y1={T} y2={H - B} stroke="var(--color-line)" strokeDasharray="2 4" />
            <text x={X(x) + 3} y={H - B + 16} fontSize="11" fill="var(--color-muted)">{new Date(x).getUTCFullYear()}</text>
          </g>
        ))}
        {ovs.map((o) => <path key={o.key} d={path(o.xy, mode === "std" ? Yl : Yr)} fill="none" stroke={o.color} strokeWidth="2" strokeLinejoin="round" />)}
        <path d={path(priceXY, Yl)} fill="none" stroke="var(--color-text)" strokeWidth="2.2" strokeLinejoin="round" />
        {hover != null && <line x1={X(hover)} x2={X(hover)} y1={T} y2={H - B} stroke="var(--color-muted)" />}
        {hp && <circle cx={X(hp[0])} cy={Yl(hp[1])} r="4" fill="var(--color-text)" />}
        {hover != null && ovs.map((o) => {
          const p = near(o.xy, hover);
          return p ? <circle key={o.key} cx={X(p[0])} cy={(mode === "std" ? Yl : Yr)(p[1])} r="4" fill={o.color} stroke="var(--color-panel)" strokeWidth="1.5" /> : null;
        })}
        {tip.length > 0 && (
          <g pointerEvents="none">
            <rect x={tx} y={T + 4} width={TW} height={TH} rx="6" fill="var(--color-panel-2)" stroke="var(--color-line)" opacity="0.96" />
            <text x={tx + 10} y={T + 21} fontSize="12" fontWeight="600" fill="var(--color-text)">{dateOf(hover!)}{pinned ? "  · tap elsewhere to move" : ""}</text>
            {tip.map((r, i) => (
              <g key={i} transform={`translate(${tx + 10},${T + 40 + i * 19})`}>
                <rect x="0" y="-8" width="10" height="3" fill={r.color} />
                <text x="16" y="-3" fontSize="12" fill="var(--color-muted)">{cut(r.label, 28)}</text>
                <text x={TW - 20} y="-3" fontSize="12" textAnchor="end" fontWeight="600" fill="var(--color-text)">{r.value}{r.when ? <tspan fontWeight="400" fill="var(--color-muted)">{`  ${r.when}`}</tspan> : null}</text>
              </g>
            ))}
          </g>
        )}
      </svg>
      <div className="mt-1 flex min-h-[2.5rem] flex-wrap items-center gap-x-5 gap-y-1 text-xs">
        <span className="flex items-center gap-1.5"><span className="inline-block w-4 border-t-2" style={{ borderColor: "var(--color-text)" }} />
          {data.asset.name}{rawPrice && <b className="tabular-nums">{fmt(rawPrice[1], rawPrice[1] < 10 ? 4 : 2)}</b>}</span>
        {ovs.map((o) => {
          const raw = hover != null ? near(o.points.map(([d, v]) => [shift(d), v] as [number, number]), hover) : null;
          return (
            <span key={o.key} className="flex items-center gap-1.5"><span className="inline-block w-4 border-t-2" style={{ borderColor: o.color }} />
              {o.name}{o.unit && o.unit !== "index" ? ` (${o.unit})` : ""}{lead ? ` · moved ${lead} mo later` : ""}{raw && <b className="tabular-nums">{fmt(raw[1])}</b>}</span>
          );
        })}
        {hover == null && <span className="text-muted">Tap or hover on the chart to read the values at any date.</span>}
      </div>
    </div>
  );
}

function Stats({ o, color }: { o: Series; color: string }) {
  const s = o.stats || {};
  if (o.error) return <p className="text-sm text-bear-soft">{o.name}: {o.error}</p>;
  if (!o.points.length) return <p className="text-sm text-muted">{o.name}: no history stored yet. Run <b>Overlays</b> on Data health to load past releases.</p>;
  const cell = (label: string, v: any, title?: string) => (
    <div className="rounded border border-line px-2 py-1" title={title}><div className="text-muted">{label}</div><div className="font-semibold tabular-nums">{v}</div></div>
  );
  return (
    <div className="rounded border border-line p-3">
      <h3 className="mb-2 flex items-center gap-2 text-sm font-medium"><span className="inline-block w-4 border-t-2" style={{ borderColor: color }} />{o.name}</h3>
      <div className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-6">
        {cell("Correlation (levels)", sgn(s.corr_level), "Month-end levels over the chosen years. +1 = move together, −1 = opposite")}
        {cell("Last 12 months", sgn(s.corr_level_12m), "Is the link still working?")}
        {cell("Monthly changes", sgn(s.corr_change), "Do they move together month to month, not just in the long trend?")}
        {cell("Best lead", s.lead_months != null ? `${s.lead_months} mo (${sgn(s.lead_corr)})` : "—", "How many months earlier the driver's moves line up best with the price's")}
        {cell("Price vs implied", s.gap_pct != null ? `${s.gap_pct > 0 ? "+" : ""}${s.gap_pct}%` : "—", "Gap between today's price and the level this driver implies (straight-line fit)")}
        {cell("Gap in sd", s.gap_z != null ? sgn(s.gap_z) : "—", "Beyond ±1.5 = unusually far out of line")}
      </div>
      {o.read && <p className="mt-2 text-sm">{o.read}</p>}
      {o.first && <p className="mt-1 text-xs text-muted">History from {o.first}{s.months ? ` · ${s.months} months compared` : ""}</p>}
    </div>
  );
}

export default function OverlaysPage() {
  const [asset, setAsset] = useState("AUDUSD");
  const [overlays, setOverlays] = useState<string[]>([]);
  const [years, setYears] = useState(5);
  const [tab, setTab] = useState("pmi");
  const first = useRef(false);
  // a shared link (?asset=…&o=…) opens on that chart; read once in the browser
  useEffect(() => {
    const u = readUrl();
    first.current = u.o.length > 0;
    setAsset(u.asset); setOverlays(u.o); setYears(u.y); setTab(u.tab);
  }, []);
  const [mode, setMode] = useState<"actual" | "std">("actual");
  const [lead, setLead] = useState(0);
  const [pa, setPa] = useState("CAD"), [pb, setPb] = useState("NZD");
  const [subA, setSubA] = useState(""), [subOp, setSubOp] = useState(""), [subB, setSubB] = useState("");
  const cat = useApi<any>(`/api/overlays/catalog?asset=${asset}`);
  const presets: Preset[] = cat.data?.presets || [];
  const inTab = presets.filter((p) => TABS.find((t) => t.id === tab)?.groups.includes(p.group));

  // a new asset or tab: start from that tab's first ready-made comparison (unless the address chose one)
  useEffect(() => {
    if (first.current) { if (presets.length) first.current = false; return; }
    if (tab !== "custom" && inTab.length) setOverlays(inTab[0].overlays);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asset, tab, cat.data]);
  useEffect(() => {
    const q = new URLSearchParams({ asset, y: String(years), tab, o: overlays.join(",") });
    window.history.replaceState(null, "", `?${q}`);
  }, [asset, years, tab, overlays]);

  const chart = useApi<Chart>(overlays.length ? `/api/overlays/chart?asset=${asset}&years=${years}&overlays=${encodeURIComponent(overlays.join(","))}` : null);
  const opts: Record<string, Opt[]> = cat.data?.overlays || {};
  const allOpts = Object.values(opts).flat();
  const add = (k: string) => k && setOverlays((o) => (o.includes(k) ? o : [...o, k].slice(-4)));
  const label = (k: string) => chart.data?.overlays.find((o) => o.key === k)?.name || allOpts.find((o) => o.key === k)?.name || k;

  const groupsOf = (g: string) => (cat.data?.assets || []).filter((a: any) => a.group === g);
  return (
    <div className="space-y-5">
      <PageTitle title="Overlays" subtitle="Any market's price against what drives it: PMIs, interest-rate gaps, commodity prices and consumer sentiment. Macro figures are placed on the day they were released, so the chart never shows a number before traders had it." />

      <Panel>
        <div className="flex flex-wrap items-end gap-4 text-sm">
          <label className="flex flex-col gap-1"><span className="text-xs text-muted">Market</span>
            <select value={asset} onChange={(e) => setAsset(e.target.value)} className="rounded border border-line bg-panel-2 px-2 py-1.5">
              {(cat.data?.asset_groups || []).map((g: string) => (
                <optgroup key={g} label={g}>{groupsOf(g).map((a: any) => <option key={a.key} value={a.key}>{a.name}</option>)}</optgroup>
              ))}
              {!(cat.data?.assets || []).some((a: any) => a.key === asset) && <option value={asset}>{asset.slice(0, 3)}/{asset.slice(3)}</option>}
            </select>
          </label>
          <div className="flex flex-col gap-1"><span className="text-xs text-muted">or any currency pair</span>
            <div className="flex gap-1">
              {[[pa, setPa], [pb, setPb]].map(([v, set]: any, i) => (
                <select key={i} value={v} onChange={(e) => set(e.target.value)} className="rounded border border-line bg-panel-2 px-2 py-1.5">
                  {(cat.data?.currencies || []).map((c: string) => <option key={c}>{c}</option>)}
                </select>
              ))}
              <button onClick={() => pa !== pb && setAsset(pa + pb)} className="rounded border border-line px-2 py-1.5 hover:bg-panel-2">Show</button>
            </div>
          </div>
          <div className="flex flex-col gap-1"><span className="text-xs text-muted">Period</span>
            <div className="flex overflow-hidden rounded border border-line">
              {YEARS.map((y) => <button key={y} onClick={() => setYears(y)} aria-pressed={years === y} className={`px-2.5 py-1.5 ${years === y ? "bg-panel-2 text-text" : "text-muted hover:text-text"}`}>{y}y</button>)}
            </div>
          </div>
          <div className="flex flex-col gap-1"><span className="text-xs text-muted">Lines</span>
            <div className="flex overflow-hidden rounded border border-line">
              {([["actual", "Actual values"], ["std", "Standardised"]] as const).map(([m, l]) => (
                <button key={m} onClick={() => setMode(m)} aria-pressed={mode === m} title={m === "std" ? "Each line rescaled to its own average and spread, so the shapes can be compared on one axis" : "Price on the left axis, drivers on the right"}
                  className={`px-2.5 py-1.5 ${mode === m ? "bg-panel-2 text-text" : "text-muted hover:text-text"}`}>{l}</button>
              ))}
            </div>
          </div>
          <label className="flex flex-col gap-1"><span className="text-xs text-muted">Shift drivers forward: {lead} month{lead === 1 ? "" : "s"}</span>
            <input type="range" min={0} max={6} value={lead} onChange={(e) => setLead(Number(e.target.value))} className="w-40" />
          </label>
        </div>
      </Panel>

      <div role="tablist" aria-label="What to compare" className="flex flex-wrap gap-1 border-b border-line">
        {TABS.map((t) => (
          <button key={t.id} role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
            className={`-mb-px rounded-t border px-3 py-1.5 text-sm ${tab === t.id ? "border-line border-b-panel bg-panel text-text" : "border-transparent text-muted hover:text-text"}`}>{t.label}</button>
        ))}
      </div>

      <Panel>
        {cat.loading && !cat.data ? <Loading /> : <ErrorBox error={cat.error} />}
        {tab !== "custom" ? (
          inTab.length ? (
            <div className="flex flex-wrap gap-2">
              {inTab.map((p) => {
                const on = p.overlays.join() === overlays.join();
                return (
                  <button key={p.label} onClick={() => setOverlays(p.overlays)} title={p.why} aria-pressed={on}
                    className={`rounded border px-2.5 py-1 text-sm ${on ? "border-verify bg-verify/15 text-text" : "border-line text-muted hover:text-text"}`}>{p.label}</button>
                );
              })}
            </div>
          ) : cat.data && <p className="text-sm text-muted">No ready-made comparison here for this market. Use <b>Build your own</b>.</p>
        ) : (
          <div className="space-y-3 text-sm">
            <div className="flex flex-wrap items-end gap-2">
              <label className="flex flex-col gap-1"><span className="text-xs text-muted">Add a driver</span>
                <select value="" onChange={(e) => add(e.target.value)} className="max-w-[22rem] rounded border border-line bg-panel-2 px-2 py-1.5">
                  <option value="">Choose…</option>
                  {Object.entries(opts).map(([g, os]) => <optgroup key={g} label={g}>{os.map((o) => <option key={o.key} value={o.key}>{o.name}</option>)}</optgroup>)}
                </select>
              </label>
            </div>
            <div className="flex flex-wrap items-end gap-2">
              <span className="text-xs text-muted">Make a gap or ratio:</span>
              <select value={subA} onChange={(e) => setSubA(e.target.value)} className="max-w-[16rem] rounded border border-line bg-panel-2 px-2 py-1.5">
                <option value="">First…</option>
                {Object.entries(opts).map(([g, os]) => <optgroup key={g} label={g}>{os.map((o) => <option key={o.key} value={o.key}>{o.name}</option>)}</optgroup>)}
              </select>
              <select value={subOp} onChange={(e) => setSubOp(e.target.value)} className="rounded border border-line bg-panel-2 px-2 py-1.5">
                <option value="">minus</option><option value="DIV">divided by</option>
              </select>
              <select value={subB} onChange={(e) => setSubB(e.target.value)} className="max-w-[16rem] rounded border border-line bg-panel-2 px-2 py-1.5">
                <option value="">Second…</option>
                {Object.entries(opts).map(([g, os]) => <optgroup key={g} label={g}>{os.map((o) => <option key={o.key} value={o.key}>{o.name}</option>)}</optgroup>)}
              </select>
              <button disabled={!subA || !subB || subA === subB} onClick={() => add(`${subOp || "SUB"}:${subA}|${subB}`)}
                className="rounded border border-line px-2 py-1.5 hover:bg-panel-2 disabled:opacity-40">Add</button>
            </div>
          </div>
        )}
        {overlays.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
            <span className="text-muted">On the chart:</span>
            {overlays.map((k, i) => (
              <span key={k} className="flex items-center gap-1 rounded border border-line px-2 py-0.5">
                <span className="inline-block w-3 border-t-2" style={{ borderColor: COLORS[i] }} />{label(k)}
                <button onClick={() => setOverlays(overlays.filter((x) => x !== k))} aria-label={`Remove ${label(k)}`} className="ml-1 text-muted hover:text-text">×</button>
              </span>
            ))}
            <span className="text-muted">(up to 4)</span>
          </div>
        )}
      </Panel>

      <Panel title={chart.data ? `${chart.data.asset.name} vs ${chart.data.overlays.map((o) => o.name).join(" · ")}` : "Chart"}>
        {!overlays.length ? <Empty>Pick a comparison above.</Empty>
          : chart.loading && !chart.data ? <Loading what="Lining up the series" />
          : chart.error ? <ErrorBox error={chart.error} />
          : chart.data && (
            <div className="space-y-4">
              <OverlayChart data={chart.data} mode={mode} lead={lead} />
              <div className="space-y-3">{chart.data.overlays.map((o, i) => <Stats key={o.key} o={o} color={COLORS[i]} />)}</div>
              <p className="text-xs text-muted">Correlation is not cause. A strong link over years can break for months when something else takes over (a risk-off shock, an intervention). Use this to see what the market is trading on, then check it against the Intermarket and Central banks pages.</p>
            </div>
          )}
      </Panel>
    </div>
  );
}
