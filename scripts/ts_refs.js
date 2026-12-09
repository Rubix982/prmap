// Find references with the TypeScript compiler, over every .ts/.tsx/.js file under a folder.
// usage: node ts_refs.js <typescript module dir> <root> <file> <line, 0-based> <column, 0-based>
const path = require("path"), fs = require("fs");
const [tsDir, root, file, line, col] = process.argv.slice(2);
const ts = require(tsDir);
const files = [];
(function walk(d) {
  for (const e of fs.readdirSync(d, { withFileTypes: true })) {
    if (e.name === "node_modules" || e.name === "dist" || e.name.startsWith(".")) continue;
    const p = path.join(d, e.name);
    if (e.isDirectory()) walk(p);
    else if (/\.(ts|tsx|js|jsx|mts|cts)$/.test(e.name) && !e.name.endsWith(".d.ts")) files.push(p);
  }
})(root);
const cfgPath = ts.findConfigFile(path.dirname(file), ts.sys.fileExists, "tsconfig.json");
let options = { allowJs: true, jsx: ts.JsxEmit.Preserve, target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext,
                moduleResolution: ts.ModuleResolutionKind.Bundler, skipLibCheck: true, noEmit: true };
if (cfgPath) {
  const parsed = ts.parseJsonConfigFileContent(ts.readConfigFile(cfgPath, ts.sys.readFile).config, ts.sys, path.dirname(cfgPath));
  options = { ...parsed.options, allowJs: true, noEmit: true, skipLibCheck: true };
}
const host = {
  getScriptFileNames: () => files, getScriptVersion: () => "1",
  getScriptSnapshot: f => fs.existsSync(f) ? ts.ScriptSnapshot.fromString(fs.readFileSync(f, "utf8")) : undefined,
  getCurrentDirectory: () => root, getCompilationSettings: () => options,
  getDefaultLibFileName: o => ts.getDefaultLibFilePath(o),
  fileExists: ts.sys.fileExists, readFile: ts.sys.readFile, readDirectory: ts.sys.readDirectory,
  directoryExists: ts.sys.directoryExists, getDirectories: ts.sys.getDirectories,
};
const ls = ts.createLanguageService(host, ts.createDocumentRegistry());
const sf = ls.getProgram().getSourceFile(file);
const pos = ts.getPositionOfLineAndCharacter(sf, Number(line), Number(col));
// Is the reference part of an import or export statement (not a use)?
function inImportExport(s, at) {
  let found = false;
  (function visit(n, inside) {
    if (found || at < n.getFullStart() || at >= n.getEnd()) return;
    const here = inside || ts.isImportDeclaration(n) || ts.isExportDeclaration(n) || ts.isImportEqualsDeclaration(n)
      || ts.isExportAssignment(n) || ts.isImportSpecifier(n) || ts.isExportSpecifier(n);
    if (n.getStart(s) <= at && at < n.getEnd() && here && n.getChildCount(s) === 0) found = true;
    ts.forEachChild(n, c => visit(c, here));
    if (!found && here && n.getStart(s) <= at && at < n.getEnd() && !n.getChildCount(s)) found = true;
  })(s, false);
  if (!found) {
    // A leaf node search can miss identifiers with no children; fall back to the statement's text.
    const line = s.text.slice(s.text.lastIndexOf("\n", at) + 1, s.text.indexOf("\n", at) === -1 ? undefined : s.text.indexOf("\n", at));
    found = /^\s*(import|export)\b[^=(]*\bfrom\b/.test(line) || /^\s*export\s*\{/.test(line) || /^\s*import\s*\{/.test(line);
  }
  return found;
}
const out = [];
for (const group of ls.findReferences(file, pos) || [])
  for (const r of group.references) {
    if (r.isDefinition) continue;
    const s = ls.getProgram().getSourceFile(r.fileName);
    if (inImportExport(s, r.textSpan.start)) continue;
    const lc = ts.getLineAndCharacterOfPosition(s, r.textSpan.start);
    out.push({ file: r.fileName, line: lc.line + 1 });
  }
console.log(JSON.stringify(out));
