package za.co.gedmarc;

import io.vertx.core.Vertx;
import io.vertx.junit5.*;
import io.smallrye.mutiny.Uni;
import org.junit.jupiter.api.extension.ExtendWith;
import io.vertx.core.json.*;
import io.vertx.pgclient.PgBuilder;

import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import static org.junit.jupiter.api.Assertions.*;

class FactoryTest {
    String example() throws Exception { return Files.readString(Path.of("factory.example.json")); }

    @Test void configuration() throws Exception {
        assertEquals(4,Config.parse(example()).orchestrators().getFirst().agents().size());
        assertThrows(tools.jackson.databind.exc.ValueInstantiationException.class,() -> Config.parse(example().replace("127.0.0.1","example.org")));
        assertThrows(tools.jackson.databind.exc.ValueInstantiationException.class,() -> Config.parse(example().replace("IMPLEMENTER","ADVISOR")));
    }

    @Test void scope() {
        var files = new JsonObject().put("README.md","before");
        assertThrows(IllegalArgumentException.class,() -> Patch.create(files,files));
        assertThrows(IllegalArgumentException.class,() -> Patch.create(files,new JsonObject().put("other","bad")));
        assertTrue(Patch.create(files,new JsonObject().put("README.md","after")).contains("+after"));
    }

    private JsonObject item(int n,String revision) {
        var content = new JsonObject().put("id",n).put("number",n).put("title","Fix").put("body","Change text")
            .put("updated_at",revision).put("repository",new JsonObject().put("full_name","GuicedEE/DarkFactory"))
            .put("state","open").put("labels",new JsonArray().add(new JsonObject().put("name","dark-factory")));
        return new JsonObject().put("id",n).put("content_type","Issue").put("content",content)
            .put("fields",new JsonArray("[{\"name\":\"Status\",\"value\":{\"name\":{\"raw\":\"Ready\"}}}]"));
    }

    @Test @EnabledIfEnvironmentVariable(named="FACTORY_TEST_DB",matches=".+")
    @ExtendWith(VertxExtension.class)
    @org.junit.jupiter.api.Timeout(30)
    void concurrentRunsAndReplay(Vertx vertx, VertxTestContext test) throws Exception {
        String template = example();
        String revision = UUID.randomUUID().toString();
        var server = vertx.createHttpServer();
        var calls = new AtomicInteger();
        var comments = new AtomicInteger();
        var updates = new ConcurrentHashMap<String,String>();
        var pending = new ArrayList<io.vertx.core.http.HttpServerResponse>();
        server.requestHandler(exchange -> exchange.body().onSuccess(body -> {
                try {
                    String path = exchange.path();
                    String result;
                    if (path.endsWith("/fields")) result = """
                        [{"id":123,"name":"Status","options":[
                          {"id":"active","name":{"raw":"In Progress"}},
                          {"id":"review","name":{"raw":"In Review"}}]}]
                        """;
                    else if (path.endsWith("/comments")) {
                        if (!exchange.method().name().equals("POST")) throw new AssertionError();
                        comments.incrementAndGet();
                        exchange.response().setStatusCode(201);
                        result = "{}";
                    } else if (path.contains("/items/")) {
                        if ("PATCH".equals(exchange.method().name())) {
                            updates.put(path,body.toJsonObject().getJsonArray("fields").getJsonObject(0).getString("value"));
                            result = "{}";
                        } else {
                            result = item(1,revision).encode();
                            if (updates.containsKey(path)) result = result.replace("Ready","In Progress");
                        }
                    }
                    else if (path.endsWith("/items")) {
                        if (!exchange.query().contains("fields=123")) throw new AssertionError();
                        exchange.response().putHeader("Link","<http://127.0.0.1:"+server.actualPort()+"/page2>; rel=\"next\"");
                        result = new JsonArray().add(item(3,revision)).add(item(1,revision)).encode();
                    } else if (path.equals("/page2")) result = new JsonArray().add(item(2,revision)).encode();
                    else if (path.endsWith("/blocked_by")) result = path.contains("/3/") ? "[{\"id\":55}]" : "[]";
                    else if (path.equals("/v1/chat/completions")) {
                        calls.incrementAndGet();
                        var payload = new JsonObject(body.toString());
                        var messages = payload.getJsonArray("messages");
                        var task = new JsonObject(messages.getJsonObject(1).getString("content"));
                        JsonObject answer;
                        if (task.containsKey("candidate")) answer = new JsonObject().put("approved",true);
                        else if (task.containsKey("advice")) {
                            if (task.getJsonArray("advice").size()!=2) throw new AssertionError();
                            answer = new JsonObject().put("files",new JsonObject().put("README.md","changed"));
                        } else {
                            pending.add(exchange.response());
                            answer = new JsonObject().put("advice","test");
                        }
                        var choice = new JsonObject().put("message",new JsonObject().put("content",answer.encode()))
                            .put("finish_reason","stop");
                        result = new JsonObject().put("choices",new JsonArray().add(choice)).encode();
                        if (answer.containsKey("advice")) {
                            if (pending.size()==4) for (var response : pending) response.end(result);
                            return;
                        }
                    } else throw new AssertionError(path);
                    exchange.response().end(result);
                } catch (Throwable failure) {
                    exchange.response().setStatusCode(500).end();
                    test.failNow(failure);
                }
            }));
        Uni.createFrom().completionStage(() -> server.listen(0,"127.0.0.1").toCompletionStage()).chain(started -> {
            String root = "http://127.0.0.1:"+server.actualPort();
            var json = new JsonObject(template.replace("http://127.0.0.1:11434",root));
            var scope = new JsonObject();
            for (int i=1;i<=3;i++) scope.put("GuicedEE/DarkFactory#"+i,new JsonArray().add("README.md"));
            json.getJsonArray("orchestrators").getJsonObject(0).put("mode","RUN").put("updateGitHub",true).put("workspaces",new JsonObject().put("GuicedEE/DarkFactory",".")).put("files",scope);
            var config = Config.parse(json.encode());

            var pool = PgBuilder.pool().using(vertx).connectingTo(System.getenv("FACTORY_TEST_DB")).build();
            var rest = new RestClients(vertx.createHttpClient());
            var history = new History(pool);
            var api = new Api(rest,root,null);
            return history.initialize()
                .chain(() -> new Factory(config,api,history).reconcile())
                .chain(() -> new Factory(config,api,history).reconcile())
                .chain(() -> Uni.createFrom().completionStage(() -> pool.preparedQuery(
                    "select event_id,run_id from factory_history where revision=$1 and state='REVIEWED'")
                    .execute(io.vertx.sqlclient.Tuple.of(revision)).toCompletionStage()))
                .invoke(rows -> {
                    assertEquals(8,calls.get());
                    assertEquals(4,comments.get());
                    assertEquals(2,updates.size());
                    assertTrue(updates.values().stream().allMatch("review"::equals));
                    assertEquals(2,rows.size());
                    rows.forEach(row -> {
                        assertNotNull(row.getUUID("event_id"));
                        assertNotNull(row.getUUID("run_id"));
                    });
                })
                .eventually(rest::close).eventually(history::close);
        }).subscribe().with(rows -> test.completeNow(),test::failNow);
    }
}
