// Typed client for the SchemaSentinel API (/api/v1).  Every value shown in the UI comes from these calls.

export class ApiFailure extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) {
    super(message);
  }
}

const BASE = "/api/v1";

export async function request<T>(path: string, init?: RequestInit & { json?: unknown; raw?: boolean }): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  let body: BodyInit | undefined = init?.body ?? undefined;
  if (init?.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.json);
  }
  let res: Response;
  try {
    res = await fetch(BASE + path, { ...init, headers: { ...headers, ...(init?.headers as Record<string, string>) }, body });
  } catch {
    throw new ApiFailure(0, "network_error", "Cannot reach the SchemaSentinel API. Is the backend running?");
  }
  if (!res.ok) {
    let code = "http_error";
    let msg = `Request failed (${res.status})`;
    let details: unknown;
    try {
      const j = await res.json();
      if (j?.error) {
        code = j.error.code ?? code;
        msg = j.error.message ?? msg;
        details = j.error.details;
      }
    } catch { /* non-JSON error body */ }
    throw new ApiFailure(res.status, code, msg, details);
  }
  if (res.status === 204) return undefined as T;
  if (init?.raw) return (await res.text()) as T;
  return (await res.json()) as T;
}

export const get = <T,>(p: string) => request<T>(p);
export const post = <T,>(p: string, json?: unknown) => request<T>(p, { method: "POST", json: json ?? {} });
export const put = <T,>(p: string, json: unknown) => request<T>(p, { method: "PUT", json });
export const del = (p: string) => request<void>(p, { method: "DELETE" });
export const upload = <T,>(p: string, form: FormData, method = "POST") => request<T>(p, { method, body: form });

// ---------------------------------------------------------------------------------------------------- types
export type Severity = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW" | "INFORMATIONAL" | "UNVERIFIED";
export const SEVERITIES: Severity[] = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFORMATIONAL", "UNVERIFIED"];

export interface JobOut { id: string; analysis_id: string; kind: string; status: string; created_at: string; started_at?: string | null; finished_at?: string | null; overdue: boolean; result?: Record<string, unknown> | null; error?: string | null }
export interface AnalysisOut {
  id: string; name: string; status: string; mode?: string | null; repository_path?: string | null; pg_major?: number | null;
  overall_severity?: Severity | null; overall_score?: number | null; report_source?: string | null; error?: string | null;
  created_at: string; updated_at: string; migration_count: number; finding_counts: Partial<Record<Severity, number>>;
  stages: Record<string, boolean>; jobs: JobOut[];
}
export interface Page<T> { items: T[]; total: number; limit: number; offset: number }
export interface Evidence { evidence_id: string; type: string; reference: string; line?: number | null; statement?: string | null; schema_object?: string | null; verification_result: string; detail: string; finding_id?: string }
export interface AffectedCode { file: string; line: number; function?: string | null; confidence: string; snippet: string; query_source?: string | null; transitive_callers?: string[] }
export interface Recommendation { summary: string; steps: { phase: string; title: string; detail: string; sql?: string; deploy_order?: number; deferred?: boolean }[]; rollback_notes: string[]; safer_sql: string[] }
export interface Finding {
  finding_id: string; rule_id: string; rule_name: string; severity: Severity; risk_category: string; schema_object: string; description: string;
  evidence: Evidence[]; affected_code: AffectedCode[]; affected_files: string[]; affected_functions: string[]; source_locations: string[];
  compatibility_status: string; verification_status: string; recommendation?: Recommendation | null; migration_file?: string | null; statement_index?: number | null;
  line?: number | null; severity_reason: string; score: number; score_factors: { name: string; points: number; reason: string }[]; unverified_conditions: string[]; verified?: boolean;
}
export interface MigrationRow { id: string; ordinal: number; filename: string; kind?: string | null; identifier?: string | null; parent_identifier?: string | null; source: string; sha256?: string | null; statement_count?: number | null; affected_tables: string[]; errors: string[]; unsupported: { line?: number; reason: string }[] }
export interface StatementRow { index: number; migration_file: string; line_start: number; line_end: number; kind: string; support: string; sql: string; tables?: string[]; columns?: string[]; operations?: string[]; error?: string | null; unresolved?: boolean }
export interface SchemaChange { change_id: string; change_type: string; object_id: string; table?: string | null; column?: string | null; confidence: string; source: string; migration_file?: string | null; line_start?: number | null; before?: unknown; after?: unknown }
export interface DepNode { id: string; layer: string; label: string; file?: string | null; line?: number | null; table?: string; column?: string }
export interface DepEdge { source: string; target: string; kind: string; confidence: "DIRECT" | "INFERRED" | "UNRESOLVED"; dep_ids?: string[] }
export interface DepGraph { layers: string[]; nodes: DepNode[]; edges: DepEdge[]; truncated: boolean }
export interface DepRow { dep_id: string; file: string; line: number; kind: string; table: string; columns?: string | null; function?: string | null; confidence: string; snippet: string; query_source?: string; resolution?: string; notes?: string[]; model_class?: string | null }
export interface EventRow { id: number; job_id?: string | null; seq: number; ts: string; type: string; node?: string | null; tool?: string | null; status?: string | null; summary?: string | null; data: Record<string, unknown> }
export interface LlmSwitchState { enabled: boolean; changed_at: string | null; source: "default" | "stored" }
export interface LlmStatus { status: string; reachable: boolean; model_installed: boolean; detail: string; provider: string; base_url: string; model: string; configured_mode: string; pull_command: string; installed_models?: string[]; configuration: Record<string, unknown>; switch?: LlmSwitchState }
export interface AdminLlm extends LlmSwitchState { model: string; status: string; detail: string }

/** Admin API calls carry the admin password as a bearer token. */
export const adminGet = <T,>(p: string, token: string) => request<T>(`/admin${p}`, { headers: { Authorization: `Bearer ${token}` } });
export const adminPut = <T,>(p: string, token: string, json: unknown) =>
  request<T>(`/admin${p}`, { method: "PUT", json, headers: { Authorization: `Bearer ${token}` } });
export interface HealthDeps {
  database: { status: string; migration_revision?: string; detail?: string }; sandbox_local_postgres: { status: string; detail: string }; sandbox_docker: { status: string; detail: string };
  git: { status: string }; llm: { status: string; detail: string; model: string }; repository_roots: string[]; limits: Record<string, unknown>; configured_mode: string; overall: string;
}
export interface Report {
  analysis_id: string; generated_at: string; execution_status: string;
  mode: { mode: string; label: string; degraded?: boolean; llm?: { model: string; calls: number; failures: number } | null; notes: string[] };
  inputs: Record<string, unknown>; overall: { severity: Severity | null; score: number | null; counts: Record<string, number> };
  findings: Finding[]; verified_finding_ids: string[]; unresolved_finding_ids: string[]; attention_order: string[]; discarded_findings: unknown[];
  migration_sequence?: { ok: boolean; issues: { code: string; severity: string; message: string }[]; provided_order: string[]; suggested_order?: string[] | null } | null;
  schema_changes: { type: string; object: string; confidence: string; migration_file?: string; line?: number }[];
  application_dependencies?: { dependencies: number; unresolved: number; models: number } | null;
  sandbox?: { status: string; backend: string; server_version?: string; executed: number; failed: number; data_provenance: string; duration_ms: number; cleanup?: Record<string, unknown> | null;
    statements: { index: number; migration_file: string; line_start: number; status: string; error?: { sqlstate?: string; message?: string } | null; note?: string | null; duration_ms: number }[];
    not_executed: { migration_file: string; line: number; status: string; reason?: string }[] } | null;
  compatibility: Record<string, unknown>; recommendations: { finding_id: string; severity: string; schema_object: string; summary: string; steps: Recommendation["steps"]; safer_sql: string[]; rollback_notes: string[] }[];
  investigation: { rounds: number; max_rounds: number; diagnostic_operations_used: number; max_diagnostic_operations: number; stop_reason?: string | null; planner_log: Record<string, unknown>[]; tool_executions: { seq: number; tool: string; status: string; requested_by: string; duration_ms: number; summary: string; error?: string | null; counted: boolean }[]; node_trace: string[] };
  narrative: { source: string; model?: string | null; executive_summary: string; finding_explanations: Record<string, string>; migration_strategy: string; rejected: string[] };
  notes: string[]; errors: string[]; limitations: string[];
}
