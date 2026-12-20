package za.co.gedmarc.web;

import com.google.inject.Inject;
import com.google.inject.Singleton;
import com.guicedee.client.Environment;
import io.vertx.core.json.JsonObject;
import io.vertx.ext.web.Router;
import io.vertx.ext.web.RoutingContext;
import io.vertx.ext.web.handler.BodyHandler;
import org.apache.logging.log4j.LogManager;
import za.co.gedmarc.orchestration.Events;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.LinkedHashSet;
import java.util.Set;

/** Shared organization hook. Only authenticated hints can request a normal board scan. */
@Singleton
public final class GithubWebhook {
    private final Events events;
    private final byte[] key;
    private final Set<String> deliveries=new LinkedHashSet<>();
    private volatile long lastDelivery;

    @Inject public GithubWebhook(Events events) throws java.io.IOException {
        this.events=events;
        String file=Environment.getSystemPropertyOrEnvironment("FACTORY_WEBHOOK_SECRET_FILE","");
        key=(file.isBlank() ? "" : Files.readString(Path.of(file)).strip()).getBytes(StandardCharsets.UTF_8);
        if (!file.isBlank() && key.length<32) throw new IllegalArgumentException("Webhook signing key is too short");
    }

    boolean enabled() { return key.length>=32; }
    long lastDelivery() { return lastDelivery; }

    public void install(Router router) {
        if (enabled()) router.post("/api/github/webhook").order(-6)
            .handler(BodyHandler.create().setHandleFileUploads(false).setBodyLimit(2*1024*1024))
            .handler(this::receive);
    }

    // This client accepts only original signed GitHub deliveries. No remote commands,
    // credentials for dashboard accounts, or workspace data cross the inbox boundary.
    public void connect(io.vertx.core.Vertx vertx,za.co.gedmarc.orchestration.Factory factory) {
        String path=Environment.getSystemPropertyOrEnvironment("FACTORY_WEBHOOK_INBOX_KEY_FILE","");
        if (!enabled() || path.isBlank()) return;
        try {
            var token=Files.readString(Path.of(path)).strip();
            if(token.length()<48) throw new IllegalArgumentException("Invalid webhook inbox key");
            var client=io.vertx.ext.web.client.WebClient.create(vertx);
            var address=io.vertx.core.net.SocketAddress.inetSocketAddress(443,
                Environment.getSystemPropertyOrEnvironment("FACTORY_WEBHOOK_INBOX_HOST","factory.guiced.net"));
            class Subscription {
                void next() {
                    var counts=factory.activity(false).put("state",events.status());
                    client.request(io.vertx.core.http.HttpMethod.POST,address,443,"factory.guiced.net","/api/github/inbox")
                        .ssl(true).followRedirects(false).timeout(25000).putHeader("Authorization","Bearer "+token)
                        .sendJsonObject(counts).onComplete(result -> {
                            boolean success=false;
                            try {
                                if (result.succeeded()) {
                                    var reply=result.result();
                                    if (reply.statusCode()==204) success=true;
                                    if (reply.statusCode()==200) {
                                        var m=reply.bodyAsJsonObject();
                                        int status=accept(io.vertx.core.buffer.Buffer.buffer(java.util.Base64.getDecoder().decode(m.getString("Body"))),
                                            m.getString("Signature"),m.getString("Delivery"),m.getString("Event"));
                                        success=status==202 || status==204;
                                    }
                                }
                            } catch (RuntimeException invalid) { success=false; }
                            if (!success) LogManager.getLogger(GithubWebhook.class).warn("Webhook inbox unavailable or delivery rejected");
                            vertx.setTimer(success?100:15000,id->next());
                        });
                }
            }
            new Subscription().next();
        } catch(java.io.IOException e) { throw new IllegalStateException("Webhook inbox key unavailable",e); }
    }

    private boolean signed(byte[] payload,String signature) {
        if (signature==null || !signature.matches("sha256=[0-9a-f]{64}")) return false;
        try {
            var mac=Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key,"HmacSHA256"));
            return MessageDigest.isEqual(mac.doFinal(payload),HexFormat.of().parseHex(signature,7,signature.length()));
        } catch (java.security.GeneralSecurityException ex) { throw new IllegalStateException(ex); }
    }

    private synchronized boolean first(String delivery) {
        if (!deliveries.add(delivery)) return false;
        if (deliveries.size()>4096) deliveries.remove(deliveries.iterator().next());
        return true;
    }

    private void receive(RoutingContext ctx) {
        var request=ctx.request();
        int status=accept(ctx.body().buffer(),request.getHeader("X-Hub-Signature-256"),
            request.getHeader("X-GitHub-Delivery"),request.getHeader("X-GitHub-Event"));
        ctx.response().setStatusCode(status).end();
    }

    private int accept(io.vertx.core.buffer.Buffer raw,String signature,String delivery,String event) {
        if (raw==null || !signed(raw.getBytes(),signature)) return 401;
        if (delivery==null || !delivery.matches("[a-zA-Z0-9-]{1,100}") || event==null) return 400;
        lastDelivery=System.currentTimeMillis();
        if (event.equals("ping")) return 204;
        String org,node=null,issue=null;
        try {
            var data=new JsonObject(raw);
            org=data.getJsonObject("organization",new JsonObject()).getString("login","");
            if (event.equals("projects_v2_item")) {
                node=data.getJsonObject("projects_v2_item").getString("project_node_id","");
                if (node.isBlank()) throw new IllegalArgumentException();
            } else if (event.equals("issues") || event.equals("issue_dependencies")) {
                var repo=data.getJsonObject("repository").getString("full_name");
                int number=data.getJsonObject("issue").getInteger("number");
                if (repo==null || number<1) throw new IllegalArgumentException();
                issue=repo+"#"+number;
            } else return 204;
            if (org.isBlank()) throw new IllegalArgumentException();
        } catch (RuntimeException invalid) { return 400; }
        if (!first(delivery)) return 204;
        events.webhook(org,node,issue).subscribe().with(done -> {},failure ->
            LogManager.getLogger(GithubWebhook.class).warn("Webhook lookup failed, fallback polling remains active"));
        return 202;
    }
}
