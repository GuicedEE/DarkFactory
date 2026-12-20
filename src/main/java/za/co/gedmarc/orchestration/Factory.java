package za.co.gedmarc.orchestration;

import za.co.gedmarc.client.Api;
import za.co.gedmarc.config.Config;
import za.co.gedmarc.delivery.Delivery;
import za.co.gedmarc.delivery.Workspace;
import za.co.gedmarc.execution.Blocked;
import za.co.gedmarc.execution.Slots;
import za.co.gedmarc.history.History;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.*;
import java.util.*;
import org.apache.logging.log4j.LogManager;
import static za.co.gedmarc.config.Config.*;
import static za.co.gedmarc.history.History.*;
import static za.co.gedmarc.history.History.State.*;

public final class Factory {
    private final Config config;
    private final Api api;
    private final History history;
    private final Slots issues, agents;
    private final Delivery delivery;

    @com.google.inject.Inject public Factory(Config config, Api api, History history, Delivery delivery) {
        this.delivery = delivery;
        this.config = config;
        this.api = api;
        this.history = history;
        issues = new Slots(config.maxIssues());
        agents = new Slots(config.maxAgents());
    }

    private final Map<UUID,Run> active = new java.util.concurrent.ConcurrentHashMap<>();
    private final Map<String,JsonObject> workers = new java.util.concurrent.ConcurrentHashMap<>();
    private final Set<String> paused = java.util.concurrent.ConcurrentHashMap.newKeySet();

    private static String key(String org,int project) {
        return org.toLowerCase(Locale.ROOT)+"/"+project;
    }

    public JsonObject activity(boolean details) {
        var runs=List.copyOf(active.values());
        var agents=List.copyOf(workers.values());
        var scans=runs.stream().filter(r->r.issue()==null).count();
        var data=new JsonObject().put("scans",scans).put("issues",runs.size()-scans).put("agents",agents.size());
        if (details) {
            var tasks=new JsonArray();
            for (var r:runs) tasks.add(new JsonObject().put("id",r.id().toString())
                .put("board",r.team().organization()+" #"+r.team().project())
                .put("issue",r.issue()==null ? null : r.issue().key())
                .put("title",r.issue()==null ? "Scanning board" : r.issue().title()));
            data.put("tasks",tasks).put("workers",new JsonArray(agents));
        }
        return data;
    }

    private <T> Uni<T> track(Run run,Uni<T> task) {
        return Uni.createFrom().deferred(() -> {
            if (paused.contains(key(run.team().organization(),run.team().project()))) return Uni.createFrom().nullItem();
            active.put(run.id(),run);
            return task.onTermination().invoke(()->active.remove(run.id()));
        });
    }

    public Uni<Void> select(String org,int project,boolean enabled) {
        if (!org.matches("[A-Za-z0-9-]{1,39}") || project<1) throw new IllegalArgumentException();
        return Uni.createFrom().completionStage(() -> history.pool().preparedQuery("""
            INSERT INTO factory_board_selection(organization,project,enabled) VALUES($1,$2,$3)
            ON CONFLICT(organization,project) DO UPDATE SET enabled=excluded.enabled
            """).execute(io.vertx.sqlclient.Tuple.of(org.toLowerCase(Locale.ROOT),project,enabled)).toCompletionStage())
            .invoke(ignored->{ if (enabled) paused.remove(key(org,project)); else paused.add(key(org,project)); })
            .replaceWithVoid();
    }

    public Uni<List<Orchestrator>> selected() {
        return Uni.createFrom().completionStage(() -> history.pool().query(
            "SELECT organization,project,enabled FROM factory_board_selection").execute().toCompletionStage())
            .map(rows -> {
                var result=new LinkedHashMap<String,Orchestrator>();
                for (var t:config.orchestrators()) result.put(key(t.organization(),t.project()),t);
                for (var row:rows) {
                    var org=row.getString("organization");
                    int number=row.getInteger("project");
                    var id=key(org,number);
                    if (!row.getBoolean("enabled")) result.remove(id);
                    else if (!result.containsKey(id)) {
                        var template=config.orchestrators().getFirst();
                        result.put(id,new Orchestrator(id,org,number,Mode.MONITOR,template.harness(),
                            template.label(),1,false,Map.of(),Map.of(),template.agents(),Map.of()));
                    }
                }
                return List.copyOf(result.values());
            });
    }

    public Uni<Void> reconcile() {
        return selected().chain(teams -> teams.isEmpty() ? Uni.createFrom().voidItem() :
            Uni.join().all(teams.stream().map(this::scan).toList()).andCollectFailures().replaceWithVoid());
    }

    private Uni<Void> scan(Orchestrator team) {
        var run = new Run(team,null);
        return track(run,api.scan(run)).onItem().ifNotNull().call(board -> history.recordEvent(run,null,SCANNED,new JsonObject()
                .put("items",board.items()).put("ready",board.ready().size()).put("mode",team.mode().name())))
            .onFailure().call(error -> failure(run,null,error))
            .chain(board -> {
                if (board==null || team.mode()==Mode.MONITOR) return Uni.createFrom().voidItem();
                var tasks = board.ready().stream().filter(i -> team.files().containsKey(i.key()))
                    .map(i -> schedule(team,i,run.id())).toList();
                if (tasks.isEmpty()) return Uni.createFrom().voidItem();
                return Uni.join().all(tasks).usingConcurrencyOf(team.concurrency()).andCollectFailures().replaceWithVoid();
            });
    }

    private Uni<Void> schedule(Orchestrator team,Issue issue,UUID scan) {
        var run=new Run(team,issue);
        return issues.run(track(run,dispatch(run,scan)));
    }

    private Uni<Void> dispatch(Run run, UUID scan) {
        var issue = run.issue();
        return history.recordEvent(run,null,CLAIMED,new JsonObject().put("scan",scan.toString()))
            .chain(claimed -> {
                if (!claimed) return Uni.createFrom().voidItem();
                return api.update(run,Api.Progress.WORKING,"Started work on the configured local files.")
                    .chain(() -> delivery.execute(run,context -> implement(run,context)));
            });
    }

    private Uni<JsonObject> implement(Run run, JsonObject context) {
        return phase(run,Role.ADVISOR,context)
            .chain(advice -> phase(run,Role.IMPLEMENTER,context.put("advice",advice)))
            .chain(outputs -> {
                var candidate = outputs.getJsonObject(0);
                Workspace.validate(context.getJsonObject("files"),candidate.getJsonObject("files"));
                return phase(run,Role.REVIEWER,context.put("candidate",candidate)).chain(reviews -> {
                    boolean approved = reviews.stream().allMatch(r -> Boolean.TRUE.equals(((JsonObject)r).getValue("approved")));
                    return history.recordEvent(run,null,approved ? REVIEWED : REJECTED,new JsonObject()
                        .put("base",context.getString("base")).put("candidate",candidate).put("reviews",reviews))
                        .map(saved -> {
                            if (!approved) throw new Blocked("Review rejected the changes");
                            return candidate.getJsonObject("files");
                        });
                });
            });
    }

    private Uni<JsonArray> phase(Run run, Role role, JsonObject context) {
        var jobs = run.team().agents().stream().filter(agent -> agent.role()==role)
            .map(agent -> {
                var harness = run.team().harnessFor(agent,config.harness());
                var detail = new JsonObject().put("provider",agent.provider().name())
                    .put("effort",agent.effort().name()).put("harness",Objects.toString(harness,"REST"));
                String id=run.id()+"/"+agent.name();
                return agents.run(Uni.createFrom().deferred(()-> {
                    workers.put(id,new JsonObject().put("run",run.id().toString()).put("agent",agent.name())
                        .put("role",role.name()).put("model",agent.model().modelName()));
                    return history.recordEvent(run,agent,STARTED,detail)
                    .chain(() -> api.ask(run,agent,harness,context))
                    .call(output -> history.recordEvent(run,agent,FINISHED,output))
                    .onFailure().call(error -> failure(run,agent,error))
                    .onTermination().invoke(()->workers.remove(id));
                }));
            }).toList();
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
        LogManager.getLogger(Factory.class).error("organization={} project={} run={} failure={}",
            run.team().organization(),run.team().project(),run.id(),reason);
        return history.recordEvent(run,agent,FAILED,new JsonObject().put("error",reason));
    }
}
