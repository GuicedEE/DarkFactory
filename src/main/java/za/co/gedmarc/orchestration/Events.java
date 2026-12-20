package za.co.gedmarc.orchestration;

import com.google.inject.Inject;
import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.subscription.UniEmitter;
import io.smallrye.mutiny.subscription.Cancellable;
import io.vertx.core.Vertx;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.concurrent.TimeUnit;
import com.google.inject.name.Named;
import com.guicedee.vertx.*;
import org.apache.logging.log4j.LogManager;

/** Coalesce local refresh requests while the current batch drains. */
@com.google.inject.Singleton
public final class Events {
    static final String REFRESH = "darkfactory.refresh";
    private final Factory factory;
    private final Vertx vertx;
    private Cancellable console;
    @Inject @Named(REFRESH) VertxEventPublisher<String> refresh;
    private UniEmitter<? super Void> lifecycle;
    private boolean active, pending, closing;

    @Inject Events(Factory factory, Vertx vertx) {
        this.factory = factory;
        this.vertx = vertx;
    }

    public Uni<Void> start() {
        return Uni.createFrom().emitter(signal -> {
            lifecycle = signal;
            trigger();
            listen(new BufferedReader(new InputStreamReader(System.in)));
        });
    }

    private synchronized void listen(BufferedReader input) {
        if (closing) return;
        // A human may leave stdin idle. Keep reads off the event loop and shared worker pool.
        var reader = vertx.createSharedWorkerExecutor("factory-console", 1, Long.MAX_VALUE, TimeUnit.NANOSECONDS);
        console = Uni.createFrom().completionStage(() -> reader.executeBlocking(input::readLine).toCompletionStage())
            .map(line -> line == null ? null : line.trim())
            .repeat().until(java.util.Objects::isNull)
            .onTermination().invoke(reader::close)
            .subscribe().with(command -> {
                if (command.equals("refresh") || command.equals("stop"))
                    LogManager.getLogger(Events.class).info("Console command received: {}",command);
                switch (command) {
                    case "refresh" -> refresh.send("console");
                    case "stop" -> stop();
                }
            }, error -> LogManager.getLogger(Events.class).error("Console input failed", error));
    }

    @VertxEventDefinition(value=REFRESH,options=@VertxEventOptions(localOnly=true))
    public void onRefresh(String source) { trigger(); }

    public synchronized String status() {
        return closing ? "Stopping" : active ? "Running" : "Idle";
    }

    private synchronized void trigger() {
        if (closing) return;
        if (active) { pending = true; return; }
        active = true;
        factory.reconcile().subscribe().with(ignored -> finished(), error -> {
            LogManager.getLogger(Events.class).error("Reconciliation failed ({})",error.getClass().getSimpleName());
            finished();
        });
    }

    private synchronized void finished() {
        active = false;
        if (closing && lifecycle!=null) lifecycle.complete(null);
        else if (pending) {
            pending = false;
            trigger();
        }
    }

    public synchronized void stop() {
        closing = true;
        if (console != null) console.cancel();
        if (!active && lifecycle != null) lifecycle.complete(null);
    }
}
