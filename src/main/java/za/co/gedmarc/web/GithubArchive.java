package za.co.gedmarc.web;

import com.guicedee.client.IGuiceContext;
import io.vertx.ext.web.Router;
import io.vertx.sqlclient.Tuple;
import za.co.gedmarc.history.History;

/** Local opt-in archive. The importer owns these tables, independently of factory dispatch. */
final class GithubArchive {
    // Both index and direct issue lookups must use exactly the same visibility boundary.
    private static final String SCOPE = """
        WITH issues AS (
            SELECT * FROM factory_github_issue i WHERE $1::boolean
                OR i.data#>>'{repository,visibility}'='PUBLIC'
                OR (i.data#>>'{repository,visibility}'='PRIVATE'
                    AND i.data#>>'{repository,nameWithOwner}' ~ '^[^/]+/[^/]+$'
                    AND lower(split_part(i.data#>>'{repository,nameWithOwner}','/',1))=ANY($2::text[]))
        ), visible_boards AS (
            SELECT * FROM factory_github_project WHERE $1 OR data->'public'='true'::jsonb
        ), memberships AS (
            SELECT m.id,m.project_id,m.issue_id,m.data FROM factory_github_item m JOIN visible_boards b ON b.id=m.project_id
            JOIN issues i ON i.id=m.issue_id
        ), items AS (
            SELECT * FROM memberships
            UNION ALL
            SELECT 'other-'||i.id,'other',i.id,'{}'::jsonb FROM issues i
            WHERE NOT EXISTS (SELECT 1 FROM memberships m WHERE m.issue_id=i.id)
        ), boards AS (
            SELECT * FROM visible_boards
            UNION ALL
            SELECT 'other','{"number":0,"url":"","title":"Other repositories","public":true,"closed":false}'::jsonb
            WHERE EXISTS (SELECT 1 FROM items WHERE project_id='other')
        ), work AS (
            SELECT w.* FROM factory_github_work w JOIN issues i ON i.id=w.issue_id
            WHERE $1 OR w.data->>'kind' IN ('Comment','ClosedEvent','ReopenedEvent')
        )
        """;
    private static final String INDEX = SCOPE + """
        , reports AS MATERIALIZED (
            SELECT issue_id, data->>'createdAt' AS ts, data->>'body' AS body
            FROM work WHERE data->>'kind'='Comment'
        ), receipts AS (
            -- The same receipt occurs in delivery, review and reconciliation comments.
            SELECT issue_id, min(ts) AS ts, fields
            FROM reports CROSS JOIN LATERAL regexp_matches(body,
                '(?n)^[*][*]Run:[*][*] ([^[:cntrl:]]+), tokens: input ([0-9][0-9,]{0,16}), cached input ([0-9][0-9,]{0,16}), output ([0-9][0-9,]{0,16}), duration (?:([0-9]{1,10})h )?(?:([0-9]{1,10})m )?([0-9]{1,10})s(?:, estimated cost [$]([0-9][0-9,]{0,16}(?:[.][0-9]{1,16})?))?[.]',
                'g') fields GROUP BY issue_id,fields
        ), attempts AS (
            SELECT issue_id,min(ts) AS ts,marker
            FROM reports CROSS JOIN LATERAL regexp_matches(body,
                '^<!-- dark-factory:(run|scenario-author) issue=[^ ]+ attempt=([0-9]+) state=finished outcome=([a-z_]+) -->') marker
            GROUP BY issue_id,marker
        ), history AS (
            SELECT issue_id,ts, (coalesce(fields[5]::bigint,0)*3600+coalesce(fields[6]::bigint,0)*60+fields[7]::bigint) AS seconds,
                replace(fields[2],',','')::bigint+replace(fields[3],',','')::bigint+replace(fields[4],',','')::bigint AS tokens,
                replace(fields[8],',','')::numeric AS usd, null::text AS outcome,
                substring(fields[1] from '^[^ ]+ codex/(gpt-[a-z0-9.-]+),') AS model,
                replace(fields[2],',','')::bigint AS tokens_in, replace(fields[3],',','')::bigint AS cached,
                replace(fields[4],',','')::bigint AS tokens_out
            FROM receipts
            UNION ALL SELECT issue_id,ts,null,null,null,marker[3],null,null,null,null FROM attempts
        ), execution AS (
            SELECT organization,project,issue,started_at AS ts,run_id,
                CASE WHEN kind='MODEL' THEN extract(epoch FROM finished_at-started_at) END AS seconds,
                (usage->>'input')::bigint+(usage->>'output')::bigint+coalesce((usage->>'cached')::bigint,0)
                    +coalesce((usage->>'cacheWrite')::bigint,0) AS tokens, cost_usd AS usd,
                coalesce((usage->>'aic')::numeric,(SELECT
                    CASE WHEN count(*)=count(credits) AND bool_and(credits ~ '^[0-9]+([.][0-9]+)?$')
                         THEN sum(CASE WHEN credits ~ '^[0-9]+([.][0-9]+)?$' THEN credits::numeric END) END FROM (
                    SELECT coalesce(x->>'ai_credits',x->>'aic') AS credits
                    FROM jsonb_array_elements(usage->'raw') x
                ) amounts)) AS aic,
                state='FAILED' AS failed, model, provider, harness, kind, cost_source,
                usage->'input' AS tokens_in, usage->'cached' AS cached,
                usage->'output' AS tokens_out, usage->'cacheWrite' AS cache_write
            FROM factory_call WHERE kind='MODEL' OR cost_usd IS NOT NULL OR usage ? 'aic' OR state='FAILED'
            UNION ALL
            SELECT organization,project,issue,recorded_at,run_id,null,null,null,null,true,null,null,null,null,null,null,null,null,null
            FROM factory_history WHERE state='FAILED'
        )
        SELECT json_build_object(
            'execution',(SELECT coalesce(json_agg(execution),'[]') FROM execution WHERE $1),
            'reports',(SELECT coalesce(json_agg(history),'[]') FROM history),
            'boards', (SELECT coalesce(json_agg(json_build_object(
                'id',id,'project',(data->>'number')::int,'title',data->>'title',
                'createdAt',data->>'createdAt','url',data->>'url',
                'private',coalesce(data->>'public','false')<>'true','organization',split_part(data->>'url','/',5),
                'state',CASE WHEN id='other' THEN 'UNASSIGNED' WHEN (data->>'closed')::boolean THEN 'CLOSED' ELSE 'OPEN' END
            ) ORDER BY (data->>'number')::int DESC),'[]') FROM boards),
            'issues',coalesce(json_agg(row ORDER BY ts DESC, id),'[]')
        )::text AS payload FROM (
            SELECT m.id, i.id AS node, (p.data->>'number')::int AS project,
                   p.data->>'title' AS orchestrator, m.data->>'status' AS status,
                   m.data->'archived' AS archived, split_part(p.data->>'url','/',5) AS board_org,
                   split_part(i.data#>>'{repository,nameWithOwner}','/',1) AS organization,
                   i.data#>>'{repository,nameWithOwner}' AS repository,
                   coalesce(i.data#>>'{repository,visibility}','UNKNOWN') AS visibility,
                   i.data->>'createdAt' AS created, i.data->>'closedAt' AS closed,
                   (i.data#>>'{repository,nameWithOwner}') || '#' || (i.data->>'number') AS issue,
                   i.data->>'title' AS title, i.data->>'state' AS state,
                   (SELECT coalesce(json_agg(w.data->>'createdAt'),'[]') FROM work w
                     WHERE w.issue_id=i.id AND w.data->>'kind'='ClosedEvent') AS closures,
                   i.data->>'updatedAt' AS ts, i.data->>'stateReason' AS reason,
                   (SELECT coalesce(json_agg(w.data->>'createdAt'),'[]')
                    FROM work w WHERE w.issue_id=i.id) AS activity
            FROM items m JOIN boards p ON p.id=m.project_id
                 JOIN issues i ON i.id=m.issue_id
        ) row
        """;
    private static final String WORK = SCOPE + """
        SELECT json_build_object('body',i.data->>'body','created',i.data->>'createdAt',
            'author',i.data#>>'{author,login}', 'work',coalesce((
                SELECT json_agg(CASE WHEN $1 OR w.data->>'kind'='Comment' THEN w.data ELSE w.data-'closer' END ORDER BY w.data->>'createdAt' DESC,w.id)
                FROM work w WHERE w.issue_id=i.id),'[]'))::text AS payload
        FROM issues i WHERE i.id=$3
        """;

    static io.vertx.core.Future<io.vertx.sqlclient.RowSet<io.vertx.sqlclient.Row>> query(
            io.vertx.sqlclient.SqlClient pool, MonitorUsers.Access access, String id) {
        var params = Tuple.tuple().addBoolean(access.owner()).addArrayOfString(access.organizations().toArray(String[]::new));
        return id == null ? pool.preparedQuery(INDEX).execute(params)
            : pool.preparedQuery(WORK).execute(params.addString(id));
    }

    static void install(Router router) {
        router.get("/api/monitor/projects").handler(ctx -> {
            var response = ctx.response().putHeader("Cache-Control","no-store");
            if (!MonitorRouter.local(ctx)) {
                response.setStatusCode(403).end();
                return;
            }
            var pool = IGuiceContext.get(History.class).pool();
            String id = ctx.request().getParam("issue");
            query(pool,MonitorRouter.access(ctx),id).onSuccess(rows -> {
                if (rows.size()==0) response.setStatusCode(404).end();
                else response.putHeader("Content-Type","application/json").end(rows.iterator().next().getString("payload"));
            }).onFailure(error -> response.setStatusCode(503).end());
        });
    }
}
