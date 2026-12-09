import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SRC = resolve(__dirname, "..");
const STATIC_IMPORT = /^\s*(?:import|export)\s+(?!type\b)[^"';]*?from\s+["']([^"']+)["']|^\s*import\s+["']([^"']+)["']/gm;

function resolveModule(from: string, spec: string): string | null {
  const base = resolve(dirname(from), spec);
  for (const candidate of [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`, `${base}/index.tsx`]) {
    if (existsSync(candidate) && /\.tsx?$/.test(candidate)) return candidate;
  }
  return null;
}

function staticClosure(entry: string): { files: Set<string>; packages: Set<string> } {
  const files = new Set<string>();
  const packages = new Set<string>();
  const queue = [entry];
  while (queue.length > 0) {
    const file = queue.pop() as string;
    if (files.has(file)) continue;
    files.add(file);
    const source = readFileSync(file, "utf8");
    for (const match of source.matchAll(STATIC_IMPORT)) {
      const spec = match[1] ?? match[2] ?? "";
      if (spec.startsWith(".")) {
        const next = resolveModule(file, spec);
        if (next) queue.push(next);
      } else {
        packages.add(spec);
      }
    }
  }
  return { files, packages };
}

describe("entry bundle static import graph", () => {
  it("does not statically reach maplibre-gl runtime code from main.tsx", () => {
    const { packages } = staticClosure(resolve(SRC, "main.tsx"));
    const runtime = [...packages].filter((name) => name.startsWith("maplibre-gl") && !name.endsWith(".css"));
    expect(runtime).toEqual([]);
  });

  it("does not statically reach the dashboard, account or login pages from the router", () => {
    const { files } = staticClosure(resolve(SRC, "main.tsx"));
    const names = [...files].map((file) => file.slice(SRC.length + 1));
    expect(names).not.toContain("routes/DashboardPage.tsx");
    expect(names).not.toContain("routes/AccountPage.tsx");
    expect(names).not.toContain("routes/LoginPage.tsx");
  });
});
