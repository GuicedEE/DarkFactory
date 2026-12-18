package za.co.gedmarc;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.*;
import java.util.*;
import org.apache.logging.log4j.LogManager;
import static za.co.gedmarc.Config.*;
import static za.co.gedmarc.History.*;
import static za.co.gedmarc.History.State.*;

final class Factory {
    private final Config config;
    private final Api api;
    private final History history;
    private final Slots issues, agents;

    @com.google.inject.Inject Factory(Config config, Api api, History history) {
        this.config = config;
        this.api = api;
        this.history = history;
        issues = new Slots(config.maxIssues());
        agents = new Slots(config.maxAgents());
    }

    /** FIFO admission shared across teams, without blocking Vert.x threads. */
    private static final class Slots {
        private final Queue<Runnable> waiting = new ArrayDeque<>();
        private int available;

        Slots(int available) { this.available = available; }

        <T> Uni<T> run(Uni<T> job) {
            return Uni.createFrom().<Void>emitter(signal -> {
                synchronized (this) {
                    if (available == 0) {
                        waiting.add(() -> signal.complete(null));
                        return;
                    }
                    available--;
                }
                signal.complete(null);
            }).chain(() -> job.eventually(this::release));
        }

        private void release() {
            Runnable next;
            synchronized (this) {
                next = waiting.poll();
                if (next == null) available++;
            }
            if (next != null) next.run();
        }
    }

    Uni<Void> reconcile() {
        return Uni.createFrom().deferred(() -> Uni.join().all(config.orchestrators().stream()
            .map(this::scan).toList()).andCollectFailures().replaceWithVoid());
    }

    private Uni<Void> scan(Orchestrator team) {
        var run = new Run(team,null);
        return api.scan(team).call(board -> history.recordEvent(run,null,SCANNED,new JsonObject()
                .put("items",board.items()).put("ready",board.ready().size()).put("mode",team.mode().name())))
            .onFailure().call(error -> failure(run,null,error))
            .chain(board -> {
                if (team.mode()==Mode.MONITOR) return Uni.createFrom().voidItem();
                var tasks = board.ready().stream().filter(i -> team.files().containsKey(i.key()))
                    .map(i -> issues.run(dispatch(new Run(team,i),run.id()))).toList();
                if (tasks.isEmpty()) return Uni.createFrom().voidItem();
                return Uni.join().all(tasks).usingConcurrencyOf(team.concurrency()).andCollectFailures().replaceWithVoid();
            });
    }

    private Uni<Void> dispatch(Run run, UUID scan) {
        var issue = run.issue();
        return history.recordEvent(run,null,CLAIMED,new JsonObject().put("scan",scan.toString()))
            .chain(claimed -> {
                if (!claimed) return Uni.createFrom().voidItem();
                return api.update(run,Api.Progress.WORKING,"Started work on the configured local files.")
                    .chain(() -> Workspace.sources(run)
                    .chain(context -> implement(run,context.put("issue",issue.key())
                        .put("title",issue.title()).put("body",issue.body())))
                    .onFailure().call(error -> api.update(run,Api.Progress.BLOCKED,"Execution failed. Check the application history.")));
            }).onFailure().call(error -> failure(run,null,error));
    }

    private Uni<Void> implement(Run run, JsonObject context) {
        return phase(run,Role.ADVISOR,context)
            .chain(advice -> phase(run,Role.IMPLEMENTER,context.put("advice",advice)))
            .chain(outputs -> {
                var candidate = outputs.getJsonObject(0);
                String patch = Patch.create(context.getJsonObject("files"),candidate.getJsonObject("files"));
                return phase(run,Role.REVIEWER,context.put("candidate",candidate)).chain(reviews -> {
                    boolean approved = reviews.stream().allMatch(r -> Boolean.TRUE.equals(((JsonObject)r).getValue("approved")));
                    return history.recordEvent(run,null,approved ? REVIEWED : REJECTED,new JsonObject()
                        .put("base",context.getString("base")).put("candidate",candidate).put("reviews",reviews)
                        .put("patch",approved ? patch : null))
                        .chain(() -> api.update(run,approved ? Api.Progress.REVIEW : Api.Progress.BLOCKED,
                            approved ? "Model-reviewed patch available for export. Repository tests and delivery remain outstanding."
                                     : "Review rejected the proposed patch."));
                });
            });
    }

    private Uni<JsonArray> phase(Run run, Role role, JsonObject context) {
        var jobs = run.team().agents().stream().filter(agent -> agent.role()==role)
            .map(agent -> agents.run(history.recordEvent(run,agent,STARTED,new JsonObject())
                .chain(() -> api.ask(agent,context))
                .call(output -> history.recordEvent(run,agent,FINISHED,output))
                .onFailure().call(error -> failure(run,agent,error)))).toList();
        if (jobs.isEmpty()) return Uni.createFrom().item(new JsonArray());
        return Uni.join().all(jobs).andCollectFailures().map(outputs -> {
            var array = new JsonArray();
            outputs.forEach(array::add);
            return array;
        });
    }

    private Uni<Boolean> failure(Run run, Agent agent, Throwable error) {
        while (error.getCause()!=null) error = error.getCause();
        String reason = error.getClass().getSimpleName();
        if (error.getMessage()!=null && error.getMessage().matches("HTTP [0-9]{3}")) reason = error.getMessage();
        LogManager.getLogger(Factory.class).error("project={} run={} failure={}",run.team().project(),run.id(),reason);
        return history.recordEvent(run,agent,FAILED,new JsonObject().put("error",reason));
    }
}
