package za.co.gedmarc.web;

import com.google.inject.Singleton;
import com.guicedee.client.Environment;
import io.vertx.core.Future;
import io.vertx.core.Vertx;
import io.vertx.ext.auth.User;
import io.vertx.ext.auth.authentication.AuthenticationProvider;
import io.vertx.ext.auth.authentication.Credentials;
import io.vertx.ext.auth.authentication.UsernamePasswordCredentials;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Base64;
import java.util.concurrent.atomic.AtomicLong;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.PBEKeySpec;

/** One locally provisioned owner. Missing or malformed credentials leave guest access only. */
@Singleton
public final class MonitorOwner implements AuthenticationProvider {
    static final String USERNAME = "gedmarc";
    final io.vertx.ext.web.sstore.LocalSessionStore sessions;

    @com.google.inject.Inject public MonitorOwner(Vertx vertx) {
        sessions=io.vertx.ext.web.sstore.LocalSessionStore.create(vertx);
    }

    private final AtomicLong nextAttempt = new AtomicLong();

    static Path file() {
        return Path.of(Environment.getSystemPropertyOrEnvironment("FACTORY_OWNER_FILE",
            Path.of(System.getProperty("user.home"),".darkfactory","owner.pbkdf2").toString()));
    }

    @Override public Future<User> authenticate(Credentials credentials) {
        long now = System.currentTimeMillis();
        long next = nextAttempt.get();
        if (!(credentials instanceof UsernamePasswordCredentials login) || !USERNAME.equals(login.getUsername())
                || login.getPassword()==null || login.getPassword().isEmpty() || login.getPassword().length()>512
                || now<next || !nextAttempt.compareAndSet(next,now+1500))
            return Future.failedFuture("Login refused");
        return Vertx.currentContext().executeBlocking(() -> {
            var fields = Files.readString(file()).strip().split(":");
            var salt = Base64.getDecoder().decode(fields[0]);
            var expected = Base64.getDecoder().decode(fields[1]);
            if (salt.length!=16 || expected.length!=32) throw new SecurityException();
            var spec = new PBEKeySpec(login.getPassword().toCharArray(),salt,600000,256);
            try {
                byte[] actual = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(spec).getEncoded();
                if (!MessageDigest.isEqual(expected,actual)) throw new SecurityException();
                return User.fromName(USERNAME);
            } finally {
                spec.clearPassword();
            }
        },false);
    }
}
