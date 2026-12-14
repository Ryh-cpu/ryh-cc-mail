// EIN in sich geschlossener OpenAPI-3.1-Vertrag für die Oberfläche (Lovable): api/openapi.yaml + alle api/fragments/*.yaml.
//   node tools/apibundle.js [--out api/dist/ryhcc-mail-api.yaml] [--json]
// - info.version aus api/VERSION, x-generated-from = Commit (+dirty, wenn api/ uncommittete Änderungen hat)
// - Abbruch (Exit 1) bei Namenskollisionen (gleicher Schema-/Antwort-/Parametername mit anderem Inhalt), doppelten
//   Operationen, nicht auflösbaren $ref oder YAML-Fehlern. Gleichnamige identische Komponenten werden zusammengelegt.
// - dateiübergreifende $ref werden lokal (#/components/...), globale security eines Fragments an dessen Operationen geschrieben.
"use strict";
const fs = require("fs"), path = require("path");
const L = require("./apilib.js");

const args = process.argv.slice(2);
const opt = k => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : null; };
const json = args.includes("--json");
const out = path.resolve(opt("--out") || path.join(L.ROOT, "api/dist", json ? "ryhcc-mail-api.json" : "ryhcc-mail-api.yaml"));

const version = L.readVersion();
if (!version) { console.error("api/VERSION fehlt"); process.exit(1); }
const { spec, errors } = L.merge(L.sourceFiles(), { version });
if (errors.length) {
  console.error(`Bündel nicht erzeugt – ${errors.length} Fehler:`);
  errors.forEach(e => console.error("  " + e));
  process.exit(1);
}
const commit = L.gitCommit();
spec.info = { ...spec.info, version, "x-generated-from": commit, "x-generated-at": new Date().toISOString().replace(/\.\d+Z$/, "Z") };
spec.info.description = (spec.info.description || "") +
  `\nGebündelter Vertrag ${version} (Commit ${commit}): openapi.yaml + ${L.sourceFiles().length - 1} Fragmente. ` +
  "Nicht von Hand ändern – Quelle ist api/ im Repository (tools/apibundle.js).\n";
fs.mkdirSync(path.dirname(out), { recursive: true });
fs.writeFileSync(out, json ? JSON.stringify(spec, null, 2) + "\n" : L.yaml.dump(spec, { lineWidth: 140, noRefs: true, quotingType: '"' }));
const ops = L.operations(spec).length, schemas = Object.keys((spec.components || {}).schemas || {}).length;
console.log(`${path.relative(process.cwd(), out)}: Version ${version}, ${ops} Operationen, ${schemas} Schemas, Commit ${commit}`);
