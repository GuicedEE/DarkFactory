package za.co.gedmarc;

import za.co.gedmarc.history.History;
import za.co.gedmarc.orchestration.Events;
import za.co.gedmarc.orchestration.Factory;

import com.google.inject.Inject;
import com.guicedee.client.IGuiceContext;
import com.guicedee.client.services.lifecycle.*;
import io.smallrye.mutiny.Uni;
import java.util.concurrent.ForkJoinPool;
import java.util.concurrent.atomic.AtomicReference;
import org.apache.logging.log4j.LogManager;
import java.util.List;

public final class Application implements IGuicePostStartup<Application>, IGuicePreDestroy<Application> {
    // GuicedEE loads pre-destroy providers without injection, including during startup rollback.
    private static final AtomicReference<Application> running = new AtomicReference<>();

    @Inject Factory factory;
    @Inject Events events;
    @Inject History history;
    @Inject Main.Launch launch;
    @Inject za.co.gedmarc.web.GithubWebhook webhook;
    @Inject io.vertx.core.Vertx vertx;

    @Override public Integer sortOrder() { return 1000; }

    @Override public List<Uni<Boolean>> postLoad() {
        running.set(this);
        return List.of(history.initialize().chain(() -> launch.once() ? Uni.createFrom().voidItem()
            : events.restorePolling().invoke(() -> {
                webhook.connect(vertx,factory);
                new za.co.gedmarc.orchestration.SiteBoards(factory,events,history,
                    Boolean.parseBoolean(com.guicedee.client.Environment.getSystemPropertyOrEnvironment("FACTORY_GITHUB_HISTORY","false")))
                    .connect(vertx);
            })).replaceWith(true));
    }

    void run() {
        (launch.once() ? factory.reconcile() : events.start())
            .onFailure().invoke(failure -> LogManager.getLogger(Application.class)
                .error("Factory failed ({})",failure.getClass().getSimpleName()))
            // GuicedEE closes Vert.x during destruction. Signal it off the event loop.
            .emitOn(ForkJoinPool.commonPool())
            .subscribe().with(done -> IGuiceContext.instance().destroy(),
                              failure -> IGuiceContext.instance().destroy());
    }

    @Override public void onDestroy() {
        Application app = running.getAndSet(null);
        if (app == null) return;
        app.events.stop();
        app.history.close().subscribe().with(
            done -> LogManager.getLogger(Application.class).info("Factory history closed"),
            error -> LogManager.getLogger(Application.class).error("Factory history close failed", error));
    }
}
