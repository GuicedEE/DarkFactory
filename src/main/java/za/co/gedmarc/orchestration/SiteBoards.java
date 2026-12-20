package za.co.gedmarc.orchestration;

import com.guicedee.client.Environment;
import io.smallrye.mutiny.Uni;
import io.vertx.core.Vertx;
import io.vertx.core.http.HttpMethod;
import io.vertx.core.json.JsonArray;
import io.vertx.core.json.JsonObject;
import io.vertx.core.net.SocketAddress;
import io.vertx.ext.web.client.WebClient;
import org.apache.logging.log4j.LogManager;
import za.co.gedmarc.config.Models;
import za.co.gedmarc.history.History;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

/** Opt-in synchronization of board preferences. Execution policy remains local. */
public final class SiteBoards {
    private final Factory factory;
    private final Events events;
    private final History history;
    private final boolean archive;

    public SiteBoards(Factory factory,Events events,History history,boolean archive) {
        this.factory=factory;
        this.events=events;
        this.history=history;
        this.archive=archive;
    }

    private Uni<Map<String,String>> titles() {
        if (!archive) return Uni.createFrom().item(Map.of());
        return Uni.createFrom().completionStage(() -> history.pool().query("""
            SELECT split_part(data->>'url','/',5) AS org, (data->>'number')::int AS project,
                data->>'title' AS title FROM factory_github_project
            WHERE data->>'url' LIKE 'https://github.com/orgs/%/projects/%'
            """).execute().toCompletionStage()).map(rows -> {
                var names=new TreeMap<String,String>();
                for (var row:rows) names.put(row.getString("org")+"/"+row.getInteger("project"),row.getString("title"));
                return names;
            });
    }

    private Uni<JsonObject> local() {
        return factory.plans.load().chain(boards -> titles().map(names -> {
            var settings=factory.plans.settings(boards);
            var teams=settings.getJsonArray("teams");
            names.forEach((id,title) -> {
                var existing=teams.stream().map(JsonObject.class::cast)
                    .filter(t -> id.equalsIgnoreCase(t.getString("organization")+"/"+t.getInteger("project"))).findFirst();
                if (existing.isPresent()) existing.get().put("title",title);
                else {
                    var parts=id.split("/");
                    teams.add(new JsonObject().put("organization",parts[0]).put("project",Integer.parseInt(parts[1]))
                        .put("title",title).put("mode","MONITOR").put("enabled",false).put("polling",false)
                        .put("revision",0).put("plan",settings.getJsonObject("template").copy()));
                }
            });
            return settings;
        }));
    }

    public Uni<JsonObject> snapshot() {
        return local().map(settings -> {
            var rows=new JsonArray();
            var due=events.nextPolls();
            var active=factory.activity(true).getJsonArray("tasks");
            for (Object raw:settings.getJsonArray("teams")) {
                var t=(JsonObject)raw;
                var p=t.getJsonObject("plan");
                var agents=new JsonArray();
                for (Object item:p.getJsonArray("agents")) {
                    var a=(JsonObject)item;
                    var model=Models.valueOf(a.getString("model"));
                    var options=new JsonArray();
                    for (var m:Models.values()) if (m.provider()==model.provider())
                        options.add(new JsonObject().put("id",m.name()).put("label",m.modelName()));
                    agents.add(new JsonObject().put("name",a.getString("name")).put("role",a.getString("role"))
                        .put("model",model.name()).put("effort",a.getString("effort")).put("options",options));
                }
                var org=t.getString("organization");
                int project=t.getInteger("project");
                var key=Factory.key(org,project);
                var busy=active.stream().map(JsonObject.class::cast)
                    .anyMatch(task -> (org+" #"+project).equalsIgnoreCase(task.getString("board")));
                var row=new JsonObject();
                for (String k:List.of("organization","project","title","mode","enabled","polling","revision"))
                    row.put(k,t.getValue(k));
                rows.add(row.put("busy",busy).put("queued",events.queuedBoards().contains(key))
                    .put("next",due.get(key)).put("agents",agents).put("label",p.getString("label"))
                    .put("minutes",p.getInteger("pollMinutes")).put("concurrency",p.getInteger("concurrency")));
            }
            return new JsonObject().put("boards",rows).put("capacity",settings.getInteger("maxIssues"));
        });
    }

    public Uni<Void> apply(JsonObject change) {
        return local().chain(settings -> {
            var team=settings.getJsonArray("teams").stream().map(JsonObject.class::cast)
                .filter(t -> t.getString("organization").equalsIgnoreCase(change.getString("organization"))
                    && t.getInteger("project").equals(change.getValue("project"))).findFirst().orElseThrow();
            String org=team.getString("organization");
            int project=team.getInteger("project");
            String action=change.getString("action");
            if ("stop".equals(action)) return events.control(org,project,false);
            if (!team.getInteger("revision").equals(change.getValue("revision"))
                || !team.getBoolean("polling").equals(change.getValue("polling"))
                || !team.getString("mode").equals(change.getString("mode"))) throw new IllegalArgumentException();
            if ("start".equals(action) && !team.getBoolean("polling")) return events.control(org,project,true);
            if (!"configure".equals(action)) throw new IllegalArgumentException();
            var plan=team.getJsonObject("plan");
            if (!(change.getValue("concurrency") instanceof Integer n) || n<1 || n>settings.getInteger("maxIssues"))
                throw new IllegalArgumentException();
            plan.put("pollMinutes",change.getValue("minutes")).put("concurrency",n);
            var agents=plan.getJsonArray("agents");
            var edits=change.getJsonArray("agents");
            if (edits.size()!=agents.size()) throw new IllegalArgumentException();
            for(int i=0;i<agents.size();i++){
                var before=agents.getJsonObject(i);
                var after=edits.getJsonObject(i);
                var m=Models.valueOf(after.getString("model"));
                if (!before.getString("name").equals(after.getString("name"))
                    || Models.valueOf(before.getString("model")).provider()!=m.provider()) throw new IllegalArgumentException();
                before.put("model",m.name()).put("effort",Models.Effort.valueOf(after.getString("effort")).name());
            }
            return factory.plans.save(team).invoke(minutes->events.updateInterval(org,project,minutes)).replaceWithVoid();
        });
    }

    public void connect(Vertx vertx) {
        if (!Boolean.parseBoolean(Environment.getSystemPropertyOrEnvironment("FACTORY_SITE_BOARDS","false"))) return;
        String token;
        try { token=Files.readString(Path.of(Environment.getSystemPropertyOrEnvironment("FACTORY_WEBHOOK_INBOX_KEY_FILE",""))).strip(); }
        catch (java.io.IOException e) { throw new IllegalStateException("Missing site access key",e); }
        if (token.length()<48) throw new IllegalStateException("Invalid site access key");
        var client=WebClient.create(vertx);
        var address=SocketAddress.inetSocketAddress(443,Environment.getSystemPropertyOrEnvironment("FACTORY_WEBHOOK_INBOX_HOST","factory.guiced.net"));
        class Sync {
            String ack="";
            boolean accepted;
            void next() {
                snapshot().chain(state -> Uni.createFrom().completionStage(() ->
                    client.request(HttpMethod.POST,address,443,"factory.guiced.net","/api/boards/sync")
                        .ssl(true).followRedirects(false).timeout(12000).putHeader("Authorization","Bearer "+token)
                        .sendJsonObject(state.put("ack",ack).put("accepted",accepted)).toCompletionStage()))
                    .chain(reply -> {
                        if (reply.statusCode()==204) return Uni.createFrom().voidItem();
                        if (reply.statusCode()!=200) throw new IllegalStateException();
                        var edit=reply.bodyAsJsonObject();
                        String id=UUID.fromString(edit.getString("id")).toString();
                        if (id.equals(ack)) return Uni.createFrom().voidItem();
                        ack=id;
                        accepted=false;
                        return apply(edit).invoke(()->accepted=true).onFailure().recoverWithNull();
                    }).subscribe().with(v -> vertx.setTimer(accepted && !ack.isEmpty()?2000:3000,id->next()),error -> {
                        LogManager.getLogger(SiteBoards.class).warn("Board synchronization unavailable");
                        vertx.setTimer(10000,id->next());
                    });
            }
        }
        new Sync().next();
    }
}
