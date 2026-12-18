package za.co.gedmarc;

import com.google.inject.Inject;
import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.subscription.UniEmitter;
import com.google.inject.name.Named;
import com.guicedee.vertx.*;
import org.apache.logging.log4j.LogManager;

/** Coalesce local refresh requests while the current batch drains. */
@com.google.inject.Singleton
public final class Events {
    static final String REFRESH = "darkfactory.refresh";
    private final Factory factory;
    @Inject @Named(REFRESH) VertxEventPublisher<String> refresh;
    private UniEmitter<? super Void> lifecycle;
    private boolean active, pending, closing;

    @Inject Events(Factory factory) {
        this.factory = factory;
    }

    Uni<Void> start() {
        return Uni.createFrom().emitter(signal -> {
            lifecycle = signal;
            trigger();
            Thread.startVirtualThread(() -> {
                var input = new java.util.Scanner(System.in);
                while (input.hasNextLine()) {
                    switch (input.nextLine().trim()) {
                        case "refresh" -> refresh.send("console");
                        case "stop" -> { stop(); return; }
                    }
                }
            });
        });
    }

    @VertxEventDefinition(value=REFRESH,options=@VertxEventOptions(localOnly=true))
    public void onRefresh(String source) { trigger(); }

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
        if (closing) lifecycle.complete(null);
        else if (pending) {
            pending = false;
            trigger();
        }
    }

    synchronized void stop() {
        closing = true;
        if (!active && lifecycle != null) lifecycle.complete(null);
    }
}
