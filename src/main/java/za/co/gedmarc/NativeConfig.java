package za.co.gedmarc;

import com.guicedee.nativeimage.*;

public final class NativeConfig implements GuiceNativeConfiguration {
    public void configure(GuiceNativeRegistration metadata) {
        metadata.reflect(Main.class, Main.Launch.class, FactoryModule.class, Application.class, Events.class, History.class,
            Delivery.class, Config.TestPlan.class, Factory.class, RestClients.class, Api.class, Config.class, Config.Agent.class, Config.Rates.class, Config.Orchestrator.class,
            Config.Role.class, Config.Mode.class, Harness.class, Models.class, Models.Providers.class, Models.Effort.class, com.guicedee.vertx.VertXModule.class);
    }
}
