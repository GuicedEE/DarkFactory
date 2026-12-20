package za.co.gedmarc.orchestration;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonArray;
import io.vertx.core.json.JsonObject;
import io.vertx.sqlclient.Tuple;
import za.co.gedmarc.config.Config;
import za.co.gedmarc.config.Harness;
import za.co.gedmarc.config.Models;
import za.co.gedmarc.history.History;

import java.util.*;
import static za.co.gedmarc.config.Config.*;

/** One effective team per board. Never send model URLs, key settings or credentials to the browser. */
public final class BoardPlans {
    private final Config config;
    private final History history;

    BoardPlans(Config config,History history) {
        this.config=config;
        this.history=history;
    }

    public static final int DEFAULT_MINUTES=30;
    public record Board(Orchestrator team,boolean enabled,int revision,boolean polling,int minutes) {}

    private static String id(String org,int number) { return org.toLowerCase(Locale.ROOT)+"/"+number; }

    private Orchestrator defaults(String org,int number) {
        for (var team:config.orchestrators())
            if (team.organization().equalsIgnoreCase(org) && team.project()==number) return team;
        var template=config.orchestrators().getFirst();
        return new Orchestrator(id(org,number),org,number,Mode.MONITOR,template.harness(),
            template.label(),1,false,Map.of(),Map.of(),template.agents(),Map.of());
    }

    public Uni<List<Board>> load() {
        return Uni.createFrom().completionStage(() -> history.pool().query(
            "SELECT organization,project,enabled,execution,revision,polling,poll_minutes FROM factory_board_selection").execute().toCompletionStage())
            .map(rows -> {
                var boards=new LinkedHashMap<String,Board>();
                for (var team:config.orchestrators())
                    boards.put(id(team.organization(),team.project()),new Board(team,true,0,false,DEFAULT_MINUTES));
                for (var row:rows) {
                    var plan=row.getJsonObject("execution");
                    var org=row.getString("organization");
                    int number=row.getInteger("project");
                    var base=defaults(plan==null ? org : plan.getString("organization"),number);
                    if (!base.organization().equalsIgnoreCase(org)) throw new IllegalStateException("Mismatched board owner");
                    var team=plan==null ? base : decode(base,plan);
                    boards.put(id(org,number),new Board(team,row.getBoolean("enabled"),row.getInteger("revision"),
                        row.getBoolean("polling"),row.getInteger("poll_minutes")));
                }
                return List.copyOf(boards.values());
            });
    }

    private void validate(List<Orchestrator> teams) {
        if (!teams.isEmpty()) new Config(config.databaseEnv(),config.githubTokenEnv(),config.harness(),
            config.maxIssues(),config.maxAgents(),teams);
    }

    Uni<List<Orchestrator>> selected() {
        return load().map(boards -> {
            var result=boards.stream().filter(Board::enabled).map(Board::team).toList();
            validate(result);
            return result;
        });
    }

    private void check(List<Board> boards,Orchestrator candidate) {
        var all=new ArrayList<Orchestrator>();
        for (var board:boards)
            if (board.enabled() && !board.team().projectPath().equalsIgnoreCase(candidate.projectPath()))
                all.add(board.team());
        all.add(candidate);
        validate(all);
    }

    Uni<Void> checkSelection(String org,int number) {
        return load().invoke(boards -> check(boards,boards.stream().map(Board::team)
            .filter(t->t.organization().equalsIgnoreCase(org) && t.project()==number)
            .findFirst().orElseGet(()->defaults(org,number)))).replaceWithVoid();
    }

    /** Upsert the plan without enabling a paused or previously unknown board. */
    public Uni<Integer> save(JsonObject request) {
        return load().chain(boards -> {
            String org=request.getString("organization");
            int number=request.getInteger("project");
            var base=defaults(org,number);
            int expected=request.getInteger("revision");
            if (expected<0) throw new IllegalArgumentException("Invalid board revision");
            boolean configured=config.orchestrators().contains(base);
            var team=request.getBoolean("reset",false) ? base : decode(base,request.getJsonObject("plan"));
            check(boards,team);
            var value=request.getBoolean("reset",false) ? null : describe(team);
            Object interval=value==null ? DEFAULT_MINUTES : request.getJsonObject("plan").getValue("pollMinutes",DEFAULT_MINUTES);
            if (!(interval instanceof Integer minutes) || minutes<1 || minutes>1440)
                throw new IllegalArgumentException("Use a whole polling interval from 1 to 1440 minutes.");
            var args=Tuple.of(org.toLowerCase(Locale.ROOT),number,configured,value,expected,minutes);
            return Uni.createFrom().completionStage(()->history.pool().preparedQuery("""
                INSERT INTO factory_board_selection(organization,project,enabled,execution,revision,poll_minutes)
                VALUES($1,$2,$3,$4,1,$6)
                ON CONFLICT(organization,project) DO UPDATE SET execution=excluded.execution,
                    poll_minutes=excluded.poll_minutes,
                    revision=factory_board_selection.revision+1 WHERE factory_board_selection.revision=$5
                """).execute(args).toCompletionStage()).invoke(rows->{
                    if (rows.rowCount()!=1) throw new IllegalArgumentException("This board changed. Reopen the editor and try again.");
                }).replaceWith(minutes);
        });
    }

    public JsonObject settings(List<Board> boards) {
        var teams=new JsonArray();
        for (var board:boards) {
            var t=board.team();
            teams.add(new JsonObject().put("organization",t.organization()).put("project",t.project())
                .put("title",t.name()).put("mode",t.mode().name()).put("enabled",board.enabled())
                .put("polling",board.polling()).put("revision",board.revision())
                .put("plan",describe(t).put("pollMinutes",board.minutes())));
        }
        var models=new JsonArray();
        for (var model:Models.values()) {
            var runners=new JsonArray();
            for (var h:Harness.values()) if (h.supports(model.provider())) runners.add(h.name());
            models.add(new JsonObject().put("id",model.name()).put("name",model.modelName())
                .put("provider",model.provider().name()).put("runners",runners));
        }
        var template=config.orchestrators().getFirst();
        var fresh=describe(template).put("mode","MONITOR").put("pollMinutes",DEFAULT_MINUTES)
            .put("concurrency",1).put("repositories",new JsonArray());
        return new JsonObject().put("teams",teams).put("models",models).put("template",fresh)
            .put("defaultRunner",Objects.toString(config.harness(),"REST"))
            .put("maxIssues",config.maxIssues()).put("maxAgents",config.maxAgents());
    }

    private static JsonObject describe(Orchestrator team) {
        var agents=new JsonArray();
        for (var a:team.agents()) agents.add(new JsonObject().put("name",a.name()).put("role",a.role().name())
            .put("model",a.model().name()).put("effort",a.effort().name()).put("instructions",a.instructions())
            .put("harness",Objects.toString(a.harness(),"")));
        var repos=new JsonArray();
        for (String repo:new TreeSet<>(team.workspaces().keySet())) {
            var tests=team.tests().get(repo);
            var issues=new JsonArray();
            team.files().forEach((key,paths)->{
                if (key.startsWith(repo+"#")) issues.add(new JsonObject().put("number",key.substring(repo.length()+1))
                    .put("paths",String.join("\n",paths)));
            });
            repos.add(new JsonObject().put("repository",repo).put("workspace",team.workspaces().get(repo))
                .put("command",tests==null ? "" : String.join("\n",tests.command()))
                .put("timeout",tests==null ? 600 : tests.timeoutSeconds()).put("issues",issues));
        }
        return new JsonObject().put("organization",team.organization()).put("mode",team.mode().name()).put("label",team.label())
            .put("concurrency",team.concurrency()).put("harness",Objects.toString(team.harness(),""))
            .put("agents",agents).put("repositories",repos);
    }

    private static Harness runner(JsonObject object) {
        String value=object.getString("harness","");
        return value.isEmpty() ? null : Harness.valueOf(value);
    }

    private Orchestrator decode(Orchestrator base,JsonObject plan) {
        var mode=Mode.valueOf(plan.getString("mode"));
        var agents=new ArrayList<Agent>();
        for (Object raw:plan.getJsonArray("agents")) {
            var item=(JsonObject)raw;
            var name=item.getString("name","").strip();
            var model=Models.valueOf(item.getString("model"));
            var original=base.agents().stream().filter(a->a.name().equals(name) && a.provider()==model.provider())
                .findFirst().orElse(null);
            String key=original==null ? null : original.keyEnv();
            var harness=runner(item);
            var effective=harness!=null ? harness : runner(plan)!=null ? runner(plan) : config.harness();
            if (key==null && (effective==null || effective==Harness.REST))
                key=switch(model.provider()) { case ChatGPT -> "OPENAI_API_KEY"; case Claude -> "ANTHROPIC_API_KEY"; case Local -> null; };
            agents.add(new Agent(name,Role.valueOf(item.getString("role")),harness,model.provider(),
                original==null ? null : original.endpoint(),key,model,Models.Effort.valueOf(item.getString("effort")),
                item.getString("instructions"),original!=null && original.model()==model ? original.usdPerMillion() : null));
        }
        var workspaces=new LinkedHashMap<String,String>();
        var tests=new LinkedHashMap<String,TestPlan>();
        var files=new LinkedHashMap<String,List<String>>();
        for (Object raw:plan.getJsonArray("repositories")) {
            var item=(JsonObject)raw;
            var repo=base.scopedRepository(item.getString("repository","").strip());
            if (repo==null) throw new IllegalArgumentException("Choose a repository under "+base.organization()+".");
            var path=item.getString("workspace","").strip();
            if (path.isEmpty()) throw new IllegalArgumentException("Enter a checkout path for "+repo);
            if (workspaces.put(repo,path)!=null) throw new IllegalArgumentException("Duplicate repository "+repo);
            var command=item.getString("command","");
            if (!command.isBlank()) tests.put(repo,new TestPlan(command.lines().toList(),item.getInteger("timeout")));
            for (Object issue:item.getJsonArray("issues")) {
                var scope=(JsonObject)issue;
                String key=repo+"#"+scope.getString("number","").strip();
                var paths=scope.getString("paths","").lines().map(String::strip).filter(s->!s.isEmpty()).toList();
                if (files.put(key,paths)!=null) throw new IllegalArgumentException("Duplicate issue "+key);
            }
        }
        return new Orchestrator(base.name(),base.organization(),base.project(),mode,runner(plan),
            plan.getString("label","").strip(),plan.getInteger("concurrency"),mode==Mode.RUN,workspaces,tests,agents,files);
    }
}
