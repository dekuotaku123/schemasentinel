import type { ReactNode } from "react";
import { BadgeCheck, Calculator, ClipboardList, FileSearch, GitCompare, History, Pin, PlayCircle, Scissors, Share2 } from "lucide-react";

/* Illustrations for the pin board. Every name and number here is read from the backend source:
 * app/agents/graph.py (13 nodes), app/agents/tools.py (9 tools), app/risk/rules (16 rules), and demo-repository scenario 02. */

export function PinTitle({ children, className = "", light }: { children: ReactNode; className?: string; light?: boolean }) {
  return (
    <h3 className={`display flex items-center gap-2 text-[19px] leading-tight ${light ? "text-white" : "text-ink"} ${className}`}>
      <Pin className={`size-[18px] shrink-0 rotate-[30deg] ${light ? "fill-[#ff8a5c] text-[#ffb89a]" : "fill-accent text-accent-ink"}`} />{children}
    </h3>
  );
}

export function TerminalChrome({ title, children, className = "" }: { title?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <div className={`terminal overflow-hidden ${className}`}>
      <div className="flex items-center gap-2 border-b border-white/[0.07] bg-white/[0.03] px-3.5 py-2.5">
        <span className="size-2.5 rounded-full bg-[#ff5f57]" /><span className="size-2.5 rounded-full bg-[#febc2e]" /><span className="size-2.5 rounded-full bg-[#28c840]" />
        {title && <span className="mono ml-2 min-w-0 flex-1 truncate text-[11px] text-[#9a948a]">{title}</span>}
      </div>
      {children}
    </div>
  );
}

/* ------------------------------------------------------------------------ 13-node LangGraph agent, drawn as a blueprint */
const COLS = [72, 202, 332, 462];
const ROWS = [46, 116, 186, 254];
const N: Record<string, [number, number, string]> = {
  input_validation: [0, 0, "Input validation"], migration_parsing: [1, 0, "Migration parsing"], baseline_inspection: [2, 0, "Baseline inspection"],
  dependency_analysis: [3, 0, "Dependency analysis"], initial_findings: [3, 1, "Initial findings"], investigation_planner: [2, 1, "Investigation planner"],
  select_tools: [1, 1, "Select tools"], execute_analysis: [0, 1, "Execute analysis"], risk_assessment: [0, 2, "Risk assessment"],
  compatibility_verification: [1, 2, "Compatibility verification"], evidence_validation: [2, 2, "Evidence validation"], report_generation: [3, 2, "Report generation"],
  completed: [3, 3, "Completed"],
};
const E: [string, string, boolean?][] = [
  ["input_validation", "migration_parsing"], ["migration_parsing", "baseline_inspection"], ["baseline_inspection", "dependency_analysis"],
  ["dependency_analysis", "initial_findings"], ["initial_findings", "investigation_planner"], ["investigation_planner", "select_tools"],
  ["select_tools", "execute_analysis"], ["execute_analysis", "risk_assessment"], ["risk_assessment", "compatibility_verification"],
  ["compatibility_verification", "evidence_validation"], ["evidence_validation", "report_generation"], ["report_generation", "completed"],
];
const W = 112, H = 38;
const pt = (k: string) => ({ x: COLS[N[k][0]], y: ROWS[N[k][1]] });

function edgePath(a: string, b: string) {
  const p = pt(a), q = pt(b);
  if (p.y === q.y) { const d = q.x > p.x ? 1 : -1; return `M ${p.x + d * W / 2} ${p.y} L ${q.x - d * (W / 2 + 4)} ${q.y}`; }
  return `M ${p.x} ${p.y + H / 2} L ${q.x} ${q.y - H / 2 - 4}`;
}

export function AgentBlueprint({ active }: { active?: string }) {
  const plan = pt("investigation_planner"), risk = pt("risk_assessment");
  return (
    <svg viewBox="0 0 534 290" className="h-auto w-full" role="img" aria-label="Agent graph: 13 nodes from input validation to completed, with a re-plan loop from risk assessment back to the planner">
      <defs>
        <marker id="bp-arrow" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 10 5 0 10z" fill="#e7f0fb" /></marker>
        <marker id="bp-arrow-o" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 10 5 0 10z" fill="#ffb89a" /></marker>
      </defs>
      {E.map(([a, b]) => <path key={a + b} d={edgePath(a, b)} stroke="#e7f0fb" strokeOpacity="0.85" strokeWidth="1.4" fill="none" markerEnd="url(#bp-arrow)" />)}
      {/* re-plan loop: risk_assessment -> investigation_planner */}
      <path d={`M ${risk.x + 34} ${risk.y - H / 2} C ${risk.x + 60} ${risk.y - 44}, ${plan.x - 70} ${plan.y + 30}, ${plan.x - 20} ${plan.y + H / 2 + 4}`}
        stroke="#ffb89a" strokeWidth="1.4" strokeDasharray="4 4" fill="none" markerEnd="url(#bp-arrow-o)" />
      {Object.entries(N).map(([k, [, , label]]) => {
        const { x, y } = pt(k);
        const words = label.split(" ");
        const on = active === k;
        return (
          <g key={k}>
            <rect x={x - W / 2} y={y - H / 2} width={W} height={H} rx="5" fill={on ? "#ffffff" : "#3a78c2"} fillOpacity={on ? 0.95 : 0.55} stroke="#e7f0fb" strokeWidth="1.2" />
            <text x={x} y={words.length > 1 ? y - 3 : y + 4} textAnchor="middle" fontSize="11.5" fill={on ? "#2e6bb3" : "#f4f8fd"} fontFamily="Bahnschrift, 'Segoe UI', sans-serif">
              {words.length > 1 ? <><tspan x={x}>{words[0]}</tspan><tspan x={x} dy="13">{words.slice(1).join(" ")}</tspan></> : label}
            </text>
          </g>
        );
      })}
      <text x={plan.x + 6} y={ROWS[1] + 40} fontSize="12" fill="#ffd0bb" fontFamily="'Segoe Print', 'Bradley Hand', cursive" fontStyle="italic">re-plan loop</text>
      <text x="14" y="282" fontSize="11.5" fill="#cfe0f4" fontFamily="'Segoe Print', 'Bradley Hand', cursive" fontStyle="italic">deterministic planner by default · optional local Ollama model</text>
    </svg>
  );
}

/* ------------------------------------------------------------------------ AST impact map (demo scenario 02) */
const IMPACTS = [
  { y: 112, file: "user_repository.py:15", note: "get_by_email · raw SQL breaks", bad: true },
  { y: 166, file: "order_repository.py:29", note: "totals_with_email · raw SQL breaks", bad: true },
  { y: 220, file: "models/base.py:19", note: "User.email · ORM mapping stale", bad: false },
];
export function ImpactMap() {
  return (
    <svg viewBox="0 0 540 262" className="h-auto w-full" role="img" aria-label="Dropping users.email breaks two repository queries and leaves the User ORM mapping stale">
      {/* source sheet */}
      <g transform="rotate(-2 140 160)">
        <rect x="22" y="58" width="236" height="190" rx="6" fill="#fbf6ea" stroke="#e1d6c1" />
        {[0, 1, 2, 3, 4, 5, 6, 7].map((i) => (
          <rect key={i} x={40 + (i % 3) * 8} y={118 + i * 15} width={[150, 120, 170, 96, 140, 160, 110, 130][i]} height="5" rx="2.5" fill={i === 1 || i === 4 ? "#f0a98a" : "#ddd3c2"} />
        ))}
      </g>
      {/* migration tile */}
      <g transform="rotate(-3 140 60)">
        <rect x="14" y="20" width="262" height="66" rx="6" fill="#23262b" />
        <rect x="6" y="14" width="40" height="16" fill="#e0592a" fillOpacity="0.55" transform="rotate(-20 26 22)" />
        <text x="30" y="48" fontSize="13.5" fontFamily="Consolas, ui-monospace, monospace"><tspan fill="#82aaff">ALTER TABLE</tspan><tspan fill="#e6e3dc"> users</tspan></text>
        <text x="30" y="70" fontSize="13.5" fontFamily="Consolas, ui-monospace, monospace"><tspan fill="#f78c6c">DROP COLUMN</tspan><tspan fill="#e6e3dc"> email;</tspan></text>
      </g>
      {IMPACTS.map((t, i) => {
        const sx = 150 + i * 22, sy = 90;
        return (
          <g key={t.file}>
            <path d={`M ${sx} ${sy} C ${sx + 30} ${sy + 70}, ${300} ${t.y - 10}, 318 ${t.y}`} fill="none" stroke="#e0592a" strokeWidth="1.6" markerEnd="url(#im-arrow)" />
            <circle cx={sx} cy={sy} r="4" fill="#e0592a" />
          </g>
        );
      })}
      <defs><marker id="im-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 10 5 0 10z" fill="#e0592a" /></marker></defs>
      {IMPACTS.map((t) => (
        <g key={t.file + "tile"}>
          <rect x="322" y={t.y - 22} width="208" height="44" rx="6" fill="#fffdf8" stroke="#e1d6c1" />
          <path d={`M 340 ${t.y - 9} l 9 16 h -18 z`} fill={t.bad ? "#c8352e" : "#d99a16"} />
          <text x="340" y={t.y + 5.5} textAnchor="middle" fontSize="11" fontWeight="700" fill="#fff">!</text>
          <text x="358" y={t.y - 3} fontSize="10.5" fill="#1f1c18" fontFamily="Consolas, ui-monospace, monospace">{t.file}</text>
          <text x="358" y={t.y + 12} fontSize="11" fill="#5f584d" fontFamily="'Segoe UI', sans-serif">{t.note}</text>
        </g>
      ))}
    </svg>
  );
}

/* ------------------------------------------------------------------------ 9 allowlisted agent tools */
export const TOOLS = [
  { icon: Scissors, name: "parse_migration", label: "Parse migration" },
  { icon: FileSearch, name: "inspect_baseline_schema", label: "Inspect baseline" },
  { icon: Share2, name: "analyze_application_dependencies", label: "App dependencies" },
  { icon: GitCompare, name: "compare_schemas", label: "Compare schemas" },
  { icon: Calculator, name: "analyze_migration_risk", label: "Risk rules" },
  { icon: PlayCircle, name: "execute_isolated_migration_test", label: "Sandbox test" },
  { icon: BadgeCheck, name: "verify_application_compatibility", label: "Verify compat." },
  { icon: History, name: "inspect_migration_history", label: "Migration history" },
  { icon: ClipboardList, name: "generate_migration_recommendation", label: "Recommend plan" },
];
export function ToolsGrid() {
  return (
    <div className="grid grid-cols-3 gap-2">
      {TOOLS.map((t) => (
        <div key={t.name} title={t.name} className="flex items-center gap-2 rounded-md border border-line2 bg-white/60 px-2 py-2 text-[12px] leading-tight text-ink">
          <t.icon className="size-4 shrink-0 text-muted" />{t.label}
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------------ rule list */
export const RULES: [string, string][] = [
  ["SS-R001", "Dropped column used by application code"], ["SS-R002", "Dropped table with application dependencies"], ["SS-R003", "Renamed column or table"],
  ["SS-R004", "Changed column type"], ["SS-R005", "NOT NULL enforced on an existing column"], ["SS-R006", "Added required column"],
  ["SS-R007", "Constraint change"], ["SS-R008", "Index operation"], ["SS-R009", "Table rewrite or expensive operation"],
  ["SS-R010", "Destructive operation"], ["SS-R011", "Foreign-key modification"], ["SS-R012", "Enum modification"],
  ["SS-R013", "Migration sequence integrity"], ["SS-R014", "Unsupported or unresolved statement"], ["SS-R015", "Dependencies not fully resolved"],
  ["SS-R016", "Migration inconsistent with prior schema"],
];

