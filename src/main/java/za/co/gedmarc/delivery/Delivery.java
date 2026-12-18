package za.co.gedmarc.delivery;

import za.co.gedmarc.client.Api;
import za.co.gedmarc.config.Config;
import za.co.gedmarc.execution.Blocked;
import za.co.gedmarc.execution.Commands;
import za.co.gedmarc.execution.Slots;
import za.co.gedmarc.history.Call;
import za.co.gedmarc.history.History;

import com.google.inject.Inject;
import org.apache.logging.log4j.LogManager;
import io.smallrye.mutiny.Uni;
import io.vertx.core.json.*;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.*;
import static za.co.gedmarc.execution.Commands.*;
import static za.co.gedmarc.history.History.*;
import static za.co.gedmarc.history.History.State.*;

/** Same checkout for every issue. Only the Git ref update is serialized. */
public final class Delivery {
    private final History history;
    private final Api api;
    private final BiPredicate<String,String> matches;
    private final Map<Path,Slots> locks = new ConcurrentHashMap<>();

    @Inject Delivery(History history, Api api) {
        this(history,api,Delivery::githubOrigin);
    }

    public Delivery(History history, Api api, BiPredicate<String,String> matches) {
        this.history = history;
        this.api = api;
        this.matches = matches;
    }

    public static boolean githubOrigin(String repository, String url) {
        String normalized = url.replaceFirst("\\.git$","");
        return List.of("https://github.com/","git@github.com:","ssh://git@github.com/").stream()
            .anyMatch(prefix -> normalized.equalsIgnoreCase(prefix+repository));
    }

    public Uni<Void> execute(Run run, Function<JsonObject,Uni<JsonObject>> implement) {
        return Uni.createFrom().deferred(() -> {
            var report = new JsonObject().put("issue",run.issue().key());
            return Workspace.open(run).chain(work -> {
                var lock = locks.computeIfAbsent(work.root(),ignored -> new Slots(1));
                return prepare(run,work,lock,report,implement);
            }).onFailure().call(error -> {
                String reason = error instanceof Blocked ? error.getMessage() : error.getClass().getSimpleName();
                report.put("error",reason);
                LogManager.getLogger(Delivery.class).error("run={} issue={} blocked={}",run.id(),run.issue().key(),reason);
                return api.update(run,Api.Progress.BLOCKED,evidence(report))
                    .eventually(() -> history.recordEvent(run,null,FAILED,report).replaceWithVoid());
            }).chain(() -> api.update(run,Api.Progress.REVIEW,evidence(report)))
              .chain(() -> history.recordEvent(run,null,REPORTED,report).replaceWithVoid());
        });
    }

    private Uni<Void> prepare(Run run, Workspace work, Slots lock, JsonObject report,
                              Function<JsonObject,Uni<JsonObject>> implement) {
        Path root = work.root();
        return verifyOrigin(run,root,run.issue().key().split("#")[0])
            .chain(() -> git(run,root,"symbolic-ref","--short","HEAD"))
            .invoke(branch -> report.put("branch",branch))
            .chain(() -> git(run,root,"rev-parse","HEAD"))
            .invoke(base -> report.put("base",base))
            .chain(() -> cleanScope(run,work))
            .chain(() -> read(run,work))
            .chain(before -> {
                var context = new JsonObject().put("files",before).put("base",report.getString("base"))
                    .put("issue",run.issue().key()).put("title",run.issue().title()).put("body",run.issue().body());
                return history.recordEvent(run,null,CHECKED_OUT,report)
                    .chain(() -> implement.apply(context))
                    .chain(edits -> apply(run,work,before,edits,report,lock));
            });
    }

    private Uni<JsonObject> read(Run run, Workspace work) {
        var input = new JsonObject().put("directory",work.root().toString()).put("paths",new JsonArray(work.paths()));
        return Call.trace(history,run,Call.Kind.READ_FILES,null,null,input,
            call -> io(work::read).invoke(call::files));
    }

    private Uni<String> git(Run run, Path root, String... args) {
        var input = new JsonObject().put("directory",root.toString()).put("args",new JsonArray(List.of(args)));
        return Call.trace(history,run,Call.Kind.GIT,null,null,input,call -> Commands.git(call,root,args));
    }

    private Uni<Void> cleanScope(Run run, Workspace work) {
        var args = new ArrayList<>(List.of("status","--porcelain","--untracked-files=all","--"));
        args.addAll(work.paths());
        return git(run,work.root(),args.toArray(String[]::new)).invoke(status -> {
            if (!status.isEmpty()) throw new Blocked("Pre-existing edits in issue scope");
        }).replaceWithVoid();
    }

    private Uni<Void> verifyOrigin(Run run, Path root, String repo) {
        return git(run,root,"remote","get-url","--all","origin").chain(fetch -> {
            if (!matches.test(repo,fetch)) throw new Blocked("Unexpected fetch origin");
            return git(run,root,"remote","get-url","--push","--all","origin");
        }).invoke(push -> {
            if (!matches.test(repo,push)) throw new Blocked("Unexpected push origin");
        }).replaceWithVoid();
    }

    private Uni<Void> verifyRemote(Run run, Path root,String sha) {
        return git(run,root,"ls-remote","--exit-code","origin","refs/heads/master").invoke(line -> {
            if (!line.equals(sha+"\trefs/heads/master")) throw new Blocked("Remote master differs from "+sha);
        }).replaceWithVoid();
    }

    private Uni<Void> apply(Run run, Workspace work, JsonObject before, JsonObject edits, JsonObject report, Slots lock) {
        var plan = run.team().tests().get(run.issue().key().split("#")[0]);
        report.put("files",new JsonArray(List.copyOf(edits.fieldNames())));
        return api.confirm(run).chain(() -> cleanScope(run,work))
            .chain(() -> Call.trace(history,run,Call.Kind.WRITE_FILES,null,null,
                new JsonObject().put("directory",work.root().toString()).put("edits",edits),
                call -> io(() -> work.write(before,edits)).invoke(call::files)))
            .call(expected -> history.recordEvent(run,null,EDITED,report))
            .chain(expected -> test(run,work.root(),plan,report)
                .chain(() -> lock.run(Uni.createFrom().deferred(() -> api.confirm(run))
                    .chain(() -> commit(run,work,expected,edits.fieldNames(),report)))));
    }

    private Uni<Void> test(Run run, Path root, Config.TestPlan plan, JsonObject report) {
        report.put("tests",new JsonArray(plan.command()));
        return history.recordEvent(run,null,TESTING,report)
            .chain(() -> Call.trace(history,run,Call.Kind.TEST,null,null,new JsonObject()
                .put("directory",root.toString()).put("command",new JsonArray(plan.command())).put("timeout",plan.timeoutSeconds()),
                call -> Commands.run(root,plan.command(),plan.timeoutSeconds(),true,null,Map.of(),
                    "run="+run.id()+" issue="+run.issue().key()+" test").invoke(result -> result.capture(call))))
            .chain(result -> {
                report.put("exit",result.exit());
                var counts = result.output().lines().filter(line -> line.matches(
                    "(\\[INFO] )?Tests run: [0-9]+, Failures: [0-9]+, Errors: [0-9]+, Skipped: [0-9]+.*"))
                    .reduce((a,b) -> b).orElse("");
                if (!counts.isEmpty()) report.put("counts",counts.split(" -- ")[0]);
                return history.recordEvent(run,null,TESTED,report.copy().put("outputTail",
                    result.output().substring(Math.max(0,result.output().length()-4096))))
                    .invoke(ignored -> {
                        if (result.exit()!=0) throw new Blocked("Test command failed");
                    }).replaceWithVoid();
            });
    }

    private Uni<Void> commit(Run run, Workspace work, JsonObject expected, Set<String> files, JsonObject report) {
        Path root = work.root();
        var commit = new ArrayList<>(List.of("commit","--only","-m","Resolve "+run.issue().key(),"--"));
        commit.addAll(files);
        var add = new ArrayList<>(List.of("add","--intent-to-add","--"));
        add.addAll(files);
        return verifyOrigin(run,root,run.issue().key().split("#")[0])
            .chain(() -> git(run,root,"symbolic-ref","--short","HEAD"))
            .invoke(branch -> {
                if (!branch.equals(report.getString("branch"))) throw new Blocked("Branch changed");
            })
            .chain(() -> git(run,root,"rev-parse","HEAD"))
            .invoke(parent -> report.put("parent",parent))
            .call(parent -> verifyRemote(run,root,parent))
            .chain(() -> read(run,work).invoke(filesNow -> {
                if (!expected.equals(filesNow)) throw new Blocked("Reviewed files changed during testing");
            }))
            .chain(() -> {
                report.put("stage",new JsonArray(add));
                return git(run,root,add.toArray(String[]::new));
            }).chain(() -> {
                report.put("commitCommand",new JsonArray(commit));
                return git(run,root,commit.toArray(String[]::new));
            })
            .chain(() -> git(run,root,"rev-parse","HEAD"))
            .invoke(sha -> report.put("commit",sha).put("push","git push --porcelain origin "+sha+":refs/heads/master"))
            .call(sha -> git(run,root,"diff-tree","--no-commit-id","-r","--name-only","-z",report.getString("parent"),sha)
                .invoke(names -> {
                    if (!Set.copyOf(Arrays.asList(names.split("\\x00"))).equals(files))
                        throw new Blocked("Commit contains unexpected paths");
                }))
            .call(sha -> history.recordEvent(run,null,COMMITTED,report))
            .chain(sha -> git(run,root,"push","--porcelain","origin",sha+":refs/heads/master")
                .call(output -> history.recordEvent(run,null,PUSHED,report))
                .chain(() -> verifyRemote(run,root,sha)))
            .chain(() -> history.recordEvent(run,null,VERIFIED,report.put("verified",true)
                .put("verification","git ls-remote --exit-code origin refs/heads/master"))).replaceWithVoid();
    }

    static String evidence(JsonObject report) {
        String result = report.getBoolean("verified",false) ? "Verified direct delivery to master." : "Blocked.";
        return result+"\n\n```json\n"+report.encodePrettily()+"\n```";
    }
}
