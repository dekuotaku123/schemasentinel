import type { Severity } from "./api";

export const sevClass: Record<Severity, string> = {
  CRITICAL: "text-sev-critical border-sev-critical/50 bg-sev-critical/10",
  HIGH: "text-sev-high border-sev-high/50 bg-sev-high/10",
  MEDIUM: "text-sev-medium border-sev-medium/50 bg-sev-medium/10",
  LOW: "text-sev-low border-sev-low/50 bg-sev-low/10",
  INFORMATIONAL: "text-sev-info border-sev-info/40 bg-sev-info/10",
  UNVERIFIED: "text-sev-unverified border-sev-unverified/50 bg-sev-unverified/10",
};
export const sevColor: Record<Severity, string> = {
  CRITICAL: "#f0556a", HIGH: "#f08a4b", MEDIUM: "#e6c14e", LOW: "#6cb8e6", INFORMATIONAL: "#8b98a8", UNVERIFIED: "#b58cf0",
};

export function fmtTime(iso?: string | null): string {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "–" : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });
}
export function fmtDuration(ms?: number | null): string {
  if (ms == null) return "–";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
}
export function fmtBytes(n?: number): string {
  if (n == null) return "–";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)} MB`;
  if (n >= 1000) return `${(n / 1000).toFixed(0)} KB`;
  return `${n} B`;
}
export function download(name: string, text: string, mime: string) {
  const url = URL.createObjectURL(new Blob([text], { type: mime }));
  const a = document.createElement("a");
  a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function safeFileName(s: string): string {
  return s.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^\.+/, "").slice(0, 80) || "report";
}
export function isHighRisk(s?: Severity | null): boolean { return s === "CRITICAL" || s === "HIGH"; }
export function relTime(iso?: string | null): string {
  if (!iso) return "–";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}
