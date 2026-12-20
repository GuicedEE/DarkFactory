package za.co.gedmarc;

import za.co.gedmarc.client.Api;
import za.co.gedmarc.client.RestClients;
import za.co.gedmarc.config.Config;
import za.co.gedmarc.delivery.Delivery;
import za.co.gedmarc.history.History;
import za.co.gedmarc.orchestration.Events;
import za.co.gedmarc.orchestration.Factory;
import za.co.gedmarc.web.*;

import com.google.inject.*;
import com.google.inject.name.Named;
import com.guicedee.client.Environment;
import com.guicedee.client.services.IGuiceDiscovery;
import com.guicedee.client.services.lifecycle.IGuiceModule;
import com.guicedee.persistence.implementations.postgres.PostgresConnectionBaseInfo;
import io.vertx.sqlclient.SqlClient;
import java.util.*;

public final class FactoryModule extends AbstractModule
        implements IGuiceModule<FactoryModule>, IGuiceDiscovery<FactoryModule> {
    @Override public Collection<Class<?>> classes() {
        return List.of(RestClients.class,Events.class,MonitorLogin.class,MonitorApplication.class,MonitorBoot.class,MonitorPage.class);
    }

    @Override protected void configure() {
        bind(Main.Launch.class).toInstance(Main.launch);
        bind(Config.class).toInstance(Main.launch.config());
        bind(Delivery.class).in(Singleton.class);
        bind(Factory.class).in(Singleton.class);
        bind(History.class).in(Singleton.class);
        bind(RestClients.class).in(Singleton.class);
        bind(Application.class).in(Singleton.class);
    }

    @Provides @Singleton @Named("factory-history")
    SqlClient database(Config settings) {
        var postgres = new PostgresConnectionBaseInfo();
        postgres.setPersistenceUnitName("factory-history");
        String url = Environment.getSystemPropertyOrEnvironment(settings.databaseEnv());
        if (url == null || url.isBlank())
            throw new IllegalArgumentException("Missing database URL setting " + settings.databaseEnv());
        postgres.setUrl(url);
        return Objects.requireNonNull(postgres.toPooledDatasource(),"PostgreSQL datasource unavailable");
    }

    @Provides @Singleton
    Api api(RestClients rest, Config settings, History history) {
        return new Api(history,rest,"https://api.github.com",Environment.getSystemPropertyOrEnvironment(settings.githubTokenEnv()));
    }
}
