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
        return run(root,argv,seconds,test,null,Map.of());
    }

    static Uni<Result> run(Path root, List<String> argv, int seconds, boolean test, String prompt, Map<String,String> credentials) {
        return io(() -> {
            Path log = Files.createTempFile("darkfactory-", ".log");
            var builder = new ProcessBuilder(argv).directory(root.toFile())
                .redirectErrorStream(prompt == null).redirectOutput(log.toFile());
            if (prompt != null) builder.redirectError(ProcessBuilder.Redirect.DISCARD);
            var env = builder.environment();
            env.keySet().removeIf(name -> name.toUpperCase(Locale.ROOT).startsWith("GIT_"));
            env.put("GIT_TERMINAL_PROMPT","0");
            env.put("GCM_INTERACTIVE","Never");
            if (test || prompt != null) {
                var keep = Set.of("PATH","PATHEXT","JAVA_HOME","MAVEN_HOME","M2_HOME","HOME","USERPROFILE",
                    "TEMP","TMP","TMPDIR","WINDIR","SYSTEMROOT","COMSPEC","LANG","LOCALAPPDATA","APPDATA",
                    "PROGRAMFILES","PROGRAMFILES(X86)","NUMBER_OF_PROCESSORS","OS","PROCESSOR_ARCHITECTURE");
                env.keySet().removeIf(name -> !keep.contains(name.toUpperCase(Locale.ROOT)));
                if (test) env.put("CI","true");
                env.putAll(credentials);
                if (!credentials.isEmpty() && argv.getFirst().equals("wsl.exe"))
                    env.put("WSLENV",String.join(":",credentials.keySet()));
            }
            try {
                return new Child(builder.start(),log);
            } catch (IOException e) {
                Files.deleteIfExists(log);
                throw e;
            }
        }).chain(child -> io(() -> {
                try (var stdin = child.process().getOutputStream()) {
                    if (prompt != null) stdin.write(prompt.getBytes(StandardCharsets.UTF_8));
                }
                return child.process();
            }).chain(process -> Uni.createFrom().completionStage(process::onExit))
            .ifNoItem().after(Duration.ofSeconds(seconds)).fail()
            .onFailure().invoke(error -> terminate(child.process()))
            .onCancellation().invoke(() -> terminate(child.process()))
            .chain(done -> io(() -> {
                try (var input = Files.newInputStream(child.log())) {
                    long size = Files.size(child.log());
                    int limit = prompt == null ? 65536 : 8 * 1024 * 1024;
                    if (size > limit && prompt != null) throw new IOException("Harness output too large");
                    if (size > limit) input.skipNBytes(size-limit);
                    return new Result(done.exitValue(),new String(input.readNBytes(limit), StandardCharsets.UTF_8));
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
