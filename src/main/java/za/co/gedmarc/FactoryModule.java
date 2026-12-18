package za.co.gedmarc;

import com.google.inject.*;
import com.guicedee.client.services.lifecycle.IGuiceModule;
import io.vertx.core.Vertx;
import io.vertx.core.http.HttpClient;
import io.vertx.pgclient.PgBuilder;
import io.vertx.sqlclient.Pool;

/** All production dependencies use the GuicedEE injector and its managed Vert.x runtime. */
public final class FactoryModule extends AbstractModule implements IGuiceModule<FactoryModule> {
    private final Config config;

    FactoryModule(Config config) { this.config = config; }

    @Override protected void configure() {
        bind(Config.class).toInstance(config);
        bind(Factory.class).in(Singleton.class);
        bind(History.class).in(Singleton.class);
        bind(Events.class).in(Singleton.class);
        bind(RestClients.class).in(Singleton.class);
        bind(Application.class).in(Singleton.class);
    }

    @Provides @Singleton
    Pool database(Vertx vertx, Config settings) {
        return PgBuilder.pool().using(vertx).connectingTo(Config.env(settings.databaseEnv())).build();
    }

    @Provides @Singleton
    HttpClient http(Vertx vertx) { return vertx.createHttpClient(); }

    @Provides @Singleton
    Api api(RestClients rest, Config settings) {
        return new Api(rest,"https://api.github.com",System.getenv(settings.githubTokenEnv()));
    }
}
