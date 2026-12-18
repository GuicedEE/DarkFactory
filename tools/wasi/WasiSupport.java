import com.google.inject.*;
import com.jwebmp.core.base.angular.client.services.AnnotationHelper;
import com.jwebmp.core.base.angular.modules.services.base.EnvironmentModule;
import com.jwebmp.core.services.IPageConfigurator;

import tools.jackson.databind.json.JsonMapper;

import java.io.*;
import java.lang.annotation.*;
import java.nio.charset.Charset;
import java.util.*;

@Retention(RetentionPolicy.RUNTIME)
@interface Bridge {
    String value();
}

/** Stream I/O and standalone component factories for the closed-world probe. */
public final class WasiSupport {
    private static final String BASE = "com.jwebmp.core.base.angular.client.services.interfaces.";

    @Bridge(BASE + "IComponent")
    public static String getClassDirectory(Class<?> type) {
        return com.guicedee.wasi.render.angular.AngularRuntime.classDirectory(type);
    }

    @Bridge(BASE + "ImportsStatementsComponent")
    public static String getRelativePath(File from, File to, String extension) {
        return com.guicedee.wasi.render.angular.AngularRuntime.relativePath(from, to, extension);
    }

    public static Class<?> arrayType(Class<?> component) {
        return java.lang.reflect.Array.newInstance(component, 0).getClass();
    }

    public static java.lang.reflect.RecordComponent[] records(Class<?> type) {
        throw new UnsupportedOperationException(
                "Record reflection is unavailable for " + type.getName());
    }

    private static final String GUICE = "com.guicedee.client.IGuiceContext";
    private static final String FILES = "org.apache.commons.io.FileUtils";
    private static final String IO = "org.apache.commons.io.IOUtils";
    private static EnvironmentModule env;

    public static java.nio.file.Path unsupportedPath(File file) {
        throw new UnsupportedOperationException("NIO " + file);
    }

    @Bridge(GUICE)
    public static Set<?> loaderToSet(ServiceLoader<?> loader) {
        var set = new LinkedHashSet<Object>();
        loader.forEach(set::add);
        return set;
    }

    @Bridge(GUICE)
    public static Set<?> loaderToSetNoInjection(ServiceLoader<?> loader) {
        return loaderToSet(loader);
    }

    public static List<Class<?>> pageTypes() {
        List<Class<?>> result = new ArrayList<>();
        for (var provider : ServiceLoader.load(IPageConfigurator.class))
            result.add(provider.getClass());
        result.sort(Comparator.comparing(Class::getName));
        return result;
    }

    @Bridge(GUICE)
    public static Object get(Class<?> c) {
        if (c == probe.ProbeRoute.class) return new probe.ProbeRoute();
        if (c == AnnotationHelper.class) return AnnotationHelper.instance;
        if (c == EnvironmentModule.class)
            return env == null ? (env = new EnvironmentModule()) : env;
        if (c == com.guicedee.client.scopes.CallScoper.class)
            return new com.guicedee.client.scopes.CallScoper();
        if (c == za.co.gedmarc.web.MonitorBoot.class) return new za.co.gedmarc.web.MonitorBoot();
        if (c == za.co.gedmarc.web.MonitorApplication.class)
            return new za.co.gedmarc.web.MonitorApplication();
        if (c == com.jwebmp.core.base.angular.modules.services.angular.AngularRoutingModule.class)
            return new com.jwebmp.core.base.angular.modules.services.angular.AngularRoutingModule();
        if (c == com.jwebmp.core.base.angular.client.DynamicData.class)
            return new com.jwebmp.core.base.angular.client.DynamicData();
        if (c == com.jwebmp.core.base.angular.client.services.ContextIdService.class)
            return new com.jwebmp.core.base.angular.client.services.ContextIdService();
        if (c == com.jwebmp.core.base.angular.client.services.EventBusService.class)
            return new com.jwebmp.core.base.angular.client.services.EventBusService();
        if (c == com.jwebmp.core.base.angular.client.services.EventBusListenerDirective.class)
            return new com.jwebmp.core.base.angular.client.services.EventBusListenerDirective();
        if (c == com.jwebmp.core.base.angular.client.services.LocaleService.class)
            return new com.jwebmp.core.base.angular.client.services.LocaleService();
        if (c == com.jwebmp.core.base.angular.client.services.TranslationService.class)
            return new com.jwebmp.core.base.angular.client.services.TranslationService();
        if (c == com.jwebmp.core.base.angular.client.services.tstypes.bool.class)
            return new com.jwebmp.core.base.angular.client.services.tstypes.bool();
        try {
            return c.getDeclaredConstructor().newInstance();
        } catch (Exception e) {
            throw new IllegalStateException(c.getName(), e);
        }
    }

    @Bridge(GUICE)
    public static Object get(Key<?> key) {
        if (key
                == com.guicedee.modules.services.jsonrepresentation.ObjectBinderKeys
                        .DefaultObjectMapper) return JsonMapper.builder().build();
        throw new UnsupportedOperationException(key.toString());
    }

    @Bridge(FILES)
    public static void forceMkdirParent(File file) throws IOException {
        if (file.getParentFile() != null) forceMkdir(file.getParentFile());
    }

    @Bridge(FILES)
    public static void forceMkdir(File file) throws IOException {
        if (!file.isDirectory() && !file.mkdirs() && !file.isDirectory())
            throw new IOException(file.getPath());
    }

    @Bridge(FILES)
    public static void writeStringToFile(File f, String s, Charset cs) throws IOException {
        writeStringToFile(f, s, cs, false);
    }

    @Bridge(FILES)
    public static void writeStringToFile(File f, String s, Charset cs, boolean append)
            throws IOException {
        forceMkdirParent(f);
        try (var stream = new FileOutputStream(f, append)) {
            stream.write(s.getBytes(cs));
        }
    }

    @Bridge(FILES)
    public static String readFileToString(File f, Charset cs) throws IOException {
        try (var stream = new FileInputStream(f)) {
            return new String(stream.readAllBytes(), cs);
        }
    }

    @Bridge(IO)
    public static String toString(InputStream in, Charset cs) throws IOException {
        return new String(in.readAllBytes(), cs);
    }

    @Bridge(IO)
    public static byte[] toByteArray(InputStream in) throws IOException {
        return in.readAllBytes();
    }

    @Bridge(IO)
    public static void write(byte[] bytes, OutputStream out) throws IOException {
        out.write(bytes);
    }

    @Bridge(IO)
    public static boolean contentEquals(InputStream a, InputStream b) throws IOException {
        return Arrays.equals(a.readAllBytes(), b.readAllBytes());
    }
}
