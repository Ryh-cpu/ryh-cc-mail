// Gemeinsame Hilfen der Vertragswerkzeuge (apicheck, apibundle, apidiff, apiannotate, apierrors).
// Lädt api/openapi.yaml + api/fragments/*.yaml, führt sie zu EINER OpenAPI-3.1-Struktur zusammen und meldet Kollisionen.
// Keine npm-Abhängigkeit: YAML-Parser js-yaml liegt fest versioniert unter tools/vendor/ (MIT).
"use strict";
const fs = require("fs"), path = require("path"), cp = require("child_process");
const yaml = require("./vendor/js-yaml.js");

const ROOT = path.resolve(__dirname, "..");
const METHODS = ["get", "put", "post", "delete", "options", "head", "patch", "trace"];
const COMPONENT_KINDS = ["schemas", "responses", "parameters", "examples", "requestBodies", "headers", "securitySchemes", "links", "callbacks", "pathItems"];

/** Quelldateien des Vertrags: [{name, text}] – aus dem Arbeitsbaum oder (ref) aus git. */
function sourceFiles(apiDir = path.join(ROOT, "api"), ref = null) {
  if (ref) {
    const list = cp.execFileSync("git", ["ls-tree", "--name-only", `${ref}:api/fragments`], { cwd: ROOT, encoding: "utf8" })
      .split(/\r?\n/).filter(f => f.endsWith(".yaml")).sort();
    const show = p => cp.execFileSync("git", ["show", `${ref}:${p}`], { cwd: ROOT, encoding: "utf8", maxBuffer: 64 << 20 });
    return [{ name: "openapi.yaml", text: show("api/openapi.yaml") },
      ...list.map(f => ({ name: "fragments/" + f, text: show("api/fragments/" + f) }))];
  }
  const frag = path.join(apiDir, "fragments");
  return [{ name: "openapi.yaml", text: fs.readFileSync(path.join(apiDir, "openapi.yaml"), "utf8") },
    ...fs.readdirSync(frag).filter(f => f.endsWith(".yaml")).sort()
      .map(f => ({ name: "fragments/" + f, text: fs.readFileSync(path.join(frag, f), "utf8") }))];
}

const stable = v => JSON.stringify(v, (k, x) => (x && typeof x === "object" && !Array.isArray(x))
  ? Object.fromEntries(Object.keys(x).sort().map(k2 => [k2, x[k2]])) : x);

/** Dateiübergreifende $ref ("fragments/x.yaml#/components/..", "../openapi.yaml#/..") auf das zusammengeführte Dokument umbiegen. */
function localizeRefs(node) {
  if (Array.isArray(node)) return node.map(localizeRefs);
  if (node && typeof node === "object") {
    const out = {};
    for (const [k, v] of Object.entries(node)) {
      out[k] = (k === "$ref" && typeof v === "string" && v.includes("#") && !v.startsWith("#")) ? "#" + v.split("#")[1] : localizeRefs(v);
    }
    return out;
  }
  return node;
}

/**
 * Zusammenführen. Ergebnis: { spec, errors: [..], origin: Map("METHOD path" -> datei), compOrigin: Map("schemas/X" -> datei) }.
 * Fehler: gleiche Operation in zwei Dateien, gleicher Komponentenname mit unterschiedlichem Inhalt, YAML-Fehler.
 */
function merge(files, { version = null } = {}) {
  const errors = [], origin = new Map(), compOrigin = new Map();
  let spec = null;
  for (const f of files) {
    let doc;
    try { doc = yaml.load(f.text, { filename: f.name }); } catch (e) { errors.push(`${f.name}: YAML-Fehler: ${e.message.split("\n")[0]}`); continue; }
    doc = localizeRefs(doc || {});
    if (!spec) {
      spec = { ...doc, paths: {}, components: {}, tags: [] };
    }
    for (const t of doc.tags || []) if (!spec.tags.some(x => x.name === t.name)) spec.tags.push(t);
    // Globale security eines Fragments gilt nur für dessen Operationen, und nur wenn das Fragment sie ausdrücklich setzt.
    // Ohne eigene Angabe gilt die Sitzungspflicht des Kerns; ohne Anmeldung ist nur, was x-permission: public trägt.
    const fragSec = "security" in doc ? doc.security : null;
    const secDiffers = fragSec !== null && stable(fragSec) !== stable(spec.security || []);
    for (const [p, item] of Object.entries(doc.paths || {})) {
      const tgt = spec.paths[p] || (spec.paths[p] = {});
      for (const [k, v] of Object.entries(item || {})) {
        if (METHODS.includes(k)) {
          const key = `${k.toUpperCase()} ${p}`;
          if (tgt[k]) { errors.push(`Operation doppelt: ${key} in ${origin.get(key)} und ${f.name}`); continue; }
          tgt[k] = (v && !("security" in v) && v["x-permission"] === "public") ? { ...v, security: [] }
            : (secDiffers && v && !("security" in v)) ? { ...v, security: fragSec } : v;
          origin.set(key, f.name);
        } else if (k === "parameters") {
          if (tgt.parameters && stable(tgt.parameters) !== stable(v)) errors.push(`Pfad-Parameter von ${p} unterschiedlich in ${f.name}`);
          tgt.parameters = v;
        } else if (!(k in tgt)) tgt[k] = v;
      }
    }
    for (const kind of COMPONENT_KINDS) {
      for (const [name, v] of Object.entries((doc.components || {})[kind] || {})) {
        const ck = `${kind}/${name}`;
        const dst = spec.components[kind] || (spec.components[kind] = {});
        if (name in dst) {
          if (stable(dst[name]) !== stable(v)) errors.push(`Namenskollision components.${kind}.${name}: ${compOrigin.get(ck)} ≠ ${f.name}`);
          continue;
        }
        dst[name] = v; compOrigin.set(ck, f.name);
      }
    }
  }
  if (!spec) spec = { openapi: "3.1.0", info: {}, paths: {}, components: {} };
  if (version) spec.info = { ...spec.info, version };
  // Alle $ref müssen im zusammengeführten Dokument auflösbar sein
  for (const r of collectRefs(spec)) if (resolvePointer(spec, r) === undefined) errors.push(`$ref nicht auflösbar: ${r}`);
  return { spec, errors, origin, compOrigin };
}

function collectRefs(node, out = new Set()) {
  if (Array.isArray(node)) node.forEach(n => collectRefs(n, out));
  else if (node && typeof node === "object") for (const [k, v] of Object.entries(node)) {
    if (k === "$ref" && typeof v === "string") out.add(v); else collectRefs(v, out);
  }
  return out;
}

function resolvePointer(doc, ref) {
  if (!ref.startsWith("#")) return undefined;
  let cur = doc;
  for (const raw of ref.slice(1).split("/").filter(Boolean)) {
    const k = raw.replace(/~1/g, "/").replace(/~0/g, "~");
    if (cur == null || typeof cur !== "object" || !(k in cur)) return undefined;
    cur = cur[k];
  }
  return cur;
}

/** $ref eines Objekts (rekursiv, nur Kopf) auflösen. */
function deref(doc, node, seen = new Set()) {
  while (node && typeof node === "object" && typeof node.$ref === "string") {
    if (seen.has(node.$ref)) return {};
    seen.add(node.$ref);
    node = resolvePointer(doc, node.$ref);
  }
  return node;
}

/** Alle Operationen: [{method, path, op, params}] (Pfad-Parameter eingerechnet). */
function operations(spec) {
  const out = [];
  for (const [p, item] of Object.entries(spec.paths || {})) {
    for (const m of METHODS) {
      if (!item[m]) continue;
      const params = new Map();
      for (const prm of [...(item.parameters || []), ...(item[m].parameters || [])]) {
        const d = deref(spec, prm);
        if (d && d.name) params.set(`${d.in}:${d.name}`, d);
      }
      out.push({ method: m.toUpperCase(), path: p, op: item[m], params: [...params.values()] });
    }
  }
  return out;
}

function readVersion(apiDir = path.join(ROOT, "api")) {
  try { return fs.readFileSync(path.join(apiDir, "VERSION"), "utf8").trim(); } catch { return null; }
}

function gitCommit() {
  try {
    const rev = cp.execFileSync("git", ["rev-parse", "HEAD"], { cwd: ROOT, encoding: "utf8" }).trim();
    const dirty = cp.execFileSync("git", ["status", "--porcelain", "--", "api"], { cwd: ROOT, encoding: "utf8" }).trim() ? "+dirty" : "";
    return rev + dirty;
  } catch { return "unknown"; }
}

/** Vertrag laden: aus Arbeitsbaum, git-Ref ("git:<ref>") oder fertiger Bündeldatei (.yaml/.json). */
function loadSpec(source = null) {
  if (source && source.startsWith("git:")) {
    const ref = source.slice(4);
    return merge(sourceFiles(null, ref));
  }
  if (source && fs.existsSync(source) && fs.statSync(source).isFile()) {
    const doc = yaml.load(fs.readFileSync(source, "utf8"));
    return { spec: doc, errors: [], origin: new Map(), compOrigin: new Map() };
  }
  const apiDir = source || path.join(ROOT, "api");
  return merge(sourceFiles(apiDir), { version: readVersion(apiDir) });
}

// Gemeinsame Normalisierung beider Bündler (Regeln: tools/bundle-rules.json; Python-Gegenstück: tools/apibundle.py normalize)
function normalize(spec) {
  const R = JSON.parse(fs.readFileSync(path.join(__dirname, "bundle-rules.json"), "utf8"));
  for (const [p, item] of Object.entries(spec.paths || {})) {
    const names = [...p.matchAll(/\{([^}]+)\}/g)].map(m => m[1]);
    const declared = new Set((item.parameters || []).filter(x => x && x.in === "path").map(x => x.name));
    const itemRef = (item.parameters || []).some(x => x && x.$ref);
    for (const m of METHODS) {
      const op = item[m];
      if (!op || typeof op !== "object") continue;
      if (op["x-permission"] === "public" && !("security" in op)) op.security = [];
      const params = op.parameters || [];
      const have = new Set([...declared, ...params.filter(x => x && x.in === "path").map(x => x.name)]);
      const missing = names.filter(n => !have.has(n));
      if (missing.length && !itemRef && !params.some(x => x && x.$ref))
        op.parameters = [...params, ...missing.map(n => ({ name: n, in: "path", required: true, schema: { type: "string" } }))];
      for (const [code, r] of Object.entries(op.responses || {}))
        if (r && typeof r === "object" && !("$ref" in r) && !("description" in r)) r.description = R.status_text[String(code)] || R.status_text_default;
    }
  }
  return R;
}

module.exports = { normalize, ROOT, METHODS, yaml, sourceFiles, merge, loadSpec, operations, deref, resolvePointer, collectRefs, readVersion, gitCommit, stable };
