// Vergleicht die tatsächlich registrierten Routen (JSON von stdin: [[path,[methods]],...]) mit api/openapi.yaml + api/fragments/*.yaml.
// Ausgabe: fehlend im Vertrag / im Vertrag, aber nicht implementiert. Exit 1 bei Abweichung.
const fs = require("fs"), path = require("path");
const root = path.resolve(__dirname, "..");
const files = [path.join(root, "api/openapi.yaml"), ...fs.readdirSync(path.join(root, "api/fragments")).filter(f => f.endsWith(".yaml")).map(f => path.join(root, "api/fragments", f))];
const norm = p => p.replace(/\{[^}]+\}/g, "{}");
const spec = new Map(); // key "METHOD path" -> file
for (const f of files) {
  const lines = fs.readFileSync(f, "utf8").split(/\r?\n/);
  let inPaths = false, cur = null, ind = -1;
  for (const l of lines) {
    if (/^paths:\s*$/.test(l)) { inPaths = true; continue; }
    if (inPaths && /^\S/.test(l)) { inPaths = false; cur = null; }
    if (!inPaths) continue;
    let m = l.match(/^(\s+)['"]?(\/[^'":]*)['"]?:\s*$/);
    if (m) { cur = m[2]; ind = m[1].length; continue; }
    m = l.match(/^(\s+)(get|post|put|patch|delete):/);
    if (m && cur && m[1].length > ind) spec.set(m[2].toUpperCase() + " " + norm(cur), path.relative(root, f).replace(/\\/g, "/"));
  }
}
const routes = JSON.parse(fs.readFileSync(0, "utf8"));
const impl = new Set();
for (const [p, ms] of routes) for (const m of ms) impl.add(m + " " + norm(p));
const ignore = new Set(["GET /healthz"]);
const missing = [...impl].filter(k => !spec.has(k) && !ignore.has(k)).sort();
const extra = [...spec.keys()].filter(k => !impl.has(k)).sort();
console.log(`implementiert: ${impl.size}, im Vertrag: ${spec.size}`);
console.log(`\nNicht im Vertrag (${missing.length}):`); missing.forEach(k => console.log("  " + k));
console.log(`\nIm Vertrag, aber nicht implementiert (${extra.length}):`); extra.forEach(k => console.log("  " + k + "   [" + spec.get(k) + "]"));
process.exit(missing.length || extra.length ? 1 : 0);
