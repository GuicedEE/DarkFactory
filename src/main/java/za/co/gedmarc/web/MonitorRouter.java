package za.co.gedmarc.web;

import com.guicedee.client.Environment;
import com.guicedee.client.IGuiceContext;
import com.guicedee.vertx.web.spi.VertxRouterConfigurator;
import io.vertx.ext.web.Router;
import io.vertx.ext.web.RoutingContext;
import io.vertx.ext.web.handler.SessionHandler;
import io.vertx.core.http.CookieSameSite;
import za.co.gedmarc.history.History;

public final class MonitorRouter implements VertxRouterConfigurator<MonitorRouter> {
    // Limit each source independently so a busy call stream cannot hide the last poll.
    private static final String SNAPSHOT = """
        WITH events AS (
            SELECT event_id AS id, run_id, recorded_at AS ts, organization, project, orchestrator,
                   issue, revision, state, agent, role, model,
                   CASE WHEN state='SCANNED' THEN detail->'items' END AS items,
                   CASE WHEN state='SCANNED' THEN detail->'ready' END AS ready,
                   CASE WHEN state='SCANNED' THEN detail->>'mode' END AS mode,
                   CASE WHEN state='CLAIMED' THEN detail->>'scan' END AS scan
            FROM factory_history ORDER BY recorded_at DESC LIMIT 500
        ), calls AS (
            SELECT call_id AS id, run_id, started_at AS ts, organization, project, orchestrator,
                   issue, revision, state, agent, role, model, kind, provider, effort, harness,
                   result_code, cost_usd, cost_source, usage->'input' AS tokens_in,
                   usage->'output' AS tokens_out, usage->'cached' AS cached, usage->'cacheWrite' AS cache_write, usage->'aic' AS aic,
                   round(extract(epoch FROM finished_at-started_at)*1000) AS ms,
                   CASE WHEN error ~ '^[a-zA-Z0-9_$]+$' THEN error END AS exception
            FROM factory_call ORDER BY started_at DESC LIMIT 500
        )
        SELECT json_build_object('events',coalesce((SELECT json_agg(e ORDER BY ts DESC) FROM events e),'[]'),
                                 'calls',coalesce((SELECT json_agg(c ORDER BY ts DESC) FROM calls c),'[]'))::text AS payload
        """;

    public static io.vertx.core.Future<String> snapshot(History history) {
        return history.pool().query(SNAPSHOT).execute().map(rows -> rows.iterator().next().getString("payload"));
    }

    @Override public Integer sortOrder() { return 0; }

    static boolean enabled() {
        return Boolean.parseBoolean(Environment.getSystemPropertyOrEnvironment("FACTORY_MONITOR_ENABLED","false"));
    }

    static boolean local(RoutingContext ctx) {
        var request = ctx.request();
        return enabled() && "same-origin".equals(request.getHeader("Sec-Fetch-Site"))
            && request.remoteAddress().isInetSocket() && "127.0.0.1".equals(request.remoteAddress().hostAddress())
            && request.authority().host().matches("localhost|127[.]0[.]0[.]1");
    }

    static MonitorUsers.Access access(RoutingContext ctx) {
        return ctx.get("monitor.access",MonitorUsers.Access.GUEST);
    }

    @Override public Router builder(Router router) {
        IGuiceContext.get(GithubWebhook.class).install(router);
        if (!enabled()) {
            router.get("/api/monitor/*").handler(ctx -> ctx.response().setStatusCode(403).end());
            return router;
        }
        var users=IGuiceContext.get(MonitorUsers.class);
        var sessions=SessionHandler.create(users.sessions)
            .setSessionCookieName("factory.monitor").setSessionCookiePath("/api/monitor")
            .setCookieHttpOnlyFlag(true).setCookieSameSite(CookieSameSite.STRICT)
            .setNagHttps(false).setLazySession(true).setSessionTimeout(1800000);
        router.get("/api/monitor/*").order(-5).handler(ctx -> {
            ctx.response().putHeader("Cache-Control","no-store");
            if (!local(ctx)) ctx.response().setStatusCode(403).end();
            else if (ctx.request().getCookie("factory.monitor")==null) ctx.next();
            else sessions.handle(ctx);
        }).handler(users::resolve);
        boolean archive = Boolean.parseBoolean(Environment.getSystemPropertyOrEnvironment("FACTORY_GITHUB_HISTORY","false"));
        if (archive) GithubArchive.install(router);
        IGuiceContext.get(MonitorAdmin.class).install(router,sessions);
        router.get("/api/monitor/history").handler(ctx -> {
            var response = ctx.response().putHeader("Cache-Control","no-store");
            if (!enabled()) {
                response.setStatusCode(403).end();
                return;
            }
            if (archive) response.putHeader("X-GitHub-History","enabled");
            var access=access(ctx);
            response.putHeader("X-Monitor-Role",access.role());
            if (access.administrator()) response.putHeader("X-Monitor-Admin","enabled");
            if (!access.username().isEmpty()) response.putHeader("X-Monitor-User",access.username());
            if (!access.owner()) {
                response.putHeader("Content-Type","application/json")
                    .end("{\"events\":[],\"calls\":[]}");
                return;
            }
            snapshot(IGuiceContext.get(History.class))
                .onSuccess(payload -> response.putHeader("Content-Type","application/json")
                    .end(payload))
                .onFailure(error -> response.setStatusCode(503).end());
        });
        return router;
    }
}
