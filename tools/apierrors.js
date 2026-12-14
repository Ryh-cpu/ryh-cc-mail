// Fehlercode-Katalog pflegen: api/fragments/errors.yaml (components.schemas.ErrorCode + ErrorBody) und die Tabelle in
// docs/API-VERTRAG.md (zwischen <!-- ERRORCODES:BEGIN --> und <!-- ERRORCODES:END -->).
// Quelle der Codes ist die statische Prüfung im Testlauf (AST über core/ccm + ccm.fail in core/sql), Zeile "CONTRACT-ERRORS {...}":
//   bash tools/servertest.sh contract > /tmp/log.txt; node tools/apierrors.js /tmp/log.txt   (neue Codes mit TODO-Text, Status aktualisiert)
//   node tools/apierrors.js --doc                                                          (nur Tabelle neu schreiben)
//   node tools/apierrors.js --format                                                       (errors.yaml neu formatieren + Tabelle)
// Beschreibungen (de/en) pflegt man in errors.yaml; das Werkzeug behält sie.
"use strict";
const fs = require("fs"), path = require("path");
const L = require("./apilib.js");
const FILE = path.join(L.ROOT, "api/fragments/errors.yaml");
const DOC = path.join(L.ROOT, "docs/API-VERTRAG.md");

const q = s => JSON.stringify(String(s ?? ""));

function read() {
  if (!fs.existsSync(FILE)) return {};
  const d = L.yaml.load(fs.readFileSync(FILE, "utf8"));
  return ((((d || {}).components || {}).schemas || {}).ErrorCode || {})["x-error-codes"] || {};
}

function write(codes) {
  const names = Object.keys(codes).sort();
  const st = v => Array.isArray(v) ? (v.length === 1 ? String(v[0]) : `[${v.join(", ")}]`) : String(v);
  const out = [
    "# Fehlercode-Katalog (gepflegt mit tools/apierrors.js; Beschreibungen hier von Hand). Jeder Code, den die API ausgeben kann,",
    "# steht hier – geprüft von core/tests/contract/test_static.py (statisch) und test_runtime.py (jede Fehlerantwort der Tests).",
    "openapi: 3.1.0",
    "info:",
    "  title: RyhCC Mail API – Fragment Fehlercodes",
    "  version: 1.0.0",
    "  description: |",
    "    Alle Fehlerantworten haben den Körper `ErrorBody` = `{ \"error\": \"<code>\", \"details\": {...}? }`.",
    "    `x-error-codes.<code>.status` nennt den HTTP-Status (Liste, wenn ein Code je nach Bereich unterschiedlich gemeldet wird).",
    "    Die Oberfläche zeigt Meldungen anhand des Codes (de/en/vi in der Oberfläche), nie den Rohtext.",
    "paths: {}",
    "components:",
    "  schemas:",
    "    ErrorBody:",
    "      type: object",
    "      required: [error]",
    "      additionalProperties: false",
    "      properties:",
    "        error: { $ref: \"#/components/schemas/ErrorCode\" }",
    "        details:",
    "          type: object",
    "          description: Zusatzangaben je Code, z. B. `fields` (Feld → Grund) bei `invalid`, `blockers` bei `send_blocked`, Kontingent bei `limit_reached`.",
    "    ErrorCode:",
    "      type: string",
    "      description: Maschinenlesbarer Fehlercode (siehe x-error-codes für Status und Bedeutung).",
    "      enum:",
    ...names.map(n => `        - ${n}`),
    "      x-error-codes:",
    ...names.map(n => `        ${n}: { status: ${st(codes[n].status)}, de: ${q(codes[n].de)}, en: ${q(codes[n].en)} }`),
    "",
  ];
  fs.writeFileSync(FILE, out.join("\n"));
}

function writeDoc(codes) {
  if (!fs.existsSync(DOC)) return false;
  const text = fs.readFileSync(DOC, "utf8");
  const b = "<!-- ERRORCODES:BEGIN -->", e = "<!-- ERRORCODES:END -->";
  if (!text.includes(b) || !text.includes(e)) return false;
  const esc = s => String(s ?? "").replace(/\|/g, "\\|");
  const rows = Object.keys(codes).sort().map(n => {
    const s = codes[n].status;
    return `| \`${n}\` | ${Array.isArray(s) ? s.join(", ") : s} | ${esc(codes[n].de)} | ${esc(codes[n].en)} |`;
  });
  const table = ["| Code | HTTP | Bedeutung | Meaning |", "|---|---|---|---|", ...rows].join("\n");
  fs.writeFileSync(DOC, text.slice(0, text.indexOf(b) + b.length) + "\n" + table + "\n" + text.slice(text.indexOf(e)));
  return true;
}

const args = process.argv.slice(2);
const codes = read();
if (args.includes("--format")) write(codes);
else if (!args.includes("--doc")) {
  const src = args.find(a => !a.startsWith("--"));
  const line = fs.readFileSync(src || 0, "utf8").split(/\r?\n/).find(l => l.startsWith("CONTRACT-ERRORS "));
  if (!line) { console.error("Keine Zeile CONTRACT-ERRORS in der Eingabe (Ausgabe von tools/servertest.sh)"); process.exit(2); }
  const found = JSON.parse(line.slice(16));
  let added = 0, changed = 0;
  for (const [code, statuses] of Object.entries(found)) {
    const s = statuses.length ? (statuses.length === 1 ? statuses[0] : statuses) : 400;
    if (!codes[code]) { codes[code] = { status: s, de: "TODO", en: "TODO" }; added++; console.log(`neu: ${code} (${s})`); }
    else {
      const old = [].concat(codes[code].status), now = [].concat(s);
      if (!now.every(x => old.includes(x))) {
        codes[code].status = [...new Set([...old, ...now])].sort((a, b) => a - b);
        if (codes[code].status.length === 1) codes[code].status = codes[code].status[0];
        changed++; console.log(`Status: ${code} ${old} -> ${codes[code].status}`);
      }
    }
  }
  for (const c of Object.keys(codes)) if (!(c in found)) console.log(`nur im Katalog (nicht im Code gefunden): ${c}`);
  write(codes);
  console.log(`${Object.keys(codes).length} Codes, ${added} neu, ${changed} Status geändert → api/fragments/errors.yaml`);
}
console.log(writeDoc(codes) ? "Tabelle in docs/API-VERTRAG.md aktualisiert" : "docs/API-VERTRAG.md ohne ERRORCODES-Marker – Tabelle nicht geschrieben");
