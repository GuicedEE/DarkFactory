import org.teavm.model.*;
import org.teavm.model.emit.ProgramEmitter;
import org.teavm.vm.spi.*;

import java.util.*;

/**
 * Build-time compatibility boundaries for the standalone monitor generator. The guest still runs
 * Discovery, compileApp, the Angular processors and ServiceLoader. JVM server infrastructure is
 * unavailable and attempts to enter it fail explicitly.
 */
public final class ProjectPlatform implements TeaVMPlugin, org.teavm.classlib.ResourceSupplier {
    public String[] supplyResources(org.teavm.classlib.ResourceSupplierContext context) {
        var files = new ArrayList<String>();
        for (String path :
                List.of(
                        "angular.json",
                        "package.json",
                        "app.config.json",
                        "tsconfig.json",
                        "tsconfig.app.json",
                        "tsconfig.spec.json",
                        "polyfills.ts")) {
            String resource = "com/jwebmp/core/base/angular/typescript/JWebMP/" + path;
            if (getClass().getResource("/" + resource) != null) files.add(resource);
        }
        files.add("src/assets/monitor-icons.js");
        return files.toArray(String[]::new);
    }

    public void install(TeaVMHost host) {
        host.add(
                (ClassHolderTransformer)
                        (cls, context) -> {
                            String owner = cls.getName();
                            for (MethodHolder m : cls.getMethods()) {
                                if (m.getProgram() == null) continue;
                                String name = m.getName();
                                // TeaVM cannot link these JDK methods even in branches outside this
                                // fixture.
                                if (owner.startsWith("com.jwebmp.")) {
                                    for (var block : m.getProgram().getBasicBlocks())
                                        for (var instruction : block) {
                                            if (instruction
                                                            instanceof
                                                            org.teavm.model.instructions
                                                                            .InvokeInstruction
                                                                    call
                                                    && Set.of("getRecordComponents", "arrayType")
                                                            .contains(call.getMethod().getName())) {
                                                call.setArguments(call.getInstance());
                                                call.setInstance(null);
                                                call.setType(
                                                        org.teavm.model.instructions.InvocationType
                                                                .SPECIAL);
                                                call.setMethod(
                                                        call.getMethod()
                                                                        .getName()
                                                                        .equals("arrayType")
                                                                ? new MethodReference(
                                                                        WasiSupport.class,
                                                                        "arrayType",
                                                                        Class.class,
                                                                        Class.class)
                                                                : new MethodReference(
                                                                        WasiSupport.class,
                                                                        "records",
                                                                        Class.class,
                                                                        java.lang.reflect
                                                                                                .RecordComponent
                                                                                        []
                                                                                .class));
                                            }
                                        }
                                    for (var block : m.getProgram().getBasicBlocks())
                                        for (var instruction : block) {
                                            if (instruction
                                                            instanceof
                                                            org.teavm.model.instructions
                                                                            .InvokeInstruction
                                                                    call
                                                    && call.getMethod()
                                                            .getClassName()
                                                            .equals("java.io.File")
                                                    && call.getMethod()
                                                            .getName()
                                                            .equals("toPath")) {
                                                call.setArguments(call.getInstance());
                                                call.setInstance(null);
                                                call.setType(
                                                        org.teavm.model.instructions.InvocationType
                                                                .SPECIAL);
                                                call.setMethod(
                                                        new MethodReference(
                                                                WasiSupport.class,
                                                                "unsupportedPath",
                                                                java.io.File.class,
                                                                java.nio.file.Path.class));
                                            }
                                        }
                                }
                                // Match the complete JVM descriptor to keep overloads separate.
                                if (m.getModifiers().contains(ElementModifier.STATIC)) {
                                    for (var bridge : WasiSupport.class.getDeclaredMethods()) {
                                        if (!bridge.isAnnotationPresent(Bridge.class)) continue;
                                        var ref =
                                                new MethodReference(
                                                        "WasiSupport",
                                                        bridge.getName(),
                                                        java.util.stream.Stream.concat(
                                                                        Arrays.stream(
                                                                                bridge
                                                                                        .getParameterTypes()),
                                                                        java.util.stream.Stream.of(
                                                                                bridge
                                                                                        .getReturnType()))
                                                                .map(ValueType::parse)
                                                                .toArray(ValueType[]::new));
                                        if (!owner.equals(
                                                        bridge.getAnnotation(Bridge.class).value())
                                                || !m.getDescriptor().equals(ref.getDescriptor()))
                                            continue;
                                        var e = ProgramEmitter.create(m, context.getHierarchy());
                                        var args =
                                                new org.teavm.model.emit.ValueEmitter
                                                        [m.parameterCount()];
                                        for (int i = 0; i < args.length; i++)
                                            args[i] = e.var(i + 1, m.parameterType(i));
                                        if (m.getResultType() == ValueType.VOID) {
                                            e.invoke("WasiSupport", name, args);
                                            e.exit();
                                        } else e.invoke(ref, args).returnValue();
                                    }
                                }
                                if (owner.equals("org.apache.logging.log4j.LogManager")
                                        && (name.equals("getLogger")
                                                || name.equals("getRootLogger"))) {
                                    var e = ProgramEmitter.create(m, context.getHierarchy());
                                    e.invoke(
                                                    "com.guicedee.wasi.render.angular.AngularConsoleLogger",
                                                    "instance",
                                                    m.getResultType())
                                            .returnValue();
                                } else if (owner.equals(
                                                "com.jwebmp.core.base.angular.client.services.PageConfiguratorAnnotations$Providers")
                                        && name.equals("<clinit>")) {
                                    var e = ProgramEmitter.create(m, context.getHierarchy());
                                    e.setField(
                                            new FieldReference(owner, "TYPES"),
                                            e.invoke(WasiSupport.class, "pageTypes", List.class));
                                    e.exit();
                                } else if (owner.equals("org.apache.logging.log4j.LogManager")
                                        && name.equals("<clinit>")) {
                                    ProgramEmitter.create(m, context.getHierarchy()).exit();
                                } else if (owner.equals("com.guicedee.client.IGuiceContext")
                                                && Set.of("instance", "getContext", "getLoader")
                                                        .contains(name)
                                        || owner.equals("com.guicedee.guicedinjection.GuiceContext")
                                        || owner.equals("java.lang.reflect.RecordComponent")
                                        || owner.endsWith(".RecordDataTypeFactory")
                                        || owner.startsWith(
                                                "tools.jackson.core.internal.shaded.fdp.")
                                        || owner.endsWith(".AngularTranslationConfiguration")
                                                && Set.of("append", "write").contains(name)
                                                && m.getParameterTypes().length > 0
                                                && name.equals("write")
                                        || owner.startsWith("io.github.classgraph.")
                                        || owner.equals("com.guicedee.client.utils.ClassLoading")
                                        || owner.endsWith(".AngularApplicationToolchain")
                                                && m.getDescriptor()
                                                        .toString()
                                                        .contains("Ljava/nio/file/Path;")) {
                                    var e = ProgramEmitter.create(m, context.getHierarchy());
                                    if (name.equals("<clinit>")) e.exit();
                                    else
                                        e.construct(
                                                        UnsupportedOperationException.class,
                                                        e.constant(
                                                                "Outside SPI profile: "
                                                                        + owner
                                                                        + "."
                                                                        + name))
                                                .raise();
                                } else if (owner.equals("com.guicedee.client.Environment")
                                        && name.equals("loadNearestDotEnv")) {
                                    var e = ProgramEmitter.create(m, context.getHierarchy());
                                    e.invoke(Collections.class, "emptyMap", Map.class)
                                            .returnValue();
                                } else if (owner.equals("io.vertx.core.Vertx")
                                        && name.equals("currentContext")) {
                                    var e = ProgramEmitter.create(m, context.getHierarchy());
                                    e.constantNull(m.getResultType()).returnValue();
                                }
                            }
                        });
    }
}
