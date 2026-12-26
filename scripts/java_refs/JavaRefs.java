// Prints every use of a method or constructor declared under a folder, as javac resolves it: one JSON object per
// line, like scripts/go_refs. All files are read together against the JDK and the jars listed in a file; a call
// javac still cannot resolve is printed with kind "unknown". Used by scripts/measure_refs.py.
// usage: java --add-exports jdk.compiler/com.sun.tools.javac.tree=ALL-UNNAMED JavaRefs.java <folder> <file listing jars>
import com.sun.source.tree.*;
import com.sun.source.util.*;
import com.sun.tools.javac.tree.JCTree;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.stream.*;
import javax.lang.model.element.*;
import javax.lang.model.util.Elements;
import javax.tools.*;

public class JavaRefs {
    static CharSequence read(CompilationUnitTree unit) {
        try { return unit.getSourceFile().getCharContent(true); } catch (IOException e) { throw new UncheckedIOException(e); }
    }

    public static void main(String[] args) throws Exception {
        Path root = Path.of(args[0]).toAbsolutePath().normalize();
        List<Path> files;
        try (var walk = Files.walk(root)) {
            files = walk.filter(p -> p.toString().endsWith(".java") && !p.endsWith("module-info.java") && !p.endsWith("package-info.java")
                    && !root.relativize(p).toString().matches("(.*/)?(target|build|\\.git)/.*")).sorted().toList();
        }
        var javac = ToolProvider.getSystemJavaCompiler();
        var errors = new int[1];
        DiagnosticListener<JavaFileObject> count = d -> { if (d.getKind() == Diagnostic.Kind.ERROR) errors[0]++; };
        var fm = javac.getStandardFileManager(count, null, StandardCharsets.UTF_8);
        // keep going after errors, so that one missing library does not leave every call unresolved
        var options = List.of("-proc:none", "-nowarn", "--should-stop=ifError=FLOW", "-Xmaxerrs", "100000", "-cp",
                String.join(":", Files.readAllLines(Path.of(args[1]))));
        var task = (JavacTask) javac.getTask(new PrintWriter(Writer.nullWriter()), fm, count, options, null, fm.getJavaFileObjectsFromPaths(files));
        List<CompilationUnitTree> units = StreamSupport.stream(task.parse().spliterator(), false).collect(Collectors.toList());
        task.analyze();
        var trees = Trees.instance(task);
        Elements elements = task.getElements();
        var out = new PrintStream(new FileOutputStream(FileDescriptor.out), false, "UTF-8");
        for (var unit : units) {
            String file = root.relativize(Path.of(unit.getSourceFile().toUri())).toString();
            out.println("{\"file\": \"" + file + "\", \"kind\": \"file\"}");
            new TreePathScanner<Void, Void>() {
                // f(x) with x of a class javac cannot see (generated, never built): which overload it names means nothing
                boolean unclear(Element e, List<? extends ExpressionTree> args) {
                    return e != null && e.getEnclosingElement() != null
                            && e.getEnclosingElement().getEnclosedElements().stream().filter(o -> o.getKind() == e.getKind() && o.getSimpleName().equals(e.getSimpleName())).count() > 1
                            && args.stream().anyMatch(a -> trees.getTypeMirror(new TreePath(getCurrentPath(), a)) instanceof javax.lang.model.type.TypeMirror m
                                && (m.getKind() == javax.lang.model.type.TypeKind.ERROR || m.toString().contains("<any>")
                                    || m instanceof javax.lang.model.type.DeclaredType d && d.getTypeArguments().stream().anyMatch(x -> x.getKind() == javax.lang.model.type.TypeKind.ERROR)));
                }
                void emit(Tree at, Element e, String name, String kind) {
                    int pos = ((JCTree) at).pos;
                    if (pos < 0) return;
                    long line = unit.getLineMap().getLineNumber(pos);
                    if (e == null || e.asType().getKind() == javax.lang.model.type.TypeKind.ERROR || !(e instanceof ExecutableElement)) {
                        if (name != null) out.println("{\"file\": \"" + file + "\", \"line\": " + line + ", \"name\": \"" + name + "\", \"kind\": \"unknown\"}");
                        return;
                    }
                    TreePath to = trees.getPath(e);
                    if (to == null || elements.getOrigin(e) != Elements.Origin.EXPLICIT) return;
                    var where = to.getCompilationUnit();
                    String called = e.getKind() == ElementKind.CONSTRUCTOR ? e.getEnclosingElement().getSimpleName().toString() : e.getSimpleName().toString();
                    out.println("{\"file\": \"" + file + "\", \"line\": " + line + ", \"target\": \"" + root.relativize(Path.of(where.getSourceFile().toUri()))
                            + "\", \"tline\": " + where.getLineMap().getLineNumber(((JCTree) to.getLeaf()).pos) + ", \"name\": \"" + called + "\", \"kind\": \"" + kind + "\"}");
                }
                boolean inAnonymous;
                final CharSequence text = read(unit);
                // javac adds super() to a constructor that does not start with it; nobody wrote that
                boolean at(JCTree t, String name) { return t.pos >= 0 && text.subSequence(t.pos, Math.min(text.length(), t.pos + name.length())).toString().equals(name); }
                Element of(Tree t) { return trees.getElement(new TreePath(getCurrentPath(), t)); }
                @Override public Void visitMethod(MethodTree m, Void v) {
                    Element e = trees.getElement(getCurrentPath());
                    boolean anonymous = e != null && e.getEnclosingElement().getSimpleName().isEmpty();
                    // the constructor javac adds calls super(): nobody wrote that, except for `new Base(1) { … }`
                    if (e != null && !anonymous && elements.getOrigin(e) != Elements.Origin.EXPLICIT) return null;
                    boolean before = inAnonymous;
                    inAnonymous = anonymous && elements.getOrigin(e) != Elements.Origin.EXPLICIT;
                    super.visitMethod(m, v);
                    inAnonymous = before;
                    return null;
                }
                @Override public Void visitMethodInvocation(MethodInvocationTree t, Void v) {
                    var f = t.getMethodSelect();
                    String name = f instanceof IdentifierTree i ? i.getName().toString() : f instanceof MemberSelectTree s ? s.getIdentifier().toString() : null;
                    boolean written = !(f instanceof IdentifierTree) || at((JCTree) f, name);
                    if (written || inAnonymous) emit(f, unclear(of(f), t.getArguments()) ? null : of(f), name, "call");
                    return super.visitMethodInvocation(t, v);
                }
                @Override public Void visitNewClass(NewClassTree t, Void v) {
                    String name = t.getIdentifier().toString().replaceAll("<.*", "").replaceAll(".*[. ]", "");
                    Element made = trees.getElement(getCurrentPath());
                    if (t.getClassBody() == null) emit(t, unclear(made, t.getArguments()) ? null : made, name, "call");
                    return super.visitNewClass(t, v);
                }
                @Override public Void visitMemberReference(MemberReferenceTree t, Void v) {
                    emit(t, trees.getElement(getCurrentPath()), t.getName().toString(), "value");
                    return super.visitMemberReference(t, v);
                }
            }.scan(unit, null);
        }
        out.flush();
        System.err.println(files.size() + " files, " + errors[0] + " errors");
    }
}
