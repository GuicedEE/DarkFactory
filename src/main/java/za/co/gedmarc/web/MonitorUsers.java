package za.co.gedmarc.web;

import com.google.inject.Inject;
import com.google.inject.Singleton;
import com.guicedee.client.Environment;
import io.vertx.core.Future;
import io.vertx.core.Vertx;
import io.vertx.core.json.JsonArray;
import io.vertx.core.json.JsonObject;
import io.vertx.ext.auth.User;
import io.vertx.ext.auth.authentication.AuthenticationProvider;
import io.vertx.ext.auth.authentication.Credentials;
import io.vertx.ext.auth.authentication.UsernamePasswordCredentials;
import io.vertx.ext.web.RoutingContext;
import io.vertx.ext.web.sstore.LocalSessionStore;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Base64;
import java.util.Locale;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.ConcurrentHashMap;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.PBEKeySpec;

/** Local monitor accounts. Only the server-side file determines repository access. */
@Singleton
public final class MonitorUsers implements AuthenticationProvider {
    record Access(String username, Set<String> organizations, boolean administrator) {
        static final Access GUEST=new Access("",Set.of(),false);
        boolean owner() { return organizations.contains("*"); }
        String role() { return owner() ? "owner" : username.isEmpty() ? "guest" : "member"; }
    }

    private record Account(Access access, String verifier, String revision) {}
    final LocalSessionStore sessions;
    private final Vertx vertx;
    private final ConcurrentHashMap<String,Long> attempts=new ConcurrentHashMap<>();

    @Inject public MonitorUsers(Vertx vertx) {
        this.vertx=vertx;
        sessions=LocalSessionStore.create(vertx);
    }

    private static Path file() {
        return Path.of(Environment.getSystemPropertyOrEnvironment("FACTORY_USERS_FILE",
            Path.of(System.getProperty("user.home"),".darkfactory","users.json").toString()));
    }

    // Only the account file can grant administration. A wildcard alone grants read access.
    private static boolean isAdministrator(JsonObject entry) {
        return Boolean.TRUE.equals(entry.getValue("administrator"))
            && entry.getJsonArray("organizations",new JsonArray()).contains("*");
    }

    private static Account read(String username) throws Exception {
        var users=new JsonObject(Files.readString(file())).getJsonObject("users");
        var entry=users.getJsonObject(username);
        if (entry==null) throw new SecurityException();
        var organizations=new TreeSet<String>();
        for (Object value : entry.getJsonArray("organizations",new JsonArray())) {
            if (!(value instanceof String org) || !("*".equals(org) || org.matches("[A-Za-z0-9-]+")))
                throw new SecurityException();
            organizations.add(org.toLowerCase(Locale.ROOT));
        }
        String hash=entry.getString("passwordHash");
        if (hash==null || hash.isBlank()) throw new SecurityException();
        var revision=Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-256")
            .digest(entry.encode().getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        return new Account(new Access(username,Set.copyOf(organizations),isAdministrator(entry)),hash,revision);
    }

    Future<JsonArray> accounts(JsonObject change) {
        return vertx.executeBlocking(() -> edit(change),false);
    }

    private synchronized JsonArray edit(JsonObject change) throws Exception {
        var path=file().toAbsolutePath();
        var config=new JsonObject(Files.readString(path));
        var users=config.getJsonObject("users");
        if (change!=null) {
            var name=change.getString("username","");
            if (!name.matches("[A-Za-z0-9_.-]{1,64}")) throw new IllegalArgumentException();
            var existing=users.getJsonObject(name);
            boolean create=change.getBoolean("create",false);
            if (create!=(existing==null)) throw new IllegalArgumentException();
            var entry=create ? new JsonObject() : existing;
            var orgs=new TreeSet<String>(String.CASE_INSENSITIVE_ORDER);
            for (Object raw:change.getJsonArray("organizations")) {
                if ("*".equals(raw) && isAdministrator(entry)) continue;
                if (!(raw instanceof String org) || !org.matches("[A-Za-z0-9-]{1,39}")) throw new IllegalArgumentException();
                orgs.add(org);
            }
            if (isAdministrator(entry)) {
                orgs.clear();
                orgs.add("*");
            }
            entry.put("organizations",new JsonArray(List.copyOf(orgs)));
            var password=change.getString("password","");
            if (create || !password.isEmpty()) {
                if (password.codePointCount(0,password.length())<15 || password.codePointCount(0,password.length())>128)
                    throw new IllegalArgumentException();
                var salt=new byte[16];
                new java.security.SecureRandom().nextBytes(salt);
                var spec=new PBEKeySpec(password.toCharArray(),salt,600000,256);
                try {
                    var hash=SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(spec).getEncoded();
                    entry.put("passwordHash",Base64.getEncoder().encodeToString(salt)+":"+Base64.getEncoder().encodeToString(hash));
                } finally { spec.clearPassword(); }
            }
            users.put(name,entry);
            var tmp=Files.createTempFile(path.getParent(),".accounts-",".tmp");
            Files.writeString(tmp,config.encodePrettily());
            Files.move(tmp,path,java.nio.file.StandardCopyOption.ATOMIC_MOVE,java.nio.file.StandardCopyOption.REPLACE_EXISTING);
        }
        var result=new JsonArray();
        for (var name:users.fieldNames()) {
            var entry=users.getJsonObject(name);
            result.add(new JsonObject().put("username",name).put("organizations",entry.getJsonArray("organizations",new JsonArray()))
                .put("administrator",isAdministrator(entry)).put("enabled",entry.getString("passwordHash")!=null));
        }
        return result;
    }

    // Recheck on every authenticated request. Changing a user's password or grants ends their session.
    void resolve(RoutingContext ctx) {
        String username=ctx.session()==null ? null : ctx.session().get("monitor.username");
        if (username==null) {
            ctx.next();
            return;
        }
        vertx.executeBlocking(() -> read(username),false).onComplete(result -> {
            if (result.succeeded() && result.result().revision().equals(ctx.session().get("monitor.revision"))) {
                ctx.put("monitor.access",result.result().access());
            } else ctx.session().destroy();
            ctx.next();
        });
    }

    @Override public Future<User> authenticate(Credentials credentials) {
        if (!(credentials instanceof UsernamePasswordCredentials login) || login.getUsername()==null
                || !login.getUsername().matches("[A-Za-z0-9_.-]{1,64}")
                || login.getPassword()==null || login.getPassword().isEmpty() || login.getPassword().length()>512)
            return Future.failedFuture("Login refused");
        return vertx.executeBlocking(() -> {
            var account=read(login.getUsername());
            long now=System.currentTimeMillis();
            attempts.compute(login.getUsername(),(key,next) -> {
                if (next!=null && now<next) throw new SecurityException();
                return now+1500;
            });
            var fields=account.verifier().split(":",-1);
            if (fields.length!=2) throw new SecurityException();
            var salt=Base64.getDecoder().decode(fields[0]);
            var expected=Base64.getDecoder().decode(fields[1]);
            if (salt.length!=16 || expected.length!=32) throw new SecurityException();
            var spec=new PBEKeySpec(login.getPassword().toCharArray(),salt,600000,256);
            try {
                byte[] actual=SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(spec).getEncoded();
                if (!MessageDigest.isEqual(expected,actual)) throw new SecurityException();
                return User.create(new JsonObject().put("username",login.getUsername())
                    .put("role",account.access().role()).put("revision",account.revision()));
            } finally {
                spec.clearPassword();
            }
        },false);
    }
}
