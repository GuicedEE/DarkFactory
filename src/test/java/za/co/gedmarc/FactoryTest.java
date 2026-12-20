package za.co.gedmarc;

import za.co.gedmarc.client.Api;
import za.co.gedmarc.client.RestClients;
import za.co.gedmarc.config.Config;
import za.co.gedmarc.config.Harness;
import za.co.gedmarc.config.Models;
import za.co.gedmarc.delivery.Delivery;
import za.co.gedmarc.delivery.Workspace;
import za.co.gedmarc.execution.Blocked;
import za.co.gedmarc.execution.Commands;
import za.co.gedmarc.execution.HarnessRunner;
import za.co.gedmarc.execution.ProcessOutput;
import za.co.gedmarc.history.History;
import za.co.gedmarc.history.Usage;
import za.co.gedmarc.orchestration.Factory;

import io.vertx.core.Vertx;
import io.vertx.junit5.*;
import io.smallrye.mutiny.Uni;
import org.junit.jupiter.api.extension.ExtendWith;
import io.vertx.core.json.*;
import com.guicedee.client.IGuiceContext;
import com.guicedee.client.Environment;
import com.guicedee.guicedinjection.GuiceApplication;

import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;
import org.junit.jupiter.api.*;
import static org.junit.jupiter.api.Assertions.*;

@ExtendWith(VertxExtension.class)
class FactoryTest {
    @org.junit.jupiter.api.io.TempDir Path directory;
    enum Case { SUCCESS, TEST_FAILURE, PUSH_REJECTED }
    @BeforeAll static void bootstrap() throws Exception {
        if (Environment.getSystemPropertyOrEnvironment("FACTORY_TEST_DB", "").isBlank()) return;
        System.setProperty("FACTORY_FIXTURE_KEY", "fixture-only");
        System.setProperty("FACTORY_MONITOR_ENABLED","true");
        var config = Config.parse(Files.readString(Path.of("factory.example.json"))
            .replace("DARK_FACTORY_DATABASE_URL","FACTORY_TEST_DB"));
        System.setProperty("GUICEDEE_DISCOVERY_MODE","spi");
        GuiceApplication.run(() -> {
            IGuiceContext.registerModule("darkfactory");
            Main.launch = new Main.Launch(config,false);
        });
    }

    @AfterAll static void shutdown() {
        if (Main.launch!=null) {
            System.clearProperty("FACTORY_FIXTURE_KEY");
            System.clearProperty("FACTORY_MONITOR_ENABLED");
            IGuiceContext.instance().destroy();
        }
    }

    String example() throws Exception { return Files.readString(Path.of("factory.example.json")); }

    @Test void ownerSession(Vertx vertx) throws Exception {
        Assumptions.assumeTrue(Main.launch!=null);
        var file=directory.resolve("users.json");
        System.setProperty("FACTORY_USERS_FILE",file.toString());
        var password=UUID.randomUUID().toString();
        var spec=new javax.crypto.spec.PBEKeySpec(password.toCharArray(),new byte[16],600000,256);
        var digest=javax.crypto.SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(spec);
        var verifier=Base64.getEncoder().encodeToString(new byte[16])+":"+Base64.getEncoder().encodeToString(digest.getEncoded());
        var users=new JsonObject()
            .put("operator",new JsonObject().put("administrator",true).put("passwordHash",verifier).put("organizations",new JsonArray().add("*")))
            .put("gedmarc",new JsonObject().put("passwordHash",verifier).put("organizations",new JsonArray().add("*")))
            .put("reader",new JsonObject().put("passwordHash",verifier).put("organizations",new JsonArray().add("Example")));
        var config=new JsonObject().put("users",users);
        Files.writeString(file,config.encode());
        int port=Integer.parseInt(Environment.getSystemPropertyOrEnvironment("HTTP_PORT","8080"));
        var client=io.vertx.ext.web.client.WebClient.create(vertx);
        try {
            var url="http://127.0.0.1:"+port+"/api/monitor/";
            var guest=client.getAbs(url+"history").putHeader("Sec-Fetch-Site","same-origin")
                .putHeader("X-Monitor-Role","owner").putHeader("Cookie","factory.monitor=owner").send()
                .toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals("guest",guest.getHeader("X-Monitor-Role"));
            for (var attempt : List.of(new JsonObject().put("password",password),
                    new JsonObject().put("username","owner").put("password",password).put("role","owner"),
                    new JsonObject().put("username","gedmarc"))) {
                var denied=client.postAbs(url+"login").putHeader("Sec-Fetch-Site","same-origin")
                    .sendJsonObject(attempt).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
                assertEquals(401,denied.statusCode());
                assertNull(denied.getHeader("set-cookie"));
            }
            var viewer=client.postAbs(url+"login").putHeader("Sec-Fetch-Site","same-origin")
                .sendJsonObject(new JsonObject().put("username","gedmarc").put("password",password).put("administrator",true))
                .toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals(200,viewer.statusCode());
            var viewerCookie=viewer.getHeader("set-cookie").split(";")[0];
            var deniedAdmin=client.getAbs(url+"admin/settings").putHeader("Sec-Fetch-Site","same-origin")
                .putHeader("Cookie",viewerCookie).putHeader("X-Monitor-Admin","enabled")
                .send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals(403,deniedAdmin.statusCode());
            var login=client.postAbs(url+"login").putHeader("Sec-Fetch-Site","same-origin")
                .sendJsonObject(new JsonObject().put("username","operator").put("password",password))
                .toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals(200,login.statusCode(),login.bodyAsString());
            assertEquals("owner",login.bodyAsString());
            var cookie=login.getHeader("set-cookie").split(";")[0];
            var history=client.getAbs(url+"history").putHeader("Sec-Fetch-Site","same-origin").putHeader("Cookie",cookie);
            assertEquals("owner",history.send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).getHeader("X-Monitor-Role"));
            assertEquals("enabled",history.send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).getHeader("X-Monitor-Admin"));
            var settings=client.getAbs(url+"admin/settings").putHeader("Sec-Fetch-Site","same-origin");
            assertEquals(403,settings.send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            var admin=settings.putHeader("Cookie",cookie).send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals(200,admin.statusCode());
            assertFalse(admin.bodyAsString().contains("passwordHash"));
            var execution=client.postAbs(url+"admin/execution").putHeader("Sec-Fetch-Site","same-origin").putHeader("X-Factory-Admin","1");
            var settingsBody=admin.bodyAsJsonObject();
            var draft=new JsonObject().put("organization","Temp-"+UUID.randomUUID().toString().substring(0,8))
                .put("project",82).put("revision",0).put("plan",settingsBody.getJsonObject("template"));
            assertEquals(403,execution.sendJsonObject(draft).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            execution.putHeader("Cookie",cookie);
            assertEquals(200,execution.sendJsonObject(draft).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            assertEquals(400,execution.sendJsonObject(draft).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            var control=client.postAbs(url+"admin/board-control").putHeader("Sec-Fetch-Site","same-origin").putHeader("X-Factory-Admin","1");
            var command=draft.copy().put("action","stop");
            assertEquals(403,control.sendJsonObject(command).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            control.putHeader("Cookie",cookie);
            assertEquals(200,control.sendJsonObject(command).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            assertEquals(400,control.sendJsonObject(command.put("action","all")).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            var change=new JsonObject().put("administrator",true).put("username","new-user").put("password",UUID.randomUUID().toString())
                .put("create",true).put("organizations",new JsonArray().add("Example"));
            var edit=client.postAbs(url+"admin/users").putHeader("Sec-Fetch-Site","same-origin").putHeader("X-Factory-Admin","1");
            assertEquals(403,edit.sendJsonObject(change).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            edit.putHeader("Cookie",cookie);
            var saved=edit.sendJsonObject(change).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals(200,saved.statusCode());
            assertFalse(saved.bodyAsString().contains("passwordHash"));
            var savedUsers=new JsonObject(Files.readString(file)).getJsonObject("users");
            assertFalse(savedUsers.getJsonObject("new-user").getBoolean("administrator",false));
            String firstHash=savedUsers.getJsonObject("new-user").getString("passwordHash");
            assertNotEquals(change.getString("password"),firstHash);
            change.put("create",false).put("password",UUID.randomUUID().toString()).put("organizations",new JsonArray().add("Second"));
            assertEquals(200,edit.sendJsonObject(change).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            var updated=new JsonObject(Files.readString(file)).getJsonObject("users").getJsonObject("new-user");
            assertNotEquals(firstHash,updated.getString("passwordHash"));
            assertEquals("Second",updated.getJsonArray("organizations").getString(0));
            var pulse=client.getAbs(url+"activity").putHeader("Sec-Fetch-Site","same-origin");
            var publicData=pulse.send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).bodyAsJsonObject();
            assertFalse(publicData.containsKey("tasks"));
            for (Object e:publicData.getJsonArray("recent")) assertEquals(Set.of("state","ts"),((JsonObject)e).fieldNames());
            assertTrue(pulse.putHeader("Cookie",cookie).send().toCompletionStage().toCompletableFuture()
                .get(5,TimeUnit.SECONDS).bodyAsJsonObject().containsKey("tasks"));
            var logout=client.postAbs(url+"logout").putHeader("Sec-Fetch-Site","same-origin").putHeader("Cookie",cookie)
                .send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals(200,logout.statusCode());
            assertEquals("guest",history.send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).getHeader("X-Monitor-Role"));
            var member=client.postAbs(url+"login").putHeader("Sec-Fetch-Site","same-origin")
                .sendJsonObject(new JsonObject().put("username","reader").put("password",password).put("role","owner"))
                .toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals("member",member.bodyAsString());
            var limited=client.getAbs(url+"history").putHeader("Sec-Fetch-Site","same-origin")
                .putHeader("Cookie",member.getHeader("set-cookie").split(";")[0]);
            var restricted=limited.send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
            assertEquals("member",restricted.getHeader("X-Monitor-Role"));
            assertEquals("reader",restricted.getHeader("X-Monitor-User"));
            assertTrue(restricted.bodyAsJsonObject().getJsonArray("calls").isEmpty());
            var limitedCookie=member.getHeader("set-cookie").split(";")[0];
            assertEquals(403,settings.putHeader("Cookie",limitedCookie).send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            assertEquals(403,edit.putHeader("Cookie",limitedCookie).sendJsonObject(change).toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).statusCode());
            users.getJsonObject("reader").put("organizations",new JsonArray());
            Files.writeString(file,config.encode());
            assertEquals("guest",limited.send().toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS).getHeader("X-Monitor-Role"));
        } finally {
            client.close();
            System.clearProperty("FACTORY_USERS_FILE");
        }
    }

    @Test void requestsCreateIssuesAndBoards() throws Exception {
        var calls=new ArrayList<List<String>>();
        za.co.gedmarc.client.GithubRequests.Command fake=(body,args)->{
            calls.add(List.of(args));
            if (args[0].equals("api")) assertEquals("Scope",body.getString("body"));
            return new JsonObject().put("number",17).encode();
        };
        var draft=new JsonObject().put("title","Example").put("body","Scope").put("kind","issue")
            .put("target","Other/Repo").put("board","Example/42");
        var issue=za.co.gedmarc.client.GithubRequests.submit(draft,fake);
        assertEquals("https://github.com/Other/Repo/issues/17",issue.getString("url"));
        assertEquals("repos/Other/Repo/issues",calls.getFirst().get(1));
        assertTrue(calls.getLast().contains("item-add"));
        var project=za.co.gedmarc.client.GithubRequests.submit(draft.put("kind","project").put("target","Example"),fake);
        assertEquals("https://github.com/orgs/Example/projects/17",project.getString("url"));
        assertTrue(calls.getLast().contains("--readme=Scope"));
        assertThrows(IllegalArgumentException.class,()->za.co.gedmarc.client.GithubRequests.submit(draft.put("target","../bad"),fake));
    }

    @Test void boardExecutionOverrides() {
        Assumptions.assumeTrue(Main.launch!=null);
        var factory=IGuiceContext.get(Factory.class);
        var plans=factory.plans;
        var timeout=java.time.Duration.ofSeconds(5);
        String org="Scope-"+UUID.randomUUID().toString().substring(0,8);
        var view=plans.settings(plans.load().await().atMost(timeout));
        assertFalse(view.encode().contains("keyEnv"));
        assertFalse(view.encode().contains("endpoint"));
        var plan=view.getJsonObject("template").copy().put("mode","RUN").put("concurrency",2);
        var request=new JsonObject().put("organization",org).put("project",23).put("revision",0).put("plan",plan);
        assertThrows(IllegalArgumentException.class,()->plans.save(request).await().atMost(timeout));
        var issue=new JsonObject().put("number","42").put("paths","src/Example.java");
        var repo=new JsonObject().put("repository",org+"/Repo").put("workspace",directory.toString())
            .put("timeout",90).put("command","mvn\nverify").put("issues",new JsonArray().add(issue));
        plan.put("repositories",new JsonArray().add(repo));
        var writer=plan.getJsonArray("agents").getJsonObject(2).put("effort","High").put("model","Sonnet55").put("harness","Codex");
        assertThrows(IllegalArgumentException.class,()->plans.save(request).await().atMost(timeout));
        writer.put("harness","Claude");
        plan.getJsonArray("agents").getJsonObject(3).put("harness","REST").put("model","Sol62").put("effort","Medium");
        assertEquals(30,plan.getInteger("pollMinutes"));
        for (Number invalid:List.of(0,1441,1.5)) {
            plan.put("pollMinutes",invalid);
            assertThrows(IllegalArgumentException.class,()->plans.save(request).await().atMost(timeout));
        }
        plan.put("pollMinutes",12);
        plans.save(request).await().atMost(timeout);
        assertThrows(IllegalArgumentException.class,()->plans.save(request).await().atMost(timeout));
        assertTrue(factory.selected().await().atMost(timeout).stream().noneMatch(t->t.organization().equalsIgnoreCase(org)));
        factory.select(org,23,true).await().atMost(timeout);
        try {
            var restarted=new Factory(Main.launch.config(),IGuiceContext.get(Api.class),IGuiceContext.get(History.class),IGuiceContext.get(Delivery.class));
            var team=restarted.selected().await().atMost(timeout).stream().filter(t->t.organization().equals(org)).findFirst().orElseThrow();
            var board=restarted.plans.load().await().atMost(timeout).stream().filter(b->b.team().equals(team)).findFirst().orElseThrow();
            assertEquals(12,board.minutes());
            assertFalse(board.polling());
            assertEquals(Config.Mode.RUN,team.mode());
            assertTrue(team.updateGitHub());
            assertEquals(List.of("mvn","verify"),team.tests().get(org+"/Repo").command());
            assertEquals(List.of("src/Example.java"),team.files().get(org+"/Repo#42"));
            var agent=team.agents().get(2);
            assertEquals(Models.Sonnet55,agent.model());
            assertEquals(Harness.Claude,team.harnessFor(agent,Harness.Codex));
            assertTrue(new HarnessRunner(Harness.Claude).command(agent,false).containsAll(List.of("claude-sonnet-5-5","high")));
            assertNull(team.harnessFor(team.agents().get(3),Harness.Codex));
            assertEquals(Models.Effort.Medium,team.agents().get(3).effort());
            assertThrows(IllegalArgumentException.class,()->plans.save(request.copy().put("project",24)).await().atMost(timeout));
            assertEquals(30,plans.save(request.put("revision",1).put("reset",true)).await().atMost(timeout));
            assertTrue(factory.selected().await().atMost(timeout).stream().anyMatch(t->t.organization().equalsIgnoreCase(org) && t.mode()==Config.Mode.MONITOR));
        } finally {
            factory.select(org,23,false).await().atMost(timeout);
        }
    }

    @Test void targetedBoardQueue(Vertx vertx) throws Exception {
        Assumptions.assumeTrue(Main.launch!=null);
        var calls=new CopyOnWriteArrayList<String>();
        var first=new CompletableFuture<io.vertx.core.http.HttpServerResponse>();
        var server=vertx.createHttpServer().requestHandler(req->{
            calls.add(req.path());
            if (calls.size()==1) first.complete(req.response());
            else req.response().end(req.path().endsWith("/fields") ? "[{\"name\":\"Status\",\"id\":123}]" : "[]");
        }).listen(0,"127.0.0.1").toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
        var history=IGuiceContext.get(History.class);
        var api=new Api(history,IGuiceContext.get(RestClients.class),"http://127.0.0.1:"+server.actualPort(),null);
        var factory=new Factory(Main.launch.config(),api,history,IGuiceContext.get(Delivery.class));
        var events=new za.co.gedmarc.orchestration.Events(factory,vertx);
        var timeout=java.time.Duration.ofSeconds(5);
        String org="queue-"+UUID.randomUUID().toString().substring(0,8);
        try {
            factory.select(org,41,true).await().atMost(timeout);
            factory.select(org,42,true).await().atMost(timeout);
            events.startBoard(org,41);
            var response=first.get(5,TimeUnit.SECONDS);
            events.startBoard(org,42);
            factory.select(org,42,false).await().atMost(timeout);
            events.stopBoard(org,42);
            assertTrue(events.queuedBoards().isEmpty());
            factory.select(org,41,false).await().atMost(timeout);
            factory.select(org,41,true).await().atMost(timeout);
            events.startBoard(org,41);
            events.startBoard(org,41);
            assertEquals(Set.of(org+"/41"),events.queuedBoards());
            response.end("[{\"name\":\"Status\",\"id\":123}]");
            for(int i=0;i<500 && !events.status().equals("Idle");i++) Thread.sleep(10);
            assertEquals("Idle",events.status());
            String prefix="/orgs/"+org+"/projectsV2/41/";
            assertEquals(List.of(prefix+"fields",prefix+"items",prefix+"fields",prefix+"items"),calls);
        } finally {
            factory.select(org,41,false).await().atMost(timeout);
            factory.select(org,42,false).await().atMost(timeout);
            server.close();
        }
    }

    @Test @SuppressWarnings("unchecked")
    void continuousPolling(Vertx vertx) throws Exception {
        Assumptions.assumeTrue(Main.launch!=null);
        var scans=new AtomicInteger();
        var server=vertx.createHttpServer().requestHandler(req->{
            if (req.path().endsWith("/fields")) {
                if (scans.incrementAndGet()==1) req.response().setStatusCode(503).end();
                else req.response().end("[{\"name\":\"Status\",\"id\":123}]");
            } else req.response().end("[]");
        }).listen(0,"127.0.0.1").toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
        var history=IGuiceContext.get(History.class);
        var api=new Api(history,IGuiceContext.get(RestClients.class),"http://127.0.0.1:"+server.actualPort(),null);
        var factory=new Factory(Main.launch.config(),api,history,IGuiceContext.get(Delivery.class));
        // Capture only scheduler timers. HTTP and database operations use real Vert.x.
        var callbacks=new ConcurrentHashMap<Long,io.vertx.core.Handler<Long>>();
        var ids=new AtomicLong();
        var delay=new AtomicLong();
        var clock=(Vertx)java.lang.reflect.Proxy.newProxyInstance(Vertx.class.getClassLoader(),new Class[]{Vertx.class},
            (proxy,method,args)->switch(method.getName()) {
                case "setTimer" -> {
                    long id=ids.incrementAndGet();
                    delay.set((long)args[0]);
                    callbacks.put(id,(io.vertx.core.Handler<Long>)args[1]);
                    yield id;
                }
                case "cancelTimer" -> callbacks.remove(args[0])!=null;
                default -> throw new AssertionError(method);
            });
        var events=new za.co.gedmarc.orchestration.Events(factory,clock);
        var restored=new za.co.gedmarc.orchestration.Events(factory,clock);
        var timeout=java.time.Duration.ofSeconds(5);
        String org="timer-"+UUID.randomUUID().toString().substring(0,8);
        try {
            events.control(org,15,true).await().atMost(timeout);
            for(int i=0;i<500 && events.nextPolls().isEmpty();i++) Thread.sleep(10);
            assertEquals(1,scans.get());
            assertEquals(1800000,delay.get());
            assertEquals(1,callbacks.size());
            long id=ids.get();
            callbacks.remove(id).handle(id);
            for(int i=0;i<500 && events.nextPolls().isEmpty();i++) Thread.sleep(10);
            assertEquals(2,scans.get());
            assertEquals(1,callbacks.size());
            events.stop();
            assertTrue(callbacks.isEmpty());
            restored.restorePolling().await().atMost(timeout);
            assertTrue(restored.nextPolls().containsKey(org+"/15"));
            restored.updateInterval(org,15,8);
            assertEquals(480000,delay.get());
            assertEquals(1,callbacks.size());
            long stale=ids.get();
            var callback=callbacks.get(stale);
            restored.control(org,15,false).await().atMost(timeout);
            callback.handle(stale);
            assertTrue(callbacks.isEmpty());
            assertTrue(restored.nextPolls().isEmpty());
            assertEquals("Idle",restored.status());
            assertEquals(2,scans.get());
        } finally {
            events.stop();
            restored.stop();
            factory.select(org,15,false).await().atMost(timeout);
            server.close();
        }
    }

    @Test void signedWebhookPickup(Vertx vertx) throws Exception {
        Assumptions.assumeTrue(Main.launch!=null);
        String org="hooks-"+UUID.randomUUID().toString().substring(0,8);
        var scans=new AtomicInteger();
        var github=vertx.createHttpServer().requestHandler(req->{
            if (req.path().endsWith("/fields")) {
                scans.incrementAndGet();
                req.response().end("[{\"name\":\"Status\",\"id\":123}]");
            } else if (req.path().endsWith("/15")) {
                req.response().end(new JsonObject().put("node_id","PVT_example").put("number",15)
                    .put("owner",new JsonObject().put("login",org)).encode());
            } else req.response().end("[]");
        }).listen(0,"127.0.0.1").toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
        var history=IGuiceContext.get(History.class);
        var api=new Api(history,IGuiceContext.get(RestClients.class),"http://127.0.0.1:"+github.actualPort(),null);
        var factory=new Factory(Main.launch.config(),api,history,IGuiceContext.get(Delivery.class));
        var events=new za.co.gedmarc.orchestration.Events(factory,vertx);
        var router=io.vertx.ext.web.Router.router(vertx);
        String key=UUID.randomUUID().toString();
        var file=Files.writeString(directory.resolve("signing"),key);
        System.setProperty("FACTORY_WEBHOOK_SECRET_FILE",file.toString());
        try { new za.co.gedmarc.web.GithubWebhook(events).install(router); }
        finally { System.clearProperty("FACTORY_WEBHOOK_SECRET_FILE"); }
        var server=vertx.createHttpServer().requestHandler(router).listen(0,"127.0.0.1").toCompletionStage().toCompletableFuture().get(5,TimeUnit.SECONDS);
        var client=io.vertx.ext.web.client.WebClient.create(vertx);
        var timeout=java.time.Duration.ofSeconds(5);
        try {
            var body=new JsonObject().put("organization",new JsonObject().put("login",org))
                .put("projects_v2_item",new JsonObject().put("project_node_id","PVT_example")).toBuffer();
            var mac=javax.crypto.Mac.getInstance("HmacSHA256");
            mac.init(new javax.crypto.spec.SecretKeySpec(key.getBytes(),"HmacSHA256"));
            var sig="sha256="+HexFormat.of().formatHex(mac.doFinal(body.getBytes()));
            var request=client.post(server.actualPort(),"127.0.0.1","/api/github/webhook")
                .putHeader("Content-Type","application/json").putHeader("X-GitHub-Event","projects_v2_item")
                .putHeader("X-GitHub-Delivery","delivery-1").putHeader("X-Hub-Signature-256",sig);
            factory.select(org,15,false).await().atMost(timeout);
            var site=new za.co.gedmarc.orchestration.SiteBoards(factory,events,history,false);
            var snapshot=site.snapshot().await().atMost(timeout);
            assertFalse(snapshot.encode().contains("instructions"));
            assertFalse(snapshot.encode().contains("workspace"));
            var edit=snapshot.getJsonArray("boards").stream().map(JsonObject.class::cast)
                .filter(b->org.equals(b.getString("organization"))).findFirst().orElseThrow();
            edit.put("action","configure").put("minutes",11).put("concurrency",1);
            edit.getJsonArray("agents").getJsonObject(0).put("effort","High");
            assertThrows(IllegalArgumentException.class,()->site.apply(edit.copy().put("mode","RUN")).await().atMost(timeout));
            var unsafe=edit.copy();
            unsafe.getJsonArray("agents").getJsonObject(0).put("model","Local");
            assertThrows(IllegalArgumentException.class,()->site.apply(unsafe).await().atMost(timeout));
            site.apply(edit).await().atMost(timeout);
            assertThrows(IllegalArgumentException.class,()->site.apply(edit).await().atMost(timeout));
            assertEquals(0,scans.get());
            site.apply(edit.put("revision",1).put("action","start")).await().atMost(timeout);
            var current=factory.plans.load().await().atMost(timeout).stream()
                .filter(b->org.equals(b.team().organization())).findFirst().orElseThrow();
            assertEquals(11,current.minutes());
            assertEquals(Models.Effort.High,current.team().agents().getFirst().effort());
            assertTrue(current.polling());
            for(int i=0;i<500 && events.nextPolls().isEmpty();i++) Thread.sleep(10);
            assertEquals(1,scans.get());
            assertEquals(401,request.sendBuffer(body.copy().appendString(" ")).toCompletionStage().toCompletableFuture().get().statusCode());
            assertEquals(202,request.sendBuffer(body).toCompletionStage().toCompletableFuture().get().statusCode());
            for(int i=0;i<500 && (scans.get()<2 || events.nextPolls().isEmpty());i++) Thread.sleep(10);
            assertEquals(2,scans.get());
            assertTrue(events.nextPolls().containsKey(org+"/15"));
            assertEquals(204,request.sendBuffer(body).toCompletionStage().toCompletableFuture().get().statusCode());
            events.webhook(org,"PVT_other",null).await().atMost(timeout);
            assertEquals("Idle",events.status());
            site.apply(edit.put("action","stop")).await().atMost(timeout);
            request.putHeader("X-GitHub-Delivery","delivery-2");
            assertEquals(202,request.sendBuffer(body).toCompletionStage().toCompletableFuture().get().statusCode());
            assertEquals("Idle",events.status());
            assertTrue(events.nextPolls().isEmpty());
            assertEquals(2,scans.get());
        } finally {
            events.stop();
            factory.select(org,15,false).await().atMost(timeout);
            client.close();
            server.close();
            github.close();
        }
    }

    @Test void boardSelection() throws Exception {
        Assumptions.assumeTrue(Main.launch!=null);
        var factory=IGuiceContext.get(Factory.class);
        String org="Test-"+UUID.randomUUID().toString().substring(0,8);
        factory.select(org,8,true).await().atMost(java.time.Duration.ofSeconds(5));
        var selected=factory.selected().await().atMost(java.time.Duration.ofSeconds(5));
        var extra=selected.stream().filter(t->t.organization().equalsIgnoreCase(org)).findFirst().orElseThrow();
        assertEquals(Config.Mode.MONITOR,extra.mode());
        assertFalse(extra.updateGitHub());
        factory.select(org,8,false).await().atMost(java.time.Duration.ofSeconds(5));
        assertFalse(factory.selected().await().atMost(java.time.Duration.ofSeconds(5)).contains(extra));
    }

    @Test void monitorResourcesAreDiscoveredWithoutScanning() throws Exception {
        var assets = com.jwebmp.core.base.angular.services.compiler.CompilerResource.find(null, "src/assets/**");
        var icons = assets.stream().filter(asset -> asset.path().equals("src/assets/monitor-icons.js"))
            .findFirst().orElseThrow();
        try (var input = icons.open()) {
            assertTrue(new String(input.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8)
                .contains("sharp-duotone-regular"));
        }
    }

    @Test void configuration() throws Exception {
        assertEquals(4,Config.parse(example()).orchestrators().getFirst().agents().size());
        assertThrows(tools.jackson.databind.exc.ValueInstantiationException.class,() -> Config.parse(example().replace("\"keyEnv\"", "\"endpoint\":\"http://example.org\",\"keyEnv\"")));
        assertThrows(tools.jackson.databind.exc.ValueInstantiationException.class,() -> Config.parse(example().replace("IMPLEMENTER","ADVISOR")));
    }

    @Test void organizations() throws Exception {
        var json = new JsonObject(example());
        var teams = json.getJsonArray("orchestrators");
        var second = teams.getJsonObject(0).copy().put("name","second").put("organization","Example-Org");
        teams.add(second);
        var team = Config.parse(json.encode()).orchestrators().getLast();
        assertEquals("/orgs/Example-Org/projectsV2/13",team.projectPath());
        assertEquals("Example-Org/Repo",team.scopedRepository("example-org/Repo"));
        assertNull(team.scopedRepository("Example-Org-Other/Repo"));
        second.put("workspaces",new JsonObject().put("Other/Repo","repo"));
        assertThrows(tools.jackson.databind.DatabindException.class, () -> Config.parse(json.encode()));
        second.put("workspaces",new JsonObject());
        for (String invalid : List.of("", "../Other", "guicedee")) {
            second.put("organization",invalid);
            assertThrows(tools.jackson.databind.DatabindException.class, () -> Config.parse(json.encode()));
        }
    }

    @Test void orchestratorHarnessPrecedence() throws Exception {
        var json = new JsonObject(example());
        var teams = json.getJsonArray("orchestrators");
        var override = teams.getJsonObject(0).copy().put("name","other").put("project",14).put("harness","Freehand");
        override.getJsonArray("agents").getJsonObject(0).put("harness","Codex");
        teams.add(override);
        var config = Config.parse(json.encode());
        var first = config.orchestrators().getFirst();
        var other = config.orchestrators().getLast();
        assertEquals(Harness.Codex,first.harnessFor(first.agents().getLast(),config.harness()));
        assertEquals(Harness.Freehand,other.harnessFor(other.agents().getLast(),config.harness()));
        assertEquals(Harness.Codex,other.harnessFor(other.agents().getFirst(),config.harness()));
        json.remove("harness");
        var inherited = Config.parse(json.encode());
        var rest = inherited.orchestrators().getFirst();
        assertNull(rest.harnessFor(rest.agents().getFirst(),inherited.harness()));
        for (String invalid : List.of("Claude","unknown")) {
            override.put("harness",invalid);
            assertThrows(tools.jackson.databind.DatabindException.class,() -> Config.parse(json.encode()));
        }
    }

    @Test void harnessSelection() throws Exception {
        var json = new JsonObject(example());
        var agents = json.getJsonArray("orchestrators").getJsonObject(0).getJsonArray("agents");
        agents.getJsonObject(1).put("harness","Freehand");
        agents.getJsonObject(3).put("harness","Claude").put("model","Sonnet55").put("provider","Claude");
        var config = Config.parse(json.encode());
        var team = config.orchestrators().getFirst();
        assertEquals(Harness.Codex,team.harnessFor(team.agents().getFirst(),config.harness()));
        assertEquals(Harness.Freehand,team.harnessFor(team.agents().get(1),config.harness()));
        assertEquals(Harness.Claude,team.harnessFor(team.agents().getLast(),config.harness()));
        for (var agent : team.agents()) {
            Harness harness = team.harnessFor(agent,config.harness());
            var runner = new HarnessRunner(harness);
            var direct = runner.command(agent,false);
            assertEquals(harness.getExecutableCLI(),direct.getFirst());
            assertTrue(direct.contains(agent.model().modelName()));
            var windows = runner.command(agent,true);
            assertEquals(List.of("wsl.exe","--shell-type","login","--"),windows.subList(0,4));
            assertEquals(direct,windows.subList(4,windows.size()));
        }
        assertThrows(tools.jackson.databind.DatabindException.class, () -> Config.parse(json.put("harness","Claude").encode()));
        assertThrows(tools.jackson.databind.DatabindException.class, () -> Config.parse(json.put("harness","unknown").encode()));
        var result = new JsonObject().put("type","result").put("status","done").put("summary","{\"approved\":true}");
        assertTrue(new HarnessRunner(Harness.Freehand).response(new Commands.Result(0,result.encode())).getBoolean("approved"));
        assertThrows(Blocked.class, () -> new HarnessRunner(Harness.Codex).response(new Commands.Result(1,"")));
    }

    @Test void reportedCreditsAreIndependentOfUsd() {
        String turn = """
            {"type":"turn.completed","usage":{"ai_credits":1.25,"cost_usd":0.03}}
            """;
        var usage = Usage.read(turn+turn,Harness.Codex,Models.Providers.ChatGPT,null);
        assertEquals(2.5,usage.tokens().getNumber("aic").doubleValue());
        assertEquals(0.06,usage.cost().doubleValue());
        for (String invalid : List.of("null","-1","true")) {
            var partial = Usage.read(turn+turn.replace("1.25",invalid),Harness.Codex,Models.Providers.ChatGPT,null);
            assertFalse(partial.tokens().containsKey("aic"));
            assertEquals(0.06,partial.cost().doubleValue());
        }
        var rest = Usage.read("{\"aic\":0}",null,Models.Providers.Local,null);
        assertEquals(0,rest.tokens().getNumber("aic").intValue());
        assertNull(rest.cost());
    }

    @Test void usageAndCost() {
        var rates = new Config.Rates(java.math.BigDecimal.TEN,java.math.BigDecimal.ONE,null,java.math.BigDecimal.TEN);
        String turn = """
            {"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":20,"output_tokens":10}}
            """;
        var codex = Usage.read(turn+turn,Harness.Codex,Models.Providers.ChatGPT,rates);
        assertEquals(160L,codex.tokens().getLong("input"));
        assertEquals(40L,codex.tokens().getLong("cached"));
        assertEquals("0.001840",codex.cost().toPlainString());
        assertEquals(Usage.Source.CONFIGURED_RATES,codex.source());
        assertNull(Usage.read(turn,Harness.Codex,Models.Providers.ChatGPT,null).cost());
        var claude = Usage.read("""
            {"type":"result","total_cost_usd":0.012,"usage":{"input_tokens":2,"cache_read_input_tokens":3,"output_tokens":4}}
            """,Harness.Claude,Models.Providers.Claude,rates);
        assertEquals("0.012",claude.cost().toPlainString());
        assertEquals(2L,claude.tokens().getLong("input"));
        var freehand = Usage.read("""
            {"type":"result","usage":{"cost_usd":0,"input_tokens":30,"cached_tokens":8,"cache_write_tokens":2,"output_tokens":4}}
            """,Harness.Freehand,Models.Providers.ChatGPT,null);
        assertEquals(20L,freehand.tokens().getLong("input"));
        assertEquals(0,freehand.cost().signum());
        assertEquals(Usage.Source.HARNESS_ESTIMATE,freehand.source());
        assertNull(Usage.read("{}",null,Models.Providers.Local,rates).cost());
    }

    @Test void processLogging() {
        var answer = new JsonObject().put("advice","private response").encode();
        var item = new JsonObject().put("type","agent_message").put("text",answer);
        String codex = new JsonObject().put("type","item.completed").put("item",item).encode();
        String claude = new JsonObject().put("type","result").put("result",answer).encode();
        assertEquals("item.completed agent_message",ProcessOutput.event(codex));
        assertEquals("result",ProcessOutput.event(claude));
        assertEquals(answer,new HarnessRunner(Harness.Codex).response(new Commands.Result(0,codex)).encode());
        assertEquals(answer,new HarnessRunner(Harness.Claude).response(new Commands.Result(0,claude)).encode());
        String log = ProcessOutput.redact("https://user:secret@github.com/repo token=sensitive Bearer abc key-value",
            List.of("key-value"));
        assertFalse(log.contains("secret") || log.contains("sensitive") || log.contains("abc") || log.contains("key-value"));
    }

    @Test void harnessStdin(VertxTestContext test) throws Exception {
        var prompt = new JsonObject().put("advice","quotes ' $HOME & spaces").encode();
        Files.writeString(directory.resolve("marker.txt"),"checkout:");
        var command = HarnessRunner.launch(java.io.File.separatorChar=='\\',List.of("cat","marker.txt","-"));
        Commands.run(directory,command,30,false,prompt,Map.of(),"stdin-test").subscribe().with(
            result -> test.verify(() -> {
                assertEquals(0,result.exit());
                assertEquals("checkout:"+prompt,result.output());
                test.completeNow();
            }),test::failNow);
    }

    @Test void approvedModels() throws Exception {
        var json = example().replace("\"harness\": \"Codex\",","");
        for (var agent : Config.parse(json).orchestrators().getFirst().agents()) {
            assertEquals(Models.Astra63, agent.model());
            assertEquals(Models.Effort.Light, agent.effort());
            assertEquals(Models.Providers.ChatGPT, agent.provider());
        }
        var defaults = json.replace("\"provider\":\"ChatGPT\",","").replace("\"model\":\"Astra63\",\"effort\":\"Light\",","");
        assertEquals(Config.parse(json), Config.parse(defaults));
        for (var model : Models.values()) {
            for (var effort : Models.Effort.values()) {
                var config = Config.parse(json.replace("ChatGPT",model.provider().name())
                    .replace("Astra63",model.name()).replace("Light",effort.name()));
                var agent = config.orchestrators().getFirst().agents().getFirst();
                assertEquals(model,agent.model());
                assertEquals(effort,agent.effort());
                assertFalse(agent.model().modelName().isBlank());
            }
        }
        assertThrows(tools.jackson.databind.DatabindException.class, () -> Config.parse(json.replace("Astra63", "unapproved-model")));
        assertThrows(tools.jackson.databind.DatabindException.class, () -> Config.parse(json.replace("Light", "Low")));
        assertThrows(tools.jackson.databind.DatabindException.class, () -> Config.parse(json.replace("\"Astra63\"", "1")));
        assertThrows(tools.jackson.databind.exc.ValueInstantiationException.class, () -> Config.parse(json.replace("ChatGPT", "Local")));
    }

    @Test void scope() {
        var files = new JsonObject().put("README.md","before");
        assertThrows(Blocked.class,() -> Workspace.validate(files,files));
        assertThrows(Blocked.class,() -> Workspace.validate(files,new JsonObject().put("other","bad")));
        Workspace.validate(files,new JsonObject().put("README.md","after"));
        assertTrue(Delivery.githubOrigin("GuicedEE/Example","git@github.com:GuicedEE/Example.git"));
        assertFalse(Delivery.githubOrigin("GuicedEE/Example","https://github.com/Other/Example.git"));
    }

    private Uni<Void> setup(Case scenario) {
        return Commands.git(directory,"init","-b","working")
            .chain(() -> Commands.git(directory,"config","user.name","Factory Test"))
            .chain(() -> Commands.git(directory,"config","user.email","test@example.invalid"))
            .chain(() -> Commands.git(directory,"init","--bare","-b","master","remote.git"))
            .chain(() -> Commands.git(directory,"remote","add","origin",directory.resolve("remote.git").toString()))
            .chain(() -> Commands.io(() -> {
                for (String name : List.of("1.txt","2.txt","unrelated.txt"))
                    Files.writeString(directory.resolve(name),"original");
                Files.writeString(directory.resolve("Verify.java"),"""
                    import java.nio.file.*;
                    class Verify {
                        public static void main(String[] args) throws Exception {
                            System.out.println("verification stdout");
                            System.err.println("verification stderr");
                            if (args.length > 0 || !(Files.readString(Path.of("1.txt")).equals("changed") ||
                                Files.readString(Path.of("2.txt")).equals("changed"))) throw new AssertionError();
                        }
                    }
                    """);
                return true;
            }))
            .chain(() -> Commands.git(directory,"add","1.txt","2.txt","unrelated.txt","Verify.java"))
            .chain(() -> Commands.git(directory,"commit","-m","seed"))
            .chain(() -> Commands.git(directory,"push","origin","HEAD:refs/heads/master"))
            .chain(() -> Commands.io(() -> {
                Files.writeString(directory.resolve("unrelated.txt"),"keep this edit");
                if (scenario == Case.PUSH_REJECTED) {
                    var hook = directory.resolve("remote.git/hooks/pre-receive");
                    Files.writeString(hook,"#!/bin/sh\nexit 1\n");
                    hook.toFile().setExecutable(true);
                }
                return true;
            }))
            .chain(() -> Commands.git(directory,"add","unrelated.txt")).replaceWithVoid();
    }

    private JsonObject item(int n,String revision) {
        var content = new JsonObject().put("id",n).put("number",n).put("title","Fix").put("body","Change text")
            .put("updated_at",revision).put("repository",new JsonObject().put("full_name","Example-Org/DarkFactory"))
            .put("state","open").put("labels",new JsonArray().add(new JsonObject().put("name","dark-factory")));
        return new JsonObject().put("id",n).put("content_type","Issue").put("content",content)
            .put("fields",new JsonArray("[{\"name\":\"Status\",\"value\":{\"name\":{\"raw\":\"Ready\"}}}]"));
    }

    @Test
    void concurrentRunsAndReplay(Vertx vertx, VertxTestContext test) throws Exception {
        exercise(vertx,test,Case.SUCCESS);
    }

    @Test
    void failedTestsBlock(Vertx vertx, VertxTestContext test) throws Exception {
        exercise(vertx,test,Case.TEST_FAILURE);
    }

    @Test
    void rejectedPushBlocks(Vertx vertx, VertxTestContext test) throws Exception {
        exercise(vertx,test,Case.PUSH_REJECTED);
    }

    private void exercise(Vertx vertx, VertxTestContext test, Case scenario) throws Exception {
        Assumptions.assumeTrue(Main.launch != null, "FACTORY_TEST_DB is required for integration tests");
        boolean success = scenario == Case.SUCCESS;
        String template = example().replace("GuicedEE","Example-Org");
        String revision = UUID.randomUUID().toString();
        var server = vertx.createHttpServer();
        var calls = new AtomicInteger();
        var comments = new AtomicInteger();
        var updates = new ConcurrentHashMap<String,String>();
        var pending = new ArrayList<io.vertx.core.http.HttpServerResponse>();
        server.requestHandler(exchange -> exchange.body().onSuccess(body -> {
                try {
                    String path = exchange.path();
                    if (path.startsWith("/orgs/")) assertTrue(path.startsWith("/orgs/Example-Org/projectsV2/13/"),path);
                    if (path.startsWith("/repos/")) assertTrue(path.startsWith("/repos/Example-Org/DarkFactory/issues/"),path);
                    String result;
                    if (path.endsWith("/fields")) result = """
                        [{"id":123,"name":"Status","options":[
                          {"id":"active","name":{"raw":"In Progress"}},
                          {"id":"blocked","name":{"raw":"Blocked"}},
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
                        var foreign = item(4,revision);
                        foreign.getJsonObject("content").getJsonObject("repository").put("full_name","Other/DarkFactory");
                        result = new JsonArray().add(foreign).add(item(3,revision)).add(item(1,revision)).encode();
                    } else if (path.equals("/page2")) result = new JsonArray().add(item(2,revision)).encode();
                    else if (path.endsWith("/blocked_by")) result = path.contains("/3/") ? "[{\"id\":55}]" : "[]";
                    else if (path.equals("/v1/chat/completions")) {
                        calls.incrementAndGet();
                        var payload = new JsonObject(body.toString());
                        assertEquals("gpt-6.3-astra", payload.getString("model"));
                        assertEquals("low", payload.getString("reasoning_effort"));
                        var messages = payload.getJsonArray("messages");
                        var task = new JsonObject(messages.getJsonObject(1).getString("content"));
                        JsonObject answer;
                        if (task.containsKey("candidate")) answer = new JsonObject().put("approved",true);
                        else if (task.containsKey("advice")) {
                            if (task.getJsonArray("advice").size()!=2) throw new AssertionError();
                            answer = new JsonObject().put("files",new JsonObject().put(task.getJsonObject("files").fieldNames().iterator().next(),"changed"));
                        } else {
                            pending.add(exchange.response());
                            answer = new JsonObject().put("advice","test");
                        }
                        var choice = new JsonObject().put("message",new JsonObject().put("content",answer.encode()))
                            .put("finish_reason","stop");
                        result = new JsonObject().put("choices",new JsonArray().add(choice))
                            .put("usage",new JsonObject().put("prompt_tokens",50).put("completion_tokens",10).put("cost_usd",0.0025).put("ai_credits",0.75)).encode();
                        if (answer.containsKey("advice")) {
                            if (pending.size()==(success ? 4 : 2)) for (var response : pending) response.end(result);
                            return;
                        }
                    } else throw new AssertionError(path);
                    exchange.response().end(result);
                } catch (Throwable failure) {
                    exchange.response().setStatusCode(500).end();
                    test.failNow(failure);
                }
            }));
        setup(scenario).chain(() -> Uni.createFrom().completionStage(() -> server.listen(0,"127.0.0.1").toCompletionStage())).chain(started -> {
            String root = "http://127.0.0.1:"+server.actualPort();
            var json = new JsonObject(template);
            json.remove("harness");
            for (var agent : json.getJsonArray("orchestrators").getJsonObject(0).getJsonArray("agents")) {
                ((JsonObject)agent).put("endpoint", root + "/v1/chat/completions").put("keyEnv","FACTORY_FIXTURE_KEY");
            }
            var scope = new JsonObject();
            for (int i=1;i<=3;i++) {
                if (!success && i==2) continue;
                scope.put("Example-Org/DarkFactory#"+i,new JsonArray().add(i+".txt"));
            }
            var command = new JsonArray().add(Path.of(Environment.getSystemPropertyOrEnvironment("java.home"),"bin","java").toString()).add("Verify.java");
            if (scenario==Case.TEST_FAILURE) command.add("fail");
            var plan = new JsonObject().put("command",command).put("timeoutSeconds",20);
            json.getJsonArray("orchestrators").getJsonObject(0).put("mode","RUN").put("updateGitHub",true)
                .put("workspaces",new JsonObject().put("Example-Org/DarkFactory",directory.toString()))
                .put("tests",new JsonObject().put("Example-Org/DarkFactory",plan)).put("files",scope);
            var config = Config.parse(json.encode());

            var rest = IGuiceContext.get(RestClients.class);
            var history = IGuiceContext.get(History.class);
            var pool = history.pool();
            var api = new Api(history,rest,root,null);
            var delivery = new Delivery(history,api,(repo,url) -> Path.of(url).equals(directory.resolve("remote.git")));
            return history.initialize()
                .chain(() -> new Factory(config,api,history,delivery).reconcile()
                    .onFailure().recoverWithUni(error -> success ? Uni.createFrom().failure(error) : Uni.createFrom().voidItem()))
                .chain(() -> new Factory(config,api,history,delivery).reconcile())
                .chain(() -> Uni.createFrom().completionStage(() ->
                    za.co.gedmarc.web.MonitorRouter.snapshot(history).toCompletionStage()))
                .invoke(payload -> {
                    var snapshot = new JsonObject(payload);
                    var events = snapshot.getJsonArray("events");
                    var attempts = snapshot.getJsonArray("calls");
                    assertTrue(events.size() <= 500 && attempts.size() <= 500);
                    assertTrue(events.stream().map(JsonObject.class::cast)
                        .anyMatch(e -> "SCANNED".equals(e.getString("state")) && e.getInteger("items") != null));
                    assertTrue(attempts.stream().map(JsonObject.class::cast)
                        .anyMatch(c -> revision.equals(c.getString("revision")) && Objects.equals(c.getInteger("tokens_in"),50)
                            && Objects.equals(c.getDouble("aic"),0.75)));
                    for (var rows : List.of(events, attempts)) {
                        for (var row : rows) {
                            var fields = ((JsonObject)row).fieldNames();
                            assertTrue(Collections.disjoint(fields,List.of("input","output","stderr","error","detail","usage")));
                        }
                    }
                })
                .chain(() -> Commands.git(directory,"branch","--show-current"))
                .invoke(branch -> assertEquals("working",branch))
                .chain(() -> Commands.git(directory,"diff","--cached","--name-only"))
                .invoke(staged -> assertEquals("unrelated.txt",staged))
                .chain(() -> Commands.git(directory,"--git-dir=remote.git","log","--format=%s","--name-only","master"))
                .invoke(log -> {
                    if (success) {
                        assertTrue(log.contains("Resolve Example-Org/DarkFactory#1\n\n1.txt"),log);
                        assertTrue(log.contains("Resolve Example-Org/DarkFactory#2\n\n2.txt"),log);
                    } else assertFalse(log.contains("Resolve"),log);
                })
                .chain(() -> Uni.createFrom().completionStage(() -> pool.preparedQuery("""
                    SELECT run_id,issue,count(*) FILTER (WHERE kind='MODEL') AS models,
                           count(*) FILTER (WHERE kind='MODEL' AND input->'body'->'messages' IS NOT NULL
                               AND output::jsonb->'choices' IS NOT NULL AND cost_source='REPORTED'
                               AND cost_usd=0.0025 AND usage->>'input'='50') AS priced,
                           bool_and(finished_at IS NOT NULL) AS finished,
                           bool_or(kind='TEST' AND output LIKE '%verification stdout%' AND stderr LIKE '%verification stderr%') AS tested,
                           bool_or(kind='GITHUB') AS github, bool_or(kind='WRITE_FILES') AS edited,
                           bool_or(kind='GIT') AS git, bool_or(kind='EVENT') AS events,
                           bool_or(kind IN ('GIT','TEST') AND state='FAILED' AND result_code<>0) AS failed
                    FROM factory_issue_trace WHERE revision=$1 GROUP BY run_id, issue
                    """).execute(io.vertx.sqlclient.Tuple.of(revision)).toCompletionStage()))
                .invoke(rows -> {
                    assertEquals(success ? 2 : 1,rows.size());
                    rows.forEach(row -> {
                        assertEquals(4L,row.getLong("models"));
                        assertEquals(4L,row.getLong("priced"));
                        for (var field : List.of("finished","tested","github","edited","git","events"))
                            assertTrue(row.getBoolean(field),field);
                        assertEquals(!success,row.getBoolean("failed"));
                    });
                })
                .chain(() -> Uni.createFrom().completionStage(() -> pool.preparedQuery(
                    "select event_id,run_id,organization,state,detail from factory_history where revision=$1 and state in ('VERIFIED','FAILED')")
                    .execute(io.vertx.sqlclient.Tuple.of(revision)).toCompletionStage()))
                .invoke(rows -> {
                    assertEquals(success ? 8 : 4,calls.get());
                    assertEquals(success ? 4 : 2,comments.get());
                    assertEquals(success ? 2 : 1,updates.size());
                    assertTrue(updates.values().stream().allMatch((success ? "review" : "blocked")::equals));
                    assertEquals(success ? 2 : 1,rows.size());
                    rows.forEach(row -> {
                        assertEquals("Example-Org", row.getString("organization"));
                        assertNotNull(row.getUUID("event_id"));
                        assertNotNull(row.getUUID("run_id"));
                        var detail = row.getJsonObject("detail");
                        if (success) assertTrue(detail.getBoolean("verified"));
                        else assertTrue(detail.getString("error").contains(scenario==Case.TEST_FAILURE ?
                                "Test command failed" : "git push exited"),detail.encode());
                    });
                });
        }).subscribe().with(rows -> test.completeNow(),test::failNow);
    }
}
