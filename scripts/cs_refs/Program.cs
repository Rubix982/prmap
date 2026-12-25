// Prints every use of a method, constructor or property declared under a folder, as Roslyn resolves it: one JSON
// object per line, like scripts/go_refs. All files are compiled together against .NET and the libraries listed in
// a file; a call Roslyn still cannot resolve is printed with kind "unknown". Used by scripts/measure_refs.py.
// usage: cs_refs <folder> <file listing library paths> [extra "global using" names...]
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;

var root = Path.GetFullPath(args[0]);
var symbols = new List<string> { "NET", "NETCOREAPP", "TRACE", "DEBUG" };
foreach (var p in Directory.EnumerateFiles(root, "*.*", SearchOption.AllDirectories).Where(f => f.EndsWith(".csproj") || f.EndsWith(".props") || f.EndsWith(".targets")))
    foreach (Match m in Regex.Matches(File.ReadAllText(p), "<DefineConstants[^>]*>([^<]*)<"))
        symbols.AddRange(m.Groups[1].Value.Split(';', ',').Select(s => s.Trim()).Where(s => Regex.IsMatch(s, @"^\w+$") && !s.StartsWith("NETSTANDARD") && !s.StartsWith("NETFRAMEWORK")));
for (var v = 5; v <= 11; v++) { symbols.Add($"NET{v}_0_OR_GREATER"); }
var options = new CSharpParseOptions(LanguageVersion.Preview, DocumentationMode.None, preprocessorSymbols: symbols);
var trees = Directory.EnumerateFiles(root, "*.cs", SearchOption.AllDirectories)
    .Where(f => !Path.GetRelativePath(root, f).Split('/').Any(p => p is "obj" or "bin" or ".git"))
    .Select(f => CSharpSyntaxTree.ParseText(File.ReadAllText(f), options, f)).ToList();
var usings = "System System.Collections.Generic System.IO System.Linq System.Net.Http System.Threading System.Threading.Tasks";
trees.Add(CSharpSyntaxTree.ParseText(string.Concat(usings.Split(' ').Concat(args.Skip(2)).Select(u => $"global using {u};")), options, ""));
var references = ((string)AppContext.GetData("TRUSTED_PLATFORM_ASSEMBLIES")!).Split(':')
    .Where(p => Path.GetFileName(p).StartsWith("System") || Path.GetFileName(p) is "mscorlib.dll" or "netstandard.dll" or "Microsoft.CSharp.dll")
    .Concat(args.Length > 1 ? File.ReadAllLines(args[1]) : [])
    .Select(p => MetadataReference.CreateFromFile(p));
var compilation = CSharpCompilation.Create("all", trees, references,
    new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary, allowUnsafe: true, metadataImportOptions: MetadataImportOptions.All));
var lines = new System.Collections.Concurrent.ConcurrentBag<string>();
string Rel(string f) => Path.GetRelativePath(root, f).Replace('\\', '/');
int Line(Location l) => l.GetLineSpan().StartLinePosition.Line + 1;

Parallel.ForEach(trees.Where(t => t.FilePath != ""), new ParallelOptions { MaxDegreeOfParallelism = 4 }, tree =>
{
    var model = compilation.GetSemanticModel(tree);
    var file = Rel(tree.FilePath);
    lines.Add(JsonSerializer.Serialize(new { file, kind = "file" }));
    void Emit(SyntaxNode at, ISymbol symbol, string kind)
    {
        if (symbol is IMethodSymbol { ReducedFrom: { } full }) symbol = full;
        symbol = symbol?.OriginalDefinition;
        if (symbol is IMethodSymbol { PartialImplementationPart: { } part }) symbol = part;
        var where = symbol?.Locations.FirstOrDefault(l => l.IsInSource);
        if (where == null || symbol.IsImplicitlyDeclared) return;
        var name = symbol is IMethodSymbol { MethodKind: MethodKind.Constructor } ? symbol.ContainingType.Name : symbol.Name;
        lines.Add(JsonSerializer.Serialize(new { file, line = Line(at.GetLocation()), target = Rel(where.SourceTree!.FilePath), tline = Line(where), name, kind }));
    }
    foreach (var off in tree.GetRoot().DescendantTrivia().Where(t => t.IsKind(SyntaxKind.DisabledTextTrivia)))
    {
        var first = Line(off.GetLocation());  // code for another framework: nothing was resolved in it
        foreach (Match m in Regex.Matches(off.ToString(), @"\b[A-Za-z_]\w*"))
            lines.Add(JsonSerializer.Serialize(new { file, line = first + off.ToString().AsSpan(0, m.Index).Count('\n'), name = m.Value, kind = "unknown" }));
    }
    foreach (var node in tree.GetRoot().DescendantNodes())
    {
        if (node is BaseObjectCreationExpressionSyntax or ConstructorInitializerSyntax)
        {
            var made = model.GetSymbolInfo(node);
            var ctor = made.Symbol ?? (made.CandidateSymbols.Length == 1 ? made.CandidateSymbols[0] : null);
            Emit(node, ctor!, "call");
            if (ctor == null && node is ObjectCreationExpressionSyntax { Type: var type })
                lines.Add(JsonSerializer.Serialize(new { file, line = Line(node.GetLocation()), kind = "unknown",
                    name = type.DescendantNodesAndSelf().OfType<SimpleNameSyntax>().First().Identifier.Text }));
            continue;
        }
        if (node is not SimpleNameSyntax name || node.Ancestors().Any(a => a is AttributeSyntax or UsingDirectiveSyntax)) continue;
        var info = model.GetSymbolInfo(name);
        var symbol = info.Symbol ?? (info.CandidateSymbols.Length == 1 ? info.CandidateSymbols[0] : null);
        if (symbol == null && info.CandidateSymbols.Length + (model.GetTypeInfo(name).Type is null or IErrorTypeSymbol ? 1 : 0) > 0)
            lines.Add(JsonSerializer.Serialize(new { file, line = Line(name.GetLocation()), name = name.Identifier.Text, kind = "unknown" }));
        SyntaxNode whole = name;
        while (whole.Parent is MemberAccessExpressionSyntax m && m.Name == whole || whole.Parent is MemberBindingExpressionSyntax) whole = whole.Parent;
        if (symbol is IMethodSymbol { MethodKind: MethodKind.Ordinary or MethodKind.ReducedExtension })
        {
            if (whole.Parent is ArgumentSyntax { Parent.Parent: InvocationExpressionSyntax { Expression: IdentifierNameSyntax { Identifier.Text: "nameof" } } }) continue;
            Emit(name, symbol, whole.Parent is InvocationExpressionSyntax i && i.Expression == whole ? "call" : "value");
        }
        else if (symbol is IPropertySymbol { IsIndexer: false }) Emit(name, symbol, "property");
    }
});
foreach (var l in lines) Console.WriteLine(l);
Console.Error.WriteLine($"{trees.Count} files, {compilation.GetDiagnostics().Count(d => d.Severity == DiagnosticSeverity.Error)} errors");
