/**
 * Regenerate src/components/site-intelligence/countries.ts from the backend vocabulary.
 *
 *   node scripts/build-countries.mjs ../hakase-site-intelligence/site_intelligence/normalization/data/countries.csv
 *
 * The CSV lists several spellings per ISO code; the shortest non-abbreviated name becomes the
 * display name and the rest become search aliases. DISPLAY_OVERRIDES fixes the cases where the
 * shortest name is not the one an operator expects.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const DISPLAY_OVERRIDES = { GB: "United Kingdom" };

const here = dirname(fileURLToPath(import.meta.url));
const csvPath = process.argv[2] ??
  resolve(here, "../../hakase-site-intelligence/site_intelligence/normalization/data/countries.csv");
const out = resolve(here, "../src/components/site-intelligence/countries.ts");

const lines = readFileSync(csvPath, "utf8").trim().split(/\r?\n/);
const header = lines.shift().split(",").map((h) => h.trim());
const iName = header.indexOf("name");
const iIso = header.indexOf("iso2");
if (iName < 0 || iIso < 0) throw new Error("countries.csv must have `name` and `iso2` columns");

const byCode = new Map();
for (const line of lines) {
  // names may contain commas inside quotes; split on the LAST comma instead of the first
  const cut = line.lastIndexOf(",");
  const name = line.slice(0, cut).trim().replace(/^"|"$/g, "");
  const code = line.slice(cut + 1).trim().toUpperCase();
  if (code.length !== 2) continue;
  if (!byCode.has(code)) byCode.set(code, []);
  byCode.get(code).push(name);
}

const entries = [...byCode.entries()].map(([code, names]) => {
  const candidates = names.filter((n) => n.length > 3);
  const shortest = (candidates.length ? candidates : names).sort((a, b) => a.length - b.length || a.localeCompare(b))[0];
  const display = DISPLAY_OVERRIDES[code] ?? shortest;
  const aliases = [...new Set(names.filter((n) => n !== display))].sort();
  return { code, name: display, aliases };
}).sort((a, b) => a.name.localeCompare(b.name));

const previous = readFileSync(out, "utf8");
const head = previous.slice(0, previous.indexOf("export const COUNTRIES"));
const tail = previous.slice(previous.indexOf("];", previous.indexOf("export const COUNTRIES")) + 2);
const body = entries
  .map((e) => `  { code: ${JSON.stringify(e.code)}, name: ${JSON.stringify(e.name)}, aliases: ${JSON.stringify(e.aliases)} },`)
  .join("\n");
writeFileSync(out, `${head}export const COUNTRIES: readonly Country[] = [\n${body}\n];${tail}`);
console.log(`countries.ts: ${entries.length} ISO codes written from ${csvPath}`);
