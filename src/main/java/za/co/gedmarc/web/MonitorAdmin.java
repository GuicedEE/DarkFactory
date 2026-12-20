package za.co.gedmarc.web;

import com.google.inject.Inject;
import com.google.inject.Singleton;
import io.vertx.core.Future;
import io.vertx.core.Vertx;
import io.vertx.core.json.JsonArray;
import io.vertx.core.json.JsonObject;
import io.vertx.ext.web.Router;
import io.vertx.ext.web.RoutingContext;
import io.vertx.ext.web.handler.BodyHandler;
import io.vertx.ext.web.handler.SessionHandler;
import za.co.gedmarc.client.GithubRequests;
import za.co.gedmarc.config.Config;
import za.co.gedmarc.history.History;
import za.co.gedmarc.orchestration.Events;
import za.co.gedmarc.orchestration.Factory;
import java.util.concurrent.atomic.AtomicBoolean;

@Singleton
public final class MonitorAdmin {
    @Inject MonitorUsers users;
    @Inject Vertx vertx;
    @Inject Factory factory;
    @Inject Events events;
    @Inject GithubWebhook webhook;
    @Inject History history;
    @Inject Config config;
    private final AtomicBoolean submitting=new AtomicBoolean();

    private static final String ACTIVITY="""
        WITH events AS NOT MATERIALIZED (
            SELECT recorded_at AS ts, state, run_id, issue, organization,project,agent,model
            FROM factory_history
            UNION ALL
            SELECT coalesce(finished_at,started_at), 'CALL_'||state,run_id,issue,organization,project,agent,model
            FROM factory_call
        ), recent AS (
            SELECT * FROM events ORDER BY ts DESC LIMIT 50
        ), hours AS (
            SELECT date_trunc('hour',ts) AS hour, count(*) AS count
            FROM events WHERE ts>=date_trunc('hour',now())-interval '23 hours'
            GROUP BY 1
        )
        SELECT json_build_object(
            'hours',(SELECT json_agg(coalesce(h.count,0) ORDER BY slot) FROM
                generate_series(date_trunc('hour',now())-interval '23 hours',date_trunc('hour',now()),interval '1 hour') slot
                LEFT JOIN hours h ON h.hour=slot),
            'recent',(SELECT coalesce(json_agg(CASE WHEN $1::boolean THEN row_to_json(r)
                 ELSE json_build_object('ts',ts,'state',state) END ORDER BY ts DESC),'[]') FROM recent r)
        )::text AS payload
        """;

    void install(Router router,SessionHandler sessions) {
        router.get("/api/monitor/activity").handler(ctx -> {
            boolean details=MonitorRouter.access(ctx).administrator();
            answer(ctx,history.pool().preparedQuery(ACTIVITY).execute(io.vertx.sqlclient.Tuple.of(details)).map(rows -> {
                var data=new JsonObject(rows.iterator().next().getString("payload"));
                if (details) data.put("queued",new JsonArray(java.util.List.copyOf(events.queuedBoards())))
                    .put("nextPolls",events.nextPolls());
                return data.mergeIn(factory.activity(details)).put("state",events.status()).put("admin",details);
            }));
        });
        router.post("/api/monitor/admin/*").order(-5).handler(ctx -> {
            ctx.response().putHeader("Cache-Control","no-store");
            if (!MonitorRouter.local(ctx) || !"1".equals(ctx.request().getHeader("X-Factory-Admin"))
                    || !"application/json".equals(ctx.request().getHeader("Content-Type")))
                ctx.response().setStatusCode(403).end();
            else sessions.handle(ctx);
        }).handler(users::resolve).handler(MonitorAdmin::guard);
        router.post("/api/monitor/admin/*").order(-4)
            .handler(BodyHandler.create().setHandleFileUploads(false).setBodyLimit(65536));
        router.get("/api/monitor/admin/*").handler(MonitorAdmin::guard);
        router.get("/api/monitor/admin/settings").handler(ctx -> answer(ctx,settings()));
        router.post("/api/monitor/admin/users").handler(ctx -> answer(ctx,users.accounts(ctx.body().asJsonObject())
            .map(list -> new JsonObject().put("users",list))));
        router.post("/api/monitor/admin/boards").handler(ctx -> {
            var b=ctx.body().asJsonObject();
            String org=b.getString("organization");
            int project=b.getInteger("project");
            var selection=b.getBoolean("enabled") ? factory.select(org,project,true) : events.control(org,project,false);
            answer(ctx,Future.fromCompletionStage(selection.subscribeAsCompletionStage()).compose(v->settings()));
        });
        router.post("/api/monitor/admin/board-control").handler(ctx -> {
            var body=ctx.body().asJsonObject();
            String org=body.getString("organization","");
            int project=body.getInteger("project",0);
            String action=body.getString("action","");
            if (org.length()>39 || !org.matches("[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*") || project<1 ||
                    !java.util.Set.of("start","stop").contains(action)) {
                ctx.response().setStatusCode(400).end();
                return;
            }
            boolean start=action.equals("start");
            answer(ctx,Future.fromCompletionStage(events.control(org,project,start).subscribeAsCompletionStage())
                .compose(v -> settings()));
        });
        router.post("/api/monitor/admin/execution").handler(ctx -> {
            var body=ctx.body().asJsonObject();
            var saved=Future.fromCompletionStage(factory.plans.save(body).invoke(minutes ->
                events.updateInterval(body.getString("organization"),body.getInteger("project"),minutes))
                .subscribeAsCompletionStage());
            answer(ctx,saved.compose(ignored->settings()).recover(error -> {
                String message=error instanceof IllegalArgumentException ? error.getMessage() : "Check all required board settings.";
                ctx.response().setStatusCode(400);
                return Future.succeededFuture(new JsonObject().put("error",message));
            }));
        });
        router.post("/api/monitor/admin/run").handler(ctx -> {
            events.onRefresh("dashboard");
            answer(ctx,Future.succeededFuture(new JsonObject().put("accepted",true)));
        });
        router.post("/api/monitor/admin/requests").handler(ctx -> {
            var body=ctx.body().asJsonObject();
            if (!GithubRequests.enabled() || !body.getBoolean("confirmed",false) || !submitting.compareAndSet(false,true)) {
                ctx.response().setStatusCode(409).end();
                return;
            }
            answer(ctx,vertx.executeBlocking(()->GithubRequests.submit(body,GithubRequests::cli),false)
                .onComplete(done->submitting.set(false)));
        });
    }

    private static void guard(RoutingContext ctx) {
        if (MonitorRouter.local(ctx) && MonitorRouter.access(ctx).administrator()) ctx.next();
        else ctx.response().setStatusCode(403).end();
    }

    private static void answer(RoutingContext ctx,Future<JsonObject> result) {
        result.onSuccess(data -> ctx.response().putHeader("Content-Type","application/json").end(data.encode()))
            .onFailure(err -> ctx.response().setStatusCode(err instanceof IllegalArgumentException?400:503).end());
    }

    private Future<JsonObject> settings() {
        return users.accounts(null).compose(list->Future.fromCompletionStage(factory.plans.load().subscribeAsCompletionStage())
            .map(boards -> factory.plans.settings(boards).put("users",list).put("github",GithubRequests.enabled())
                .put("webhook",webhook.enabled()).put("lastDelivery",webhook.lastDelivery())
                .put("gitAuth",GithubRequests.executionEnabled() ? "GitHub CLI" :
                    !com.guicedee.client.Environment.getSystemPropertyOrEnvironment(config.githubTokenEnv(),"").isBlank()
                    ? "Configured GitHub token" : "GitHub write access not configured")));
    }
}
