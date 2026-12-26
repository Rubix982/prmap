// Writes prmap/jdk.json.gz: the public types of the JDK's everyday packages, with what they extend and what their
// methods take and give back. prmap reads it to type `path.toString()` or `list.stream().map(x -> …)`.
// usage: java scripts/java_refs/Jdk.java prmap/jdk.json.gz
import java.io.*;
import java.lang.reflect.*;
import java.net.URI;
import java.nio.file.*;
import java.util.*;
import java.util.stream.*;
import java.util.zip.GZIPOutputStream;

public class Jdk {
    static final Set<String> PACKAGES = Set.of("java.lang", "java.lang.reflect", "java.util", "java.util.function", "java.util.stream",
            "java.util.concurrent", "java.util.concurrent.atomic", "java.util.concurrent.locks", "java.util.regex", "java.io", "java.nio",
            "java.nio.file", "java.nio.file.attribute", "java.nio.channels", "java.nio.charset", "java.net", "java.math", "java.text", "java.time", "java.time.format",
            "java.time.temporal", "java.security");

    static String name(Type t) {
        if (t instanceof Class<?> c) return c.isArray() ? name(c.getComponentType()) + "[]" : c.getSimpleName();
        if (t instanceof GenericArrayType a) return name(a.getGenericComponentType()) + "[]";
        if (t instanceof ParameterizedType p)
            return name(p.getRawType()) + "<" + Arrays.stream(p.getActualTypeArguments()).map(Jdk::name).collect(Collectors.joining(", ")) + ">";
        if (t instanceof WildcardType w)
            return w.getLowerBounds().length > 0 ? "? super " + name(w.getLowerBounds()[0])
                    : w.getUpperBounds()[0] == Object.class ? "?" : "? extends " + name(w.getUpperBounds()[0]);
        return t.getTypeName();
    }
    static String quoted(Collection<String> xs) { return "[" + xs.stream().map(x -> "\"" + x + "\"").collect(Collectors.joining(",")) + "]"; }

    static String params(TypeVariable<?>[] vs) {
        return quoted(Arrays.stream(vs).map(v -> v.getBounds()[0] == Object.class ? v.getName() : v.getName() + " " + name(v.getBounds()[0])).toList());
    }

    public static void main(String[] args) throws Exception {
        var out = new TreeMap<String, String>();
        List<Path> all;
        try (var walk = Files.walk(FileSystems.getFileSystem(URI.create("jrt:/")).getPath("/modules/java.base/java"))) { all = walk.sorted().toList(); }
        for (Path p : all) {
            String full = p.toString().replaceFirst("^/modules/java.base/", "").replace('/', '.');
            if (!full.endsWith(".class") || full.endsWith("-info.class")) continue;
            Class<?> c;
            try { c = Class.forName(full.substring(0, full.length() - 6), false, null); } catch (Throwable t) { continue; }
            int m = c.getModifiers();
            if (!(Modifier.isPublic(m) || Modifier.isProtected(m)) || c.isAnonymousClass() || !PACKAGES.contains(c.getPackageName())) continue;
            var up = new ArrayList<String>();
            if (c.getGenericSuperclass() != null && c.getSuperclass() != Object.class) up.add(name(c.getGenericSuperclass()));
            for (Type i : c.getGenericInterfaces()) up.add(name(i));
            var methods = new ArrayList<String>();
            var seen = new HashSet<String>();
            for (Method f : c.getDeclaredMethods()) {
                if (f.isBridge() || f.isSynthetic() || !(Modifier.isPublic(f.getModifiers()) || Modifier.isProtected(f.getModifiers()))) continue;
                String one = "[\"" + f.getName() + "\"," + params(f.getTypeParameters()) + ","
                        + quoted(Arrays.stream(f.getGenericParameterTypes()).map(Jdk::name).toList()) + ",\"" + name(f.getGenericReturnType()) + "\","
                        + ((f.isVarArgs() ? 1 : 0) + (Modifier.isStatic(f.getModifiers()) ? 2 : 0) + (Modifier.isAbstract(f.getModifiers()) ? 4 : 0)) + "]";
                if (seen.add(one)) methods.add(one);
            }
            Collections.sort(methods);
            var fields = new ArrayList<String>();
            for (Field f : c.getDeclaredFields())
                if (Modifier.isPublic(f.getModifiers())) fields.add("\"" + f.getName() + "\":\"" + name(f.getGenericType()) + "\"");
            Collections.sort(fields);
            String row = "{\"pkg\":\"" + c.getPackageName() + "\",\"iface\":" + c.isInterface() + ",\"tparams\":" + params(c.getTypeParameters())
                    + ",\"bases\":" + quoted(up) + ",\"fields\":{" + String.join(",", fields) + "},\"methods\":[" + String.join(",", methods) + "]}";
            // two types of one name, such as java.lang.Record's and java.text's: the first package wins
            out.merge(c.getSimpleName(), row, (a, b) -> rank(a) <= rank(b) ? a : b);
        }
        String json = "{" + out.entrySet().stream().map(e -> "\"" + e.getKey() + "\":" + e.getValue()).collect(Collectors.joining(",\n")) + "}";
        try (var gz = new GZIPOutputStream(new FileOutputStream(args[0])) {{ def.setLevel(9); }}) { gz.write(json.getBytes("UTF-8")); }
        System.err.println(out.size() + " types");
    }
    static int rank(String row) {
        return row.contains("\"pkg\":\"java.lang\"") ? 0 : row.contains("\"pkg\":\"java.util\"") ? 1 : row.contains("\"pkg\":\"java.io\"") ? 2 : 3;
    }
}
