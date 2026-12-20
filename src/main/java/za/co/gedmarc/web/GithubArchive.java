package za.co.gedmarc.web;

import com.guicedee.client.IGuiceContext;
import io.vertx.ext.web.Router;
import io.vertx.sqlclient.Tuple;
import za.co.gedmarc.history.History;

/** Local opt-in archive. The importer owns these tables, independently of factory dispatch. */
final class GithubArchive {
    private static final String INDEX = """
        SELECT json_build_object(
            'boards', (SELECT coalesce(json_agg(json_build_object(
                'id',id,'project',(data->>'number')::int,'title',data->>'title',
                'organization',split_part(data->>'url','/',5),
                'state',CASE WHEN (data->>'closed')::boolean THEN 'CLOSED' ELSE 'OPEN' END
            ) ORDER BY (data->>'number')::int DESC),'[]') FROM factory_github_project),
            'issues',coalesce(json_agg(row ORDER BY ts DESC, id),'[]')
        )::text AS payload FROM (
            SELECT m.id, i.id AS node, (p.data->>'number')::int AS project,
                   p.data->>'title' AS orchestrator, m.data->>'status' AS status,
                   m.data->'archived' AS archived, split_part(p.data->>'url','/',5) AS organization,
                   i.data#>>'{repository,nameWithOwner}' AS repository,
                   i.data->>'createdAt' AS created, i.data->>'closedAt' AS closed,
                   (i.data#>>'{repository,nameWithOwner}') || '#' || (i.data->>'number') AS issue,
                   i.data->>'title' AS title, i.data->>'state' AS state,
                   i.data->>'updatedAt' AS ts, i.data->>'stateReason' AS reason,
                   (SELECT coalesce(json_agg(w.data->>'createdAt'),'[]')
                    FROM factory_github_work w WHERE w.issue_id=i.id) AS activity
            FROM factory_github_item m JOIN factory_github_project p ON p.id=m.project_id
                 JOIN factory_github_issue i ON i.id=m.issue_id
        ) row
        """;
    private static final String WORK = """
        SELECT json_build_object('body',i.data->>'body','created',i.data->>'createdAt',
            'author',i.data#>>'{author,login}', 'work',coalesce((
                SELECT json_agg(w.data ORDER BY w.data->>'createdAt' DESC,w.id)
                FROM factory_github_work w WHERE w.issue_id=i.id),'[]'))::text AS payload
        FROM factory_github_issue i WHERE i.id=$1
        """;

    static void install(Router router) {
        router.get("/api/monitor/projects").handler(ctx -> {
            var response = ctx.response().putHeader("Cache-Control","no-store");
            var request = ctx.request();
            if (!MonitorRouter.enabled() || !"same-origin".equals(request.getHeader("Sec-Fetch-Site"))
                    || !request.remoteAddress().isInetSocket()
                    || !"127.0.0.1".equals(request.remoteAddress().hostAddress())
                    || !request.authority().host().matches("localhost|127[.]0[.]0[.]1")) {
                response.setStatusCode(403).end();
                return;
            }
            var pool = IGuiceContext.get(History.class).pool();
            String id = request.getParam("issue");
            var query = id == null ? pool.query(INDEX).execute() : pool.preparedQuery(WORK).execute(Tuple.of(id));
            query.onSuccess(rows -> {
                if (rows.size()==0) response.setStatusCode(404).end();
                else response.putHeader("Content-Type","application/json").end(rows.iterator().next().getString("payload"));
            }).onFailure(error -> response.setStatusCode(503).end());
        });
    }
}
