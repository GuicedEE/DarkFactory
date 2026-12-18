package za.co.gedmarc;

import com.google.inject.Inject;
import com.guicedee.client.IGuiceContext;
import com.guicedee.client.services.lifecycle.*;
import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.infrastructure.Infrastructure;
import org.apache.logging.log4j.LogManager;
import java.util.List;

public final class Application implements IGuicePostStartup<Application>, IGuicePreDestroy<Application> {
    @Inject Factory factory;
    @Inject Events events;
    @Inject History history;
    @Inject Main.Launch launch;

    @Override public Integer sortOrder() { return 1000; }

    @Override public List<Uni<Boolean>> postLoad() {
        return List.of(history.initialize().replaceWith(true));
    }

    void run() {
        (launch.once() ? factory.reconcile() : events.start())
            .eventually(history::close)
            .subscribe().with(done -> shutdown(false),failure -> {
                LogManager.getLogger(Application.class).error("Factory failed ({})",failure.getClass().getSimpleName());
                shutdown(true);
            });
    }

    @Override public void onDestroy() {
        if (events != null) events.stop();
    }

    private void shutdown(boolean failed) {
        Thread.ofPlatform().daemon(false).name("factory-shutdown").start(() -> {
            try { IGuiceContext.instance().destroy(); }
            finally {
                Infrastructure.getDefaultWorkerPool().shutdownNow();
                if (Infrastructure.getDefaultExecutor() instanceof java.util.concurrent.ExecutorService workers)
                    workers.shutdown();
                if (failed) System.exit(1);
            }
        });
    }
}
