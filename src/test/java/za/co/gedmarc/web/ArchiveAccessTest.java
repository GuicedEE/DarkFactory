package za.co.gedmarc.web;

import com.guicedee.client.Environment;
import io.vertx.core.Future;
import io.vertx.core.Vertx;
import io.vertx.core.json.JsonObject;
import io.vertx.junit5.VertxExtension;
import io.vertx.pgclient.PgConnection;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import static org.junit.jupiter.api.Assertions.*;

@ExtendWith(VertxExtension.class)
class ArchiveAccessTest {
    private static <T> T await(Future<T> future) throws Exception {
        return future.toCompletionStage().toCompletableFuture().get(10,TimeUnit.SECONDS);
    }

    @Test void repositoryOwnerControlsListAndDetail(Vertx vertx) throws Exception {
        String url=Environment.getSystemPropertyOrEnvironment("FACTORY_TEST_DB","");
        Assumptions.assumeFalse(url.isBlank());
        var db=await(PgConnection.connect(vertx,url));
        try {
            await(db.query("""
                CREATE TEMP TABLE factory_history(organization text,project integer,issue text,recorded_at timestamptz,
                    run_id uuid,state text);
                CREATE TEMP TABLE factory_call(organization text,project integer,issue text,started_at timestamptz,
                    finished_at timestamptz,run_id uuid,state text,kind text,usage jsonb,cost_usd numeric,
                    model text,provider text,harness text,cost_source text);
                CREATE TEMP TABLE factory_github_project(id text,data jsonb);
                CREATE TEMP TABLE factory_github_issue(id text,data jsonb);
                CREATE TEMP TABLE factory_github_item(id text,project_id text,issue_id text,data jsonb);
                CREATE TEMP TABLE factory_github_work(id text,issue_id text,data jsonb);
                INSERT INTO factory_github_project VALUES
                  ('a','{"number":1,"title":"Visible","url":"https://github.com/orgs/Alpha/projects/1","public":true}'),
                  ('b','{"number":2,"title":"Confidential","url":"https://github.com/orgs/Alpha/projects/2","public":false}');
                INSERT INTO factory_github_issue VALUES
                  ('1','{"repository":{"nameWithOwner":"Beta/public","visibility":"PUBLIC"}}'),
                  ('2','{"repository":{"nameWithOwner":"Beta/private","visibility":"PRIVATE"}}'),
                  ('3','{"repository":{"nameWithOwner":"Alpha/private","visibility":"PRIVATE"}}'),
                  ('4','{"repository":{"nameWithOwner":"Alpha/unknown"}}');
                INSERT INTO factory_github_item VALUES
                  ('m1','b','1','{}'),('m2','a','2','{}'),('m3','b','3','{}'),('m4','a','4','{}');
                INSERT INTO factory_github_work VALUES ('w','2','{"kind":"Comment","body":"restricted"}');
                """).execute());
            var guest=MonitorUsers.Access.GUEST;
            var alpha=new MonitorUsers.Access("member",Set.of("alpha"),false);
            var beta=new MonitorUsers.Access("reader",Set.of("beta"),false);
            var owner=new MonitorUsers.Access("admin",Set.of("*"),false);
            for (var access : java.util.List.of(guest,alpha,beta,owner)) {
                var rows=await(GithubArchive.query(db,access,null));
                var index=new JsonObject(rows.iterator().next().getString("payload"));
                var ids=new java.util.HashSet<String>();
                for (var item : index.getJsonArray("issues")) ids.add(((JsonObject)item).getString("node"));
                var expected=access==guest ? Set.of("1") : access==alpha ? Set.of("1","3")
                    : access==beta ? Set.of("1","2") : Set.of("1","2","3","4");
                assertEquals(expected,ids);
                assertEquals(access==owner,index.encode().contains("Confidential"));
                for (String id : Set.of("1","2","3","4"))
                    assertEquals(expected.contains(id),await(GithubArchive.query(db,access,id)).size()==1);
            }
        } finally {
            await(db.close());
        }
    }
}
