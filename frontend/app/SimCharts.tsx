// REL-78: the two charts of the simulated run, as plain inline SVG (no chart library, no inline script). Status is never
// carried by colour alone: the static line is dashed with square markers, Relay's is solid with round markers, the
// outage is a hatched band with a label, and Processor B is hatched while Processor A is solid.
import { SLICE_SECONDS, WINDOW_SECONDS, type SimResult } from "./lib/replay/sim";

const W = 720;
const H = 340;
const LEFT = 44;
const RIGHT = 92;
// The top 54 px are a label lane: event labels sit above the plot, so they never cross the lines.
const TOP = 54;
const BOTTOM = 34;
const innerW = W - LEFT - RIGHT;
const innerH = H - TOP - BOTTOM;

const pct = (x: number) => `${Math.round(x * 100)}%`;
const rate = (ok: number, n: number) => (n === 0 ? 0 : ok / n);

/** The three moments marked on the success-rate chart, taken only from the times the simulation already produced. */
export function rateMarkers(result: SimResult): { atS: number; label: string }[] {
  const at = (kind: SimResult["events"][number]["kind"]) => result.events.find((e) => e.kind === kind);
  const out = at("outage-start");
  const failover = at("failover");
  const back = at("return") ?? at("outage-end");
  return [
    out && { atS: out.atS, label: `Processor ${result.params.outageProcessor} down` },
    failover && { atS: failover.atS, label: "Failover" },
    back && { atS: back.atS, label: "Recovery" },
  ].filter((m): m is { atS: number; label: string } => Boolean(m));
}

/** The slice with the widest gap between the lines (the outage trough) and that gap in whole percentage points. */
export function troughGap(result: SimResult): { index: number; pts: number } {
  let best = { index: 0, pts: 0 };
  result.buckets.forEach((b, i) => {
    const pts = Math.round((rate(b.relayApproved, b.payments) - rate(b.staticApproved, b.payments)) * 100);
    if (pts > best.pts) best = { index: i, pts };
  });
  return best;
}

export function RateChart({ result }: { result: SimResult }) {
  const n = result.buckets.length;
  const x = (i: number) => LEFT + ((i + 0.5) / n) * innerW;
  const y = (v: number) => TOP + (1 - v) * innerH;
  const outageX = LEFT + (result.params.outageStartS / WINDOW_SECONDS) * innerW;
  const outageW = Math.min((result.params.outageLengthS / WINDOW_SECONDS) * innerW, LEFT + innerW - outageX);
  const path = (pick: (b: SimResult["buckets"][number]) => number) =>
    result.buckets
      .map((b, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)} ${y(rate(pick(b), b.payments)).toFixed(1)}`)
      .join(" ");
  const markers = rateMarkers(result);
  const gap = troughGap(result);
  const gb = result.buckets[gap.index];
  const gx = x(gap.index);
  const last = result.buckets[n - 1];
  const relayEnd = y(rate(last.relayApproved, last.payments));
  const staticEnd = y(rate(last.staticApproved, last.payments));
  // Keep the two end labels apart when the lines finish close together.
  const upper = Math.min(relayEnd, staticEnd);
  const lower = Math.max(relayEnd, staticEnd, upper + 16);
  const relayLabelY = relayEnd <= staticEnd ? upper : lower;
  const staticLabelY = relayEnd <= staticEnd ? lower : upper;
  const label = `Success rate over time, per ${SLICE_SECONDS}-second slice. With Relay: ${pct(result.relayRate)} overall. Without Relay (static routing): ${pct(result.staticRate)} overall. The outage of Processor ${result.params.outageProcessor} is shaded.${gap.pts > 0 ? ` At the trough Relay is ${gap.pts} percentage points ahead.` : ""}`;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label} className="sim-svg">
      <defs>
        <pattern id="sim-hatch-out" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="8" height="8" fill="var(--chart-band)" />
          <line x1="0" y1="0" x2="0" y2="8" stroke="var(--chart-band-line)" strokeWidth="3" />
        </pattern>
      </defs>
      {[0, 0.25, 0.5, 0.75, 1].map((v) => (
        <g key={v}>
          <line x1={LEFT} x2={W - RIGHT} y1={y(v)} y2={y(v)} stroke="var(--chart-grid)" />
          <text x={LEFT - 8} y={y(v) + 4} textAnchor="end">{`${v * 100}%`}</text>
        </g>
      ))}
      <rect x={outageX} y={TOP} width={outageW} height={innerH} fill="url(#sim-hatch-out)" />
      {markers.map((m, i) => {
        const mx = LEFT + (m.atS / WINDOW_SECONDS) * innerW;
        // Alternate two rows in the lane so labels of nearby events do not collide.
        const ly = i % 2 === 0 ? 20 : 42;
        return (
          <g key={m.label} data-testid="rate-marker">
            <line x1={mx} x2={mx} y1={ly + 4} y2={TOP + innerH} stroke="var(--text)" strokeDasharray="3 3" />
            <text
              x={mx}
              y={ly}
              textAnchor="middle"
              className="sim-svg-strong"
            >{`${m.label} ${Math.round(m.atS)}s`}</text>
          </g>
        );
      })}
      {[0, 60, 120, 180, 240, 300].map((t) => (
        <text key={t} x={LEFT + (t / WINDOW_SECONDS) * innerW} y={H - 10} textAnchor="middle">{`${t}s`}</text>
      ))}
      <path
        d={path((b) => b.staticApproved)}
        fill="none"
        stroke="var(--danger-fg)"
        strokeWidth="3.5"
        strokeDasharray="9 6"
        strokeLinejoin="round"
      />
      <path
        d={path((b) => b.relayApproved)}
        fill="none"
        stroke="var(--success-fg)"
        strokeWidth="3.5"
        strokeLinejoin="round"
      />
      {result.buckets.map((b, i) => (
        <g key={b.startS}>
          <rect
            x={x(i) - 3.5}
            y={y(rate(b.staticApproved, b.payments)) - 3.5}
            width="7"
            height="7"
            fill="var(--danger-fg)"
          />
          <circle cx={x(i)} cy={y(rate(b.relayApproved, b.payments))} r="3.5" fill="var(--success-fg)" />
        </g>
      ))}
      {gap.pts > 0 && (
        <g data-testid="rate-gap">
          <line
            x1={gx + 8}
            x2={gx + 8}
            y1={y(rate(gb.relayApproved, gb.payments))}
            y2={y(rate(gb.staticApproved, gb.payments))}
            stroke="var(--text)"
            strokeWidth="2"
          />
          <rect
            x={gx + 12}
            y={(y(rate(gb.relayApproved, gb.payments)) + y(rate(gb.staticApproved, gb.payments))) / 2 - 11}
            width={64}
            height={20}
            fill="var(--bg)"
          />
          <text
            x={gx + 16}
            y={(y(rate(gb.relayApproved, gb.payments)) + y(rate(gb.staticApproved, gb.payments))) / 2 + 4}
            className="sim-svg-strong"
          >{`+${gap.pts} pts`}</text>
        </g>
      )}
      <text x={x(n - 1) + 10} y={relayLabelY + 4} className="sim-svg-strong" fill="var(--success-fg)">
        {`● Relay ${pct(result.relayRate)}`}
      </text>
      <text x={x(n - 1) + 10} y={staticLabelY + 4} className="sim-svg-strong" fill="var(--danger-fg)">
        {`■ Static ${pct(result.staticRate)}`}
      </text>
    </svg>
  );
}

const SHARE_W = 360;
const SHARE_H = 240;
const SHARE_LEFT = 34;
const SHARE_BAR_H = 190;

export function ShareChart({ result }: { result: SimResult }) {
  const n = result.buckets.length;
  const bw = (SHARE_W - SHARE_LEFT) / n;
  const startX = SHARE_LEFT + (result.params.outageStartS / WINDOW_SECONDS) * (SHARE_W - SHARE_LEFT);
  const label = `Traffic share by processor over time with Relay: ${result.buckets.reduce((s, b) => s + b.relayToA, 0)} payments went to Processor A first, ${result.buckets.reduce((s, b) => s + b.relayToB, 0)} to Processor B.`;
  return (
    <svg viewBox={`0 0 ${SHARE_W} ${SHARE_H}`} role="img" aria-label={label} className="sim-svg">
      <defs>
        <pattern id="sim-hatch-b" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="6" height="6" fill="var(--warning-bg)" />
          <line x1="0" y1="0" x2="0" y2="6" stroke="var(--warning-fg)" strokeWidth="3" />
        </pattern>
      </defs>
      {result.buckets.map((b, i) => {
        const share = b.relayToA + b.relayToB === 0 ? 1 : b.relayToA / (b.relayToA + b.relayToB);
        const x = SHARE_LEFT + i * bw + 1;
        return (
          <g key={b.startS}>
            <rect
              x={x}
              y={10 + (1 - share) * SHARE_BAR_H}
              width={bw - 2}
              height={share * SHARE_BAR_H}
              fill="var(--chart-a)"
            />
            <rect
              x={x}
              y={10}
              width={bw - 2}
              height={(1 - share) * SHARE_BAR_H}
              fill="url(#sim-hatch-b)"
              stroke="var(--chart-b)"
              strokeWidth="1"
            />
          </g>
        );
      })}
      <line x1={startX} x2={startX} y1={6} y2={206} stroke="var(--text)" strokeDasharray="3 3" />
      <text x={SHARE_LEFT - 6} y={18} textAnchor="end">
        100%
      </text>
      <text x={SHARE_LEFT - 6} y={204} textAnchor="end">
        0%
      </text>
      <text x={SHARE_LEFT} y={226}>
        0 s
      </text>
      <text x={SHARE_W} y={226} textAnchor="end">
        300 s
      </text>
    </svg>
  );
}

export function DataTable({ result }: { result: SimResult }) {
  return (
    <table className="sim-table">
      <caption className="sim-sr">
        Per time slice: payments, approved with static routing and with Relay, and where Relay sent them
      </caption>
      <thead>
        <tr>
          <th scope="col">Slice</th>
          <th scope="col">Payments</th>
          <th scope="col">Static approved</th>
          <th scope="col">Relay approved</th>
          <th scope="col">Relay to A</th>
          <th scope="col">Relay to B</th>
        </tr>
      </thead>
      <tbody>
        {result.buckets.map((b) => (
          <tr key={b.startS}>
            <th scope="row">{`${b.startS}-${b.startS + SLICE_SECONDS} s`}</th>
            <td>{b.payments}</td>
            <td>{pct(rate(b.staticApproved, b.payments))}</td>
            <td>{pct(rate(b.relayApproved, b.payments))}</td>
            <td>{b.relayToA}</td>
            <td>{b.relayToB}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
