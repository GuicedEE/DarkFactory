package za.co.gedmarc;

import za.co.gedmarc.client.Api;
import za.co.gedmarc.client.RestClients;
import za.co.gedmarc.config.Config;
import za.co.gedmarc.config.Harness;
import za.co.gedmarc.config.Models;
import za.co.gedmarc.delivery.Delivery;
import za.co.gedmarc.history.History;
import za.co.gedmarc.orchestration.Events;
import za.co.gedmarc.orchestration.Factory;
import za.co.gedmarc.web.*;

import com.guicedee.nativeimage.*;

public final class NativeConfig implements GuiceNativeConfiguration {
    public void configure(GuiceNativeRegistration metadata) {
        metadata.reflect(MonitorApplication.class,MonitorBoot.class,MonitorPage.class,MonitorResources.class);
        metadata.reflect(Main.class, Main.Launch.class, FactoryModule.class, Application.class, Events.class, History.class,
            Delivery.class, Config.TestPlan.class, Factory.class, RestClients.class, Api.class, Config.class, Config.Agent.class, Config.Rates.class, Config.Orchestrator.class,
            Config.Role.class, Config.Mode.class, Harness.class, Models.class, Models.Providers.class, Models.Effort.class, com.guicedee.vertx.VertXModule.class);
    }
}
