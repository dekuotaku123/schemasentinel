import { describe, expect, it } from "vitest";
import { fmtBytes, fmtDuration, isHighRisk, safeFileName } from "./format";

describe("format helpers", () => {
  it("formats durations", () => {
    expect(fmtDuration(12)).toBe("12 ms");
    expect(fmtDuration(1500)).toBe("1.50 s");
    expect(fmtDuration(undefined)).toBe("–");
  });
  it("formats bytes", () => {
    expect(fmtBytes(2_000_000)).toBe("2.0 MB");
    expect(fmtBytes(512)).toBe("512 B");
  });
  it("sanitises download names", () => {
    expect(safeFileName("../../etc/passwd report")).toBe("_.._etc_passwd_report");
    expect(safeFileName("...")).toBe("report");
    expect(safeFileName("a b/c")).toBe("a_b_c");
  });
  it("classifies high risk", () => {
    expect(isHighRisk("CRITICAL")).toBe(true);
    expect(isHighRisk("MEDIUM")).toBe(false);
    expect(isHighRisk(null)).toBe(false);
  });
});
