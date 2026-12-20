package za.co.gedmarc.execution;

import za.co.gedmarc.history.Call;

import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.infrastructure.Infrastructure;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.Callable;

/** Exit notifications resume the pipeline. Process creation and file I/O stay off the event loop. */
public final class Commands {
    public record Result(int exit, String output, String stderr) {
        public void capture(Call call) { call.capture(output,stderr,exit); }
        public Result(int exit, String output) { this(exit,output,""); }
    }
    private static final Logger log = LogManager.getLogger(Commands.class);

    public static <T> Uni<T> io(Callable<T> action) {
        return Uni.createFrom().<T>item(() -> {
            try { return action.call(); }
            catch (RuntimeException e) { throw e; }
            catch (Exception e) { throw new IllegalStateException(e); }
        }).runSubscriptionOn(Infrastructure.getDefaultWorkerPool());
    }

    public static Uni<Result> run(Path root, List<String> argv, int seconds, boolean test) {
        return run(root,argv,seconds,test,null,Map.of(),"");
    }

    public static Uni<Result> run(Path root, List<String> argv, int seconds, boolean test, String prompt,
                           Map<String,String> credentials, String context) {
        boolean harness = prompt != null;
        String command = argv.getFirst().equals("git") ? "git "+argv.get(1) : Path.of(argv.getFirst()).getFileName().toString();
        String label = context.isEmpty() ? command : context+" command="+command;
        return io(() -> {
            var builder = new ProcessBuilder(argv).directory(root.toFile());
            var env = builder.environment();
            env.keySet().removeIf(name -> name.toUpperCase(Locale.ROOT).startsWith("GIT_"));
            env.put("GIT_TERMINAL_PROMPT","0");
            env.put("GCM_INTERACTIVE","Never");
            if (!test && !harness && (command.equals("git push") || command.equals("git ls-remote"))
                    && za.co.gedmarc.client.GithubRequests.executionEnabled()) {
                // Only GitHub HTTPS operations in this process use the CLI credential helper.
                env.put("GIT_CONFIG_COUNT","2");
                env.put("GIT_CONFIG_KEY_0","credential.https://github.com.helper");
                env.put("GIT_CONFIG_VALUE_0","");
                env.put("GIT_CONFIG_KEY_1","credential.https://github.com.helper");
                env.put("GIT_CONFIG_VALUE_1","!gh auth git-credential");
                env.put("GH_PROMPT_DISABLED","1");
            }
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
            return builder.start();
        }).onFailure().invoke(error -> log.error("Could not start {} in {} ({})",label,root,error.getClass().getSimpleName()))
          .chain(process -> {
            String tag = "pid="+process.pid()+" "+label;
            log.info("{} started in {}",tag,root);
            var stdout = io(() -> ProcessOutput.read(process.getInputStream(),tag,false,prompt,credentials.values()));
            var stderr = io(() -> ProcessOutput.read(process.getErrorStream(),tag,true,prompt,credentials.values()));
            var stdin = io(() -> {
                try (var input = process.getOutputStream()) {
                    if (harness) input.write(prompt.getBytes(StandardCharsets.UTF_8));
                }
                return true;
            });
            var exit = Uni.createFrom().completionStage(process::onExit);
            return Uni.combine().all().unis(stdout,stderr,stdin,exit).asTuple()
                .ifNoItem().after(Duration.ofSeconds(seconds)).fail()
                .onFailure().invoke(error -> {
                    log.error("{} failed ({})",tag,error.getClass().getSimpleName());
                    terminate(process);
                })
                .onCancellation().invoke(() -> {
                    log.warn("{} cancelled",tag);
                    terminate(process);
                })
                .map(results -> {
                    int code = process.exitValue();
                    if (code == 0) log.info("{} exit=0",tag);
                    else log.warn("{} exit={}",tag,code);
                    return new Result(code,results.getItem1(),results.getItem2());
                });
        });
    }

    private static void terminate(Process process) {
        process.descendants().forEach(ProcessHandle::destroyForcibly);
        process.destroyForcibly();
    }

    public static Uni<String> git(Path root, String... args) {
        return git(null,root,args);
    }

    public static Uni<String> git(Call call, Path root, String... args) {
        var argv = new ArrayList<String>();
        argv.add("git");
        argv.addAll(List.of(args));
        return run(root,argv,180,false).map(result -> {
            if (call!=null) result.capture(call);
            if (result.exit()!=0) {
                String reason = (result.output()+"\n"+result.stderr()).lines().filter(line -> line.contains("[rejected]") ||
                    line.contains("[remote rejected]") || line.contains("GH013")).findFirst().orElse("");
                throw new Blocked("git "+args[0]+" exited "+result.exit()+" "+reason);
            }
            return result.output().stripTrailing();
        });
    }
}
