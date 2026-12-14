// Trägt x-permission / x-permission-conditional / x-feature / x-gates in die Vertragsdateien ein – aus den Vorschlägen der
// statischen Vertragsprüfung (Zeilen "CONTRACT-ANNOTATE {...}" in der Ausgabe von tools/servertest.sh).
//   bash tools/servertest.sh contract > /tmp/log.txt; node tools/apiannotate.js /tmp/log.txt [--dry]
// Ändert nur die vier Schlüssel direkt unter der Operation (Blockstil), alles andere bleibt Zeichen für Zeichen erhalten.
// x-enforced-in-db pflegt man von Hand (Schranken in SQL-Triggern o. Ä., die die statische Analyse nicht sieht).
"use strict";
const fs = require("fs"), path = require("path");
const ROOT = path.resolve(__dirname, "..");
const KEYS = ["x-permission", "x-permission-conditional", "x-feature", "x-gates"];

const fmt = v => Array.isArray(v) ? `[${v.join(", ")}]` : String(v);

function locate(lines, p, method) {
  const pi = lines.findIndex(l => /^paths:\s*$/.test(l));
  if (pi < 0) return null;
  const esc = p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const rx = new RegExp(`^(\\s+)(["']?)${esc}\\2:\\s*(#.*)?$`);
  let start = -1, ind = 0;
  for (let i = pi + 1; i < lines.length; i++) {
    if (/^\S/.test(lines[i])) break;
    const m = lines[i].match(rx);
    if (m) { start = i; ind = m[1].length; break; }
  }
  if (start < 0) return null;
  for (let i = start + 1; i < lines.length; i++) {
    const l = lines[i];
    if (!l.trim() || /^\s*#/.test(l)) continue;
    const li = l.match(/^(\s*)/)[1].length;
    if (li <= ind) break;
    const m = l.match(new RegExp(`^(\\s+)${method}:\\s*(.*)$`));
    if (m && m[1].length > ind) {
      if (m[2] && !m[2].startsWith("#")) return { flow: true };
      let ci = null;
      for (let j = i + 1; j < lines.length; j++) if (lines[j].trim() && !/^\s*#/.test(lines[j])) { ci = lines[j].match(/^(\s*)/)[1].length; break; }
      return { at: i, ind: m[1].length, child: ci && ci > m[1].length ? ci : m[1].length + 2 };
    }
  }
  return null;
}

function apply(file, sugg, dry) {
  const full = path.join(ROOT, "api", file);
  const text = fs.readFileSync(full, "utf8");
  const eol = text.includes("\r\n") ? "\r\n" : "\n";
  const lines = text.split(/\r?\n/);
  const out = [];
  for (const s of sugg) {
    const loc = locate(lines, s.path, s.method.toLowerCase());
    if (!loc || loc.flow) { out.push(`  ÜBERSPRUNGEN ${s.method} ${s.path}: ${loc ? "Operation im Flussstil" : "nicht gefunden"}`); continue; }
    // vorhandene Schlüssel (direkte Kinder) entfernen
    let end = loc.at + 1;
    while (end < lines.length && (!lines[end].trim() || lines[end].match(/^(\s*)/)[1].length >= loc.child)) end++;
    for (let i = end - 1; i > loc.at; i--) {
      const l = lines[i];
      if (l.match(/^(\s*)/)[1].length === loc.child && KEYS.some(k => l.trimStart().startsWith(k + ":"))) lines.splice(i, 1);
    }
    const pad = " ".repeat(loc.child), add = [];
    add.push(`${pad}x-permission: ${fmt(s["x-permission"])}`);
    if ((s["x-permission-conditional"] || []).length) add.push(`${pad}x-permission-conditional: ${fmt(s["x-permission-conditional"])}`);
    add.push(`${pad}x-feature: ${fmt(s["x-feature"])}`);
    add.push(`${pad}x-gates: ${fmt(s["x-gates"] || [])}`);
    lines.splice(loc.at + 1, 0, ...add);
    out.push(`  ${s.method} ${s.path}: ${add.map(a => a.trim()).join("; ")}`);
  }
  if (!dry) fs.writeFileSync(full, lines.join(eol));
  return out;
}

const args = process.argv.slice(2), dry = args.includes("--dry");
const src = args.find(a => !a.startsWith("--"));
const text = fs.readFileSync(src || 0, "utf8");
const sugg = text.split(/\r?\n/).filter(l => l.startsWith("CONTRACT-ANNOTATE ")).map(l => JSON.parse(l.slice(18)));
const byFile = new Map();
for (const s of sugg) {
  if (!s.file) { console.log(`ohne Datei: ${s.method} ${s.path}`); continue; }
  if (!byFile.has(s.file)) byFile.set(s.file, []);
  byFile.get(s.file).push(s);
}
for (const [f, list] of byFile) {
  console.log(`${f} (${list.length})`);
  apply(f, list, dry).forEach(l => console.log(l));
}
console.log(`${sugg.length} Vorschläge${dry ? " (nur Anzeige)" : " eingetragen"}`);
