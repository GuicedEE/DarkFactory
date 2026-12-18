package za.co.gedmarc;

import com.google.inject.Inject;
import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.subscription.UniEmitter;
import io.vertx.core.Vertx;
import io.vertx.core.eventbus.MessageConsumer;
import org.apache.logging.log4j.LogManager;

/** Coalesce local refresh requests while the current batch drains. */
final class Events {
    static final String REFRESH = "darkfactory.refresh";
    private final Factory factory;
    private final Vertx vertx;
    private MessageConsumer<String> consumer;
    private UniEmitter<? super Void> lifecycle;
    private boolean active, pending, closing;

    @Inject Events(Vertx vertx, Factory factory) {
        this.vertx = vertx;
        this.factory = factory;
    }

    Uni<Void> start() {
        return Uni.createFrom().emitter(signal -> {
            lifecycle = signal;
            consumer = vertx.eventBus().localConsumer(REFRESH, message -> trigger());
            trigger();
            Thread.startVirtualThread(() -> {
                var input = new java.util.Scanner(System.in);
                while (input.hasNextLine()) {
                    switch (input.nextLine().trim()) {
                        case "refresh" -> vertx.eventBus().send(REFRESH,"console");
                        case "stop" -> { stop(); return; }
                    }
                }
            });
        });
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
        if (closing) lifecycle.complete(null);
        else if (pending) {
            pending = false;
            trigger();
        }
    }

    private synchronized void stop() {
        closing = true;
        if (!active) lifecycle.complete(null);
    }

    Uni<Void> close() {
        return consumer == null ? Uni.createFrom().voidItem()
            : Uni.createFrom().completionStage(() -> consumer.unregister().toCompletionStage());
    }
}
