import { expect, test } from "bun:test";
import { hasHighIssue, hasMedIssue } from "../../src/pipeline/refine-direct.ts";

const medOnly = "SUMMARY: neck thin\n\nISSUES:\n1. [MED] [modules: neck] thin. FIX: widen.\n2. [LOW] [modules: boot] small toe.";

test("a MED-only diagnosis keeps refine going", () => {
  expect(hasHighIssue(medOnly)).toBe(false);
  expect(hasMedIssue(medOnly)).toBe(true);
});

test("LOW-only and clean diagnoses finish", () => {
  expect(hasMedIssue("ISSUES:\n1. [LOW] [modules: boot] small toe.")).toBe(false);
  expect(hasMedIssue("ISSUES: (none — no [MED] issues remain)")).toBe(false);
});
