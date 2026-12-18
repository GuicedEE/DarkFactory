package za.co.gedmarc;

import com.google.inject.Inject;
import org.apache.logging.log4j.LogManager;
import io.smallrye.mutiny.Uni;
import io.vertx.core.json.*;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.*;
import static za.co.gedmarc.Commands.*;
import static za.co.gedmarc.History.*;
import static za.co.gedmarc.History.State.*;

/** Same checkout for every issue. Only the Git ref update is serialized. */
final class Delivery {
    static final class Blocked extends RuntimeException {
        Blocked(String message) { super(message); }
    }

    private final History history;
    private final Api api;
    private final BiPredicate<String,String> matches;
    private final Map<Path,Factory.Slots> locks = new ConcurrentHashMap<>();

    @Inject Delivery(History history, Api api) {
        this(history,api,Delivery::githubOrigin);
    }

    Delivery(History history, Api api, BiPredicate<String,String> matches) {
        this.history = history;
        this.api = api;
        this.matches = matches;
    }

    static boolean githubOrigin(String repository, String url) {
        String normalized = url.replaceFirst("\\.git$","");
        return List.of("https://github.com/","git@github.com:","ssh://git@github.com/").stream()
            .anyMatch(prefix -> normalized.equalsIgnoreCase(prefix+repository));
    }

    Uni<Void> execute(Run run, Function<JsonObject,Uni<JsonObject>> implement) {
        return Uni.createFrom().deferred(() -> {
            var report = new JsonObject().put("issue",run.issue().key());
            return Workspace.open(run).chain(work -> {
                var lock = locks.computeIfAbsent(work.root(),ignored -> new Factory.Slots(1));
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

    private Uni<Void> prepare(Run run, Workspace work, Factory.Slots lock, JsonObject report,
                              Function<JsonObject,Uni<JsonObject>> implement) {
        Path root = work.root();
        return verifyOrigin(root,run.issue().key().split("#")[0])
            .chain(() -> git(root,"symbolic-ref","--short","HEAD"))
            .invoke(branch -> report.put("branch",branch))
            .chain(() -> git(root,"rev-parse","HEAD"))
            .invoke(base -> report.put("base",base))
            .chain(() -> cleanScope(work))
            .chain(() -> io(work::read))
            .chain(before -> {
                var context = new JsonObject().put("files",before).put("base",report.getString("base"))
                    .put("issue",run.issue().key()).put("title",run.issue().title()).put("body",run.issue().body());
                return history.recordEvent(run,null,CHECKED_OUT,report)
                    .chain(() -> implement.apply(context))
                    .chain(edits -> apply(run,work,before,edits,report,lock));
            });
    }

    private Uni<Void> cleanScope(Workspace work) {
        var args = new ArrayList<>(List.of("status","--porcelain","--untracked-files=all","--"));
        args.addAll(work.paths());
        return git(work.root(),args.toArray(String[]::new)).invoke(status -> {
            if (!status.isEmpty()) throw new Blocked("Pre-existing edits in issue scope");
        }).replaceWithVoid();
    }

    private Uni<Void> verifyOrigin(Path root, String repo) {
        return git(root,"remote","get-url","--all","origin").chain(fetch -> {
            if (!matches.test(repo,fetch)) throw new Blocked("Unexpected fetch origin");
            return git(root,"remote","get-url","--push","--all","origin");
        }).invoke(push -> {
            if (!matches.test(repo,push)) throw new Blocked("Unexpected push origin");
        }).replaceWithVoid();
    }

    private Uni<Void> verifyRemote(Path root,String sha) {
        return git(root,"ls-remote","--exit-code","origin","refs/heads/master").invoke(line -> {
            if (!line.equals(sha+"\trefs/heads/master")) throw new Blocked("Remote master differs from "+sha);
        }).replaceWithVoid();
    }

    private Uni<Void> apply(Run run, Workspace work, JsonObject before, JsonObject edits, JsonObject report, Factory.Slots lock) {
        var plan = run.team().tests().get(run.issue().key().split("#")[0]);
        report.put("files",new JsonArray(List.copyOf(edits.fieldNames())));
        return api.confirm(run).chain(() -> cleanScope(work)).chain(() -> io(() -> work.write(before,edits)))
            .call(expected -> history.recordEvent(run,null,EDITED,report))
            .chain(expected -> test(run,work.root(),plan,report)
                .chain(() -> lock.run(Uni.createFrom().deferred(() -> api.confirm(run))
                    .chain(() -> commit(run,work,expected,edits.fieldNames(),report)))));
    }

    private Uni<Void> test(Run run, Path root, Config.TestPlan plan, JsonObject report) {
        report.put("tests",new JsonArray(plan.command()));
        return history.recordEvent(run,null,TESTING,report)
            .chain(() -> Commands.run(root,plan.command(),plan.timeoutSeconds(),true,null,Map.of(),
                "run="+run.id()+" issue="+run.issue().key()+" test"))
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
        return verifyOrigin(root,run.issue().key().split("#")[0])
            .chain(() -> git(root,"symbolic-ref","--short","HEAD"))
            .invoke(branch -> {
                if (!branch.equals(report.getString("branch"))) throw new Blocked("Branch changed");
            })
            .chain(() -> git(root,"rev-parse","HEAD"))
            .invoke(parent -> report.put("parent",parent))
            .call(parent -> verifyRemote(root,parent))
            .chain(() -> io(() -> {
                if (!expected.equals(work.read())) throw new Blocked("Reviewed files changed during testing");
                return true;
            }))
            .chain(() -> {
                report.put("stage",new JsonArray(add));
                return git(root,add.toArray(String[]::new));
            }).chain(() -> {
                report.put("commitCommand",new JsonArray(commit));
                return git(root,commit.toArray(String[]::new));
            })
            .chain(() -> git(root,"rev-parse","HEAD"))
            .invoke(sha -> report.put("commit",sha).put("push","git push --porcelain origin "+sha+":refs/heads/master"))
            .call(sha -> git(root,"diff-tree","--no-commit-id","-r","--name-only","-z",report.getString("parent"),sha)
                .invoke(names -> {
                    if (!Set.copyOf(Arrays.asList(names.split("\\x00"))).equals(files))
                        throw new Blocked("Commit contains unexpected paths");
                }))
            .call(sha -> history.recordEvent(run,null,COMMITTED,report))
            .chain(sha -> git(root,"push","--porcelain","origin",sha+":refs/heads/master")
                .call(output -> history.recordEvent(run,null,PUSHED,report))
                .chain(() -> verifyRemote(root,sha)))
            .chain(() -> history.recordEvent(run,null,VERIFIED,report.put("verified",true)
                .put("verification","git ls-remote --exit-code origin refs/heads/master"))).replaceWithVoid();
    }

    static String evidence(JsonObject report) {
        String result = report.getBoolean("verified",false) ? "Verified direct delivery to master." : "Blocked.";
        return result+"\n\n```json\n"+report.encodePrettily()+"\n```";
    }
}
