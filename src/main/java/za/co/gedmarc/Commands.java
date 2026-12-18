package za.co.gedmarc;

import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.infrastructure.Infrastructure;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.Callable;

/** Exit notifications resume the pipeline. Process creation and file I/O stay off the event loop. */
final class Commands {
    record Result(int exit, String output) {}
    private record Child(Process process, Path log) {}

    static <T> Uni<T> io(Callable<T> action) {
        return Uni.createFrom().<T>item(() -> {
            try { return action.call(); }
            catch (RuntimeException e) { throw e; }
            catch (Exception e) { throw new IllegalStateException(e); }
        }).runSubscriptionOn(Infrastructure.getDefaultWorkerPool());
    }

    static Uni<Result> run(Path root, List<String> argv, int seconds, boolean test) {
        return io(() -> {
            Path log = Files.createTempFile("darkfactory-", ".log");
            var builder = new ProcessBuilder(argv).directory(root.toFile())
                .redirectErrorStream(true).redirectOutput(log.toFile());
            var env = builder.environment();
            env.keySet().removeIf(name -> name.toUpperCase(Locale.ROOT).startsWith("GIT_"));
            env.put("GIT_TERMINAL_PROMPT","0");
            env.put("GCM_INTERACTIVE","Never");
            if (test) {
                var keep = Set.of("PATH","PATHEXT","JAVA_HOME","MAVEN_HOME","M2_HOME","HOME","USERPROFILE",
                    "TEMP","TMP","TMPDIR","WINDIR","SYSTEMROOT","COMSPEC","LANG","LOCALAPPDATA","APPDATA",
                    "PROGRAMFILES","PROGRAMFILES(X86)","NUMBER_OF_PROCESSORS","OS","PROCESSOR_ARCHITECTURE");
                env.keySet().removeIf(name -> !keep.contains(name.toUpperCase(Locale.ROOT)));
                env.put("CI","true");
            }
            Process process = builder.start();
            process.getOutputStream().close();
            return new Child(process,log);
        }).chain(child -> Uni.createFrom().completionStage(child.process()::onExit)
            .ifNoItem().after(Duration.ofSeconds(seconds)).fail()
            .onFailure().invoke(error -> terminate(child.process()))
            .onCancellation().invoke(() -> terminate(child.process()))
            .chain(done -> io(() -> {
                try (var input = Files.newInputStream(child.log())) {
                    long size = Files.size(child.log());
                    if (size > 65536) input.skipNBytes(size-65536);
                    return new Result(done.exitValue(),new String(input.readNBytes(65536), StandardCharsets.UTF_8));
                }
            })).eventually(() -> io(() -> { Files.deleteIfExists(child.log()); return null; })));
    }

    private static void terminate(Process process) {
        process.descendants().forEach(ProcessHandle::destroyForcibly);
        process.destroyForcibly();
    }

    static Uni<String> git(Path root, String... args) {
        var argv = new ArrayList<String>();
        argv.add("git");
        argv.addAll(List.of(args));
        return run(root,argv,180,false).map(result -> {
            if (result.exit()!=0) {
                String reason = result.output().lines().filter(line -> line.contains("[rejected]") ||
                    line.contains("[remote rejected]") || line.contains("GH013")).findFirst().orElse("");
                throw new Delivery.Blocked("git "+args[0]+" exited "+result.exit()+" "+reason);
            }
            return result.output().stripTrailing();
        });
    }
}
