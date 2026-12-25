// Prints every use of a function, method, accessor or constructor declared under <root>, as the TypeScript
// compiler resolves it: one JSON object per line, like scripts/go_refs. Used by scripts/measure_refs.py.
// usage: node ts_uses.js <typescript module dir> <root>
const path = require("path"), fs = require("fs");
const [tsDir, root] = process.argv.slice(2);
const ts = require(tsDir);
const files = [], packages = {};
(function walk(d) {
  for (const e of fs.readdirSync(d, { withFileTypes: true })) {
    if (["node_modules", "dist", "build"].includes(e.name) || e.name.startsWith(".")) continue;
    const p = path.join(d, e.name);
    if (e.isDirectory()) walk(p);
    else if (/\.(ts|tsx|js|jsx|mts|cts|mjs)$/.test(e.name) && !e.name.endsWith(".d.ts")) files.push(p);
    else if (e.name === "package.json") {
      try { const n = JSON.parse(fs.readFileSync(p, "utf8")).name; if (n) packages[n] = d; } catch {}
    }
  }
})(root);
// Packages of the repo import each other by name; there is no node_modules here to follow that.
const paths = {};
for (const [n, d] of Object.entries(packages)) {
  paths[n] = ["src/index", "index", "src/main", "src/mod"].map(x => path.join(d, x));
  paths[n + "/*"] = ["src/*", "*", "src/*/index", "*/index"].map(x => path.join(d, x));
}
// A folder's own tsconfig.json may name more paths ("~/*"): the nearest one that does counts for its files.
const nearest = {};
function pathsFor(dir) {
  if (dir in nearest) return nearest[dir];
  const cfg = path.join(dir, "tsconfig.json");
  let own = null;
  if (fs.existsSync(cfg)) {
    const o = ts.parseJsonConfigFileContent(ts.readConfigFile(cfg, ts.sys.readFile).config || {}, ts.sys, dir).options;
    if (o.paths) {
      own = {};
      for (const [k, v] of Object.entries(o.paths)) own[k] = v.map(x => path.resolve(o.pathsBasePath || o.baseUrl || dir, x));
    }
  }
  return nearest[dir] = own || (dir === root || path.dirname(dir) === dir ? {} : pathsFor(path.dirname(dir)));
}
const options = { allowJs: true, jsx: ts.JsxEmit.Preserve, target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler, skipLibCheck: true, noEmit: true,
  strict: true, experimentalDecorators: true, allowImportingTsExtensions: true, types: [], paths };
const host = ts.createCompilerHost(options);
host.resolveModuleNameLiterals = (names, from, _redirect, opts) => names.map(n => {
  const own = pathsFor(path.dirname(from));
  return ts.resolveModuleName(n.text, from, { ...opts, paths: { ...paths, ...own } }, ts.sys);
});
const program = ts.createProgram(files, options, host);
const checker = program.getTypeChecker(), rel = f => path.relative(root, f).split(path.sep).join("/");
const mine = new Set(files.map(f => path.resolve(f)));
const lineOf = (s, n) => ts.getLineAndCharacterOfPosition(s, n.getStart(s)).line + 1;
const out = [];
function outer(n) {  // f! and (f) and f as T stand for f
  while (n.parent && (ts.isParenthesizedExpression(n.parent) || ts.isNonNullExpression(n.parent)
    || ts.isAsExpression(n.parent)) && n.parent.expression === n) n = n.parent;
  return n;
}
for (const s of program.getSourceFiles()) {
  if (!mine.has(path.resolve(s.fileName))) continue;
  const file = rel(s.fileName);
  out.push({ file, kind: "file" });
  (function visit(n) {
    if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n) || ts.isExportAssignment(n) && ts.isIdentifier(n.expression)
      || ts.isTypeNode(n) && !ts.isExpressionWithTypeArguments(n)) return;
    if (ts.isIdentifier(n) || ts.isPrivateIdentifier(n)) use(n);
    ts.forEachChild(n, visit);
  })(s);
  function use(n) {
    const p = n.parent;
    let sym = ts.isShorthandPropertyAssignment(p) ? checker.getShorthandAssignmentValueSymbol(p) : checker.getSymbolAtLocation(n);
    if (sym && sym.flags & ts.SymbolFlags.Alias) sym = checker.getAliasedSymbol(sym);
    if (!sym || checker.isUnknownSymbol(sym)) {  // its module or its receiver's type is not here to be read
      out.push({ file, line: lineOf(s, n), name: n.text, kind: "unknown" });
      return;
    }
    const decls = (sym.declarations || []).filter(d => mine.has(path.resolve(d.getSourceFile().fileName)));
    if (!decls.length || decls.some(d => d.name === n)) return;
    const whole = outer(ts.isPropertyAccessExpression(p) && p.name === n ? p : n), up = whole.parent;
    const called = (ts.isCallExpression(up) || ts.isNewExpression(up)) && up.expression === whole
      || ts.isTaggedTemplateExpression(up) && up.tag === whole || ts.isDecorator(up)
      || (ts.isJsxOpeningElement(up) || ts.isJsxSelfClosingElement(up)) && up.tagName === whole;
    if (ts.isJsxClosingElement(up)) return;
    const store = ts.isBinaryExpression(up) && up.left === whole && up.operatorToken.kind === ts.SyntaxKind.EqualsToken;
    let d = decls.find(x => x.body) || decls[0], kind = called ? "call" : "value";
    let name = d.name && ts.isIdentifier(d.name) ? d.name.text : n.text;  // not what an import renamed it to
    if (decls.some(x => ts.isGetAccessor(x) || ts.isSetAccessor(x))) {
      d = decls.find(x => store ? ts.isSetAccessor(x) : ts.isGetAccessor(x)); kind = "property";
    } else if (ts.isClassDeclaration(d) || ts.isClassExpression(d)) {
      const c = d.members.find(m => ts.isConstructorDeclaration(m) && m.body);
      if (!c) return;
      if (!called) kind = "class";
      d = c; name = "constructor";
    } else if (store) return;
    if (!d) return;
    const ds = d.getSourceFile(), at = d.name && name !== "constructor" ? d.name : d;
    out.push({ file, line: lineOf(s, n), target: rel(ds.fileName), tline: lineOf(ds, at), name, kind });
  }
}
fs.writeSync(1, "");
for (let i = 0; i < out.length; i += 500) fs.writeSync(1, out.slice(i, i + 500).map(o => JSON.stringify(o)).join("\n") + "\n");
