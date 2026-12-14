// Wächter gegen brechende Vertragsänderungen: vergleicht den aktuellen Vertrag (api/ im Arbeitsbaum) mit einer Grundlinie.
//   node tools/apidiff.js <grundlinie> [aktuell] [--out bericht.md]
//   <grundlinie>/<aktuell>: gebündelte Datei (.yaml/.json, z. B. zuletzt an Lovable gegebener Vertrag), api-Verzeichnis
//                           oder git:<ref> (z. B. git:origin/main, git:v2.1.0)
// Brechend: entfernte Operation, entfernter Antwort-Status, entfernte Antwort-Eigenschaft, geänderter Typ einer
//   Antwort-Eigenschaft, entfernter Enum-Wert (Anfrage und Antwort), neue Pflicht-Eigenschaft im Anfrage-Body,
//   neuer Pflicht-Parameter (query/header), Body neu verpflichtend.
// Exit 1 bei brechenden Änderungen – außer jede steht im Abschnitt der aktuellen Version (api/VERSION) in api/CHANGELOG.md
// auf einer Zeile mit „BREAKING (abgestimmt)“ und ihrer Kennung in Backticks, z. B.
//   - BREAKING (abgestimmt): `removed-operation GET /api/foo` – mit Lovable am 2026-12-01 abgestimmt
// Ausgabe: Markdown (stdout oder --out).
"use strict";
const fs = require("fs"), path = require("path");
const L = require("./apilib.js");

const args = process.argv.slice(2);
const opt = k => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : null; };
const pos = args.filter((a, i) => !a.startsWith("--") && !(i > 0 && args[i - 1].startsWith("--")));
if (!pos[0]) { console.error("Aufruf: node tools/apidiff.js <grundlinie> [aktuell] [--out datei.md]"); process.exit(2); }
const base = L.loadSpec(pos[0]), cur = L.loadSpec(pos[1] || null);
for (const [n, r] of [["Grundlinie", base], ["Aktuell", cur]]) {
  if (r.errors.length) { console.error(`${n}: Vertrag fehlerhaft:\n  ` + r.errors.join("\n  ")); process.exit(2); }
}
const A = base.spec, B = cur.spec;
const norm = p => p.replace(/\{[^}]+\}/g, "{}");
const findings = [], info = [];
const brk = (id, text) => findings.push({ id, text });

// ---------------------------------------------------------------- Schemas
function typesOf(doc, s) {
  s = L.deref(doc, s) || {};
  if (s.type) return new Set([].concat(s.type));
  if (s.properties) return new Set(["object"]);
  if (s.items) return new Set(["array"]);
  if (s.const !== undefined) return new Set([s.const === null ? "null" : typeof s.const === "number" ? "number" : typeof s.const]);
  for (const k of ["oneOf", "anyOf"]) if (s[k]) { const out = new Set(); for (const x of s[k]) typesOf(doc, x).forEach(t => out.add(t)); return out; }
  if (s.allOf) { for (const x of s.allOf) { const t = typesOf(doc, x); if (t.size) return t; } }
  return new Set();
}
/** Eigenschaften, Pflichtfelder, Enum, items eines Schemas (allOf vereinigt, oneOf/anyOf: Vereinigung der Zweige). */
function shape(doc, s, seen = new Set()) {
  const out = { props: {}, required: new Set(), enum: null, items: null };
  const visit = (x, branch) => {
    if (!x || typeof x !== "object") return;
    if (x.$ref) { if (seen.has(x.$ref)) return; seen = new Set(seen).add(x.$ref); return visit(L.resolvePointer(doc, x.$ref), branch); }
    for (const [k, v] of Object.entries(x.properties || {})) if (!(k in out.props)) out.props[k] = v;
    if (!branch) for (const r of x.required || []) out.required.add(r);
    if (Array.isArray(x.enum)) out.enum = new Set([...(out.enum || []), ...x.enum]);
    if (x.items && !out.items) out.items = x.items;
    for (const y of x.allOf || []) visit(y, branch);
    for (const y of [...(x.oneOf || []), ...(x.anyOf || [])]) visit(y, true);
  };
  visit(s, false);
  return out;
}
const fmtT = t => [...t].sort().join("|") || "?";

function cmpResponse(key, ptr, a, b, depth = 0, seen = new Set()) {
  if (depth > 12 || !a || !b) return;
  const sig = JSON.stringify([a.$ref, b.$ref, ptr.split(".").length]);
  if (a.$ref && seen.has(sig)) return;
  seen = new Set(seen).add(sig);
  const ta = typesOf(A, a), tb = typesOf(B, b);
  if (ta.size && tb.size && fmtT(ta) !== fmtT(tb)) {
    brk(`response-type-changed ${key} ${ptr}`, `Typ der Antwort-Eigenschaft \`${ptr}\` geändert: ${fmtT(ta)} → ${fmtT(tb)}`);
    return;
  }
  const sa = shape(A, a), sb = shape(B, b);
  if (sa.enum && sb.enum) for (const v of sa.enum) if (!sb.enum.has(v)) brk(`response-enum-removed ${key} ${ptr}=${v}`, `Enum-Wert \`${v}\` in Antwort \`${ptr}\` entfernt`);
  if (sa.enum && sb.enum) for (const v of sb.enum) if (!sa.enum.has(v)) info.push(`${key}: neuer Enum-Wert \`${v}\` in Antwort \`${ptr}\` (Oberfläche muss unbekannte Werte tolerieren)`);
  for (const [k, v] of Object.entries(sa.props)) {
    if (!(k in sb.props)) brk(`removed-response-property ${key} ${ptr}.${k}`, `Antwort-Eigenschaft \`${ptr}.${k}\` entfernt`);
    else cmpResponse(key, `${ptr}.${k}`, v, sb.props[k], depth + 1, seen);
  }
  for (const k of Object.keys(sb.props)) if (!(k in sa.props)) info.push(`${key}: neue Antwort-Eigenschaft \`${ptr}.${k}\``);
  if (sa.items && sb.items) cmpResponse(key, `${ptr}[]`, sa.items, sb.items, depth + 1, seen);
}

function cmpRequest(key, ptr, a, b, depth = 0, seen = new Set()) {
  if (depth > 12 || !b) return;
  const sig = JSON.stringify([a && a.$ref, b.$ref, ptr.split(".").length]);
  if (b.$ref && seen.has(sig)) return;
  seen = new Set(seen).add(sig);
  const sa = a ? shape(A, a) : { props: {}, required: new Set(), enum: null, items: null }, sb = shape(B, b);
  if (sa.enum && sb.enum) for (const v of sa.enum) if (!sb.enum.has(v)) brk(`request-enum-removed ${key} ${ptr}=${v}`, `Enum-Wert \`${v}\` in Anfrage \`${ptr}\` entfernt`);
  for (const r of sb.required) {
    if (!sa.required.has(r)) brk(`new-required-request-property ${key} ${ptr}.${r}`, `Anfrage-Eigenschaft \`${ptr}.${r}\` neu verpflichtend`);
  }
  for (const [k, v] of Object.entries(sb.props)) if (k in sa.props) cmpRequest(key, `${ptr}.${k}`, sa.props[k], v, depth + 1, seen);
  if (sa.items && sb.items) cmpRequest(key, `${ptr}[]`, sa.items, sb.items, depth + 1, seen);
}

const jsonSchema = (doc, content) => {
  for (const [m, v] of Object.entries(content || {})) if (/json/.test(m) && v && v.schema) return v.schema;
  return null;
};

// ---------------------------------------------------------------- Operationen
const opsA = new Map(L.operations(A).map(o => [`${o.method} ${norm(o.path)}`, o]));
const opsB = new Map(L.operations(B).map(o => [`${o.method} ${norm(o.path)}`, o]));
for (const [k, oa] of opsA) {
  const key = `${oa.method} ${oa.path}`;
  const ob = opsB.get(k);
  if (!ob) {
    const dep = oa.op.deprecated ? ` (abgekündigt seit ${oa.op["x-deprecated-since"] || "?"})` : " – ohne vorherige Abkündigung (deprecated + x-deprecated-since)";
    brk(`removed-operation ${key}`, `Operation entfernt${dep}`);
    continue;
  }
  // Parameter
  const pa = new Map(oa.params.map(p => [`${p.in}:${p.name}`, p]));
  for (const p of ob.params) {
    if ((p.in === "query" || p.in === "header") && p.required && !(pa.get(`${p.in}:${p.name}`) || {}).required) {
      brk(`new-required-param ${key} ${p.in}:${p.name}`, `Parameter \`${p.name}\` (${p.in}) neu verpflichtend`);
    }
    const old = pa.get(`${p.in}:${p.name}`);
    if (old) {
      const ea = shape(A, old.schema).enum, eb = shape(B, p.schema).enum;
      if (ea && eb) for (const v of ea) if (!eb.has(v)) brk(`request-enum-removed ${key} ${p.in}:${p.name}=${v}`, `Enum-Wert \`${v}\` im Parameter \`${p.name}\` entfernt`);
    }
  }
  // Anfrage-Body
  const ra = L.deref(A, oa.op.requestBody), rb = L.deref(B, ob.op.requestBody);
  if (rb && rb.required && !(ra && ra.required)) brk(`request-body-required ${key}`, "Anfrage-Body neu verpflichtend");
  if (rb) { const sb = jsonSchema(B, rb.content); if (sb) cmpRequest(key, "body", ra ? jsonSchema(A, ra.content) : null, sb); }
  // Antworten
  const resA = oa.op.responses || {}, resB = ob.op.responses || {};
  for (const st of Object.keys(resA)) {
    if (!(st in resB)) { brk(`removed-status ${key} ${st}`, `Antwort-Status ${st} entfernt`); continue; }
    const xa = L.deref(A, resA[st]) || {}, xb = L.deref(B, resB[st]) || {};
    const sa = jsonSchema(A, xa.content), sb = jsonSchema(B, xb.content);
    if (sa && sb) cmpResponse(key, `${st}`, sa, sb);
    else if (sa && !sb) brk(`removed-response-body ${key} ${st}`, `JSON-Antwort zu Status ${st} entfernt`);
  }
  for (const st of Object.keys(resB)) if (!(st in resA)) info.push(`${key}: neuer Antwort-Status ${st}`);
  if (ob.op.deprecated && !oa.op.deprecated) info.push(`${key}: abgekündigt (x-deprecated-since ${ob.op["x-deprecated-since"] || "FEHLT"})`);
}
for (const [k, ob] of opsB) if (!opsA.has(k)) info.push(`neue Operation ${ob.method} ${ob.path}`);

// ---------------------------------------------------------------- Freigaben aus CHANGELOG
const version = (B.info || {}).version || L.readVersion() || "";
const allowed = new Set();
try {
  const cl = fs.readFileSync(path.join(L.ROOT, "api/CHANGELOG.md"), "utf8").split(/\r?\n/);
  let inSec = false;
  for (const l of cl) {
    const h = l.match(/^##\s+\[?v?(\d+\.\d+\.\d+[^\]\s]*)\]?/);
    if (h) { inSec = h[1] === version; continue; }
    if (inSec && l.includes("BREAKING (abgestimmt)")) for (const m of l.matchAll(/`([^`]+)`/g)) allowed.add(m[1].trim());
  }
} catch { /* ohne CHANGELOG keine Freigaben */ }

const open = findings.filter(f => !allowed.has(f.id));
const md = [
  `# Vertragsvergleich ${(A.info || {}).version || pos[0]} → ${version || "aktuell"}`, "",
  `Grundlinie: \`${pos[0]}\` · Aktuell: \`${pos[1] || "api/ (Arbeitsbaum)"}\``, "",
  `## Brechende Änderungen: ${findings.length} (${findings.length - open.length} abgestimmt, ${open.length} offen)`, "",
];
if (findings.length) {
  md.push("| Status | Kennung | Änderung |", "|---|---|---|");
  for (const f of findings) md.push(`| ${allowed.has(f.id) ? "abgestimmt" : "**OFFEN**"} | \`${f.id}\` | ${f.text.replace(/\|/g, "\\|")} |`);
  md.push("");
}
md.push(`## Nicht brechend: ${info.length}`, "");
for (const i of info.slice(0, 400)) md.push(`- ${i}`);
if (info.length > 400) md.push(`- … ${info.length - 400} weitere`);
if (open.length) md.push("", `Freigabe: im Abschnitt \`## ${version}\` von api/CHANGELOG.md je Kennung eine Zeile „- BREAKING (abgestimmt): \`<kennung>\` – Begründung“.`);
const text = md.join("\n") + "\n";
if (opt("--out")) fs.writeFileSync(opt("--out"), text); else process.stdout.write(text);
process.exit(open.length ? 1 : 0);
