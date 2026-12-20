package za.co.gedmarc.orchestration;

import com.google.inject.Inject;
import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.subscription.UniEmitter;
import io.smallrye.mutiny.subscription.Cancellable;
import io.vertx.core.Vertx;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.concurrent.TimeUnit;
import java.util.Set;
import java.util.HashSet;
import java.util.Map;
import java.util.HashMap;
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
    private final Set<String> queued = new HashSet<>();
    private final Map<String,Integer> intervals = new HashMap<>();
    private final Map<String,Long> timers = new HashMap<>();
    private final Map<String,Long> due = new HashMap<>();
    private Set<String> batch = Set.of();

    public Uni<Void> restorePolling() {
        return factory.plans.load().invoke(boards -> {
            for (var board:boards) if (board.enabled() && board.polling())
                interval(board.team().organization(),board.team().project(),board.minutes(),true);
        }).replaceWithVoid();
    }

    public Uni<Void> control(String org,int project,boolean start) {
        return factory.selection(org,project,start,start).invoke(minutes -> {
            synchronized (this) {
                if (start) {
                    interval(org,project,minutes,true);
                    startBoard(org,project);
                } else stopBoard(org,project);
            }
        }).replaceWithVoid();
    }

    public void updateInterval(String org,int project,int minutes) {
        interval(org,project,minutes,false);
    }

    private synchronized void interval(String org,int project,int minutes,boolean register) {
        String key=Factory.key(org,project);
        if (closing || (!register && !intervals.containsKey(key))) return;
        if (Integer.valueOf(minutes).equals(intervals.put(key,minutes))) return;
        cancel(key);
        if (!queued.contains(key) && !(active && (batch.isEmpty() || batch.contains(key)))) schedule(key);
    }

    private void cancel(String key) {
        Long timer=timers.remove(key);
        if (timer!=null) vertx.cancelTimer(timer);
        due.remove(key);
    }

    private void schedule(String key) {
        long delay=TimeUnit.MINUTES.toMillis(intervals.get(key));
        due.put(key,System.currentTimeMillis()+delay);
        timers.put(key,vertx.setTimer(delay,id -> poll(key,id)));
    }

    private synchronized void poll(String key,long id) {
        if (closing || !timers.remove(key,id)) return;
        due.remove(key);
        queued.add(key);
        drain();
    }

    public synchronized Map<String,Long> nextPolls() { return Map.copyOf(due); }

    // A delivery is a wake-up only. Re-read the board and all eligibility checks through reconcile.
    public synchronized Uni<Void> webhook(String org,String node,String issue) {
        if (closing || intervals.isEmpty()) return Uni.createFrom().voidItem();
        return factory.webhookTargets(org,node,issue,Set.copyOf(intervals.keySet())).invoke(keys -> {
            synchronized (this) {
                if (closing) return;
                for (String key:keys) if (intervals.containsKey(key)) {
                    cancel(key);
                    queued.add(key);
                }
                drain();
            }
        }).replaceWithVoid();
    }

    public synchronized void startBoard(String organization,int project) {
        if (closing) throw new IllegalStateException("Factory is stopping");
        queued.add(Factory.key(organization,project));
        drain();
    }

    public synchronized void stopBoard(String organization,int project) {
        String key=Factory.key(organization,project);
        queued.remove(key);
        intervals.remove(key);
        cancel(key);
    }

    public synchronized Set<String> queuedBoards() { return Set.copyOf(queued); }

    @Inject public Events(Factory factory, Vertx vertx) {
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
        pending=true;
        drain();
    }

    private void drain() {
        if (closing || active || (!pending && queued.isEmpty())) return;
        Set<String> targets=pending ? Set.of() : Set.copyOf(queued);
        batch=targets;
        for (String key:intervals.keySet()) if (targets.isEmpty() || targets.contains(key)) cancel(key);
        pending=false;
        queued.clear();
        active = true;
        factory.reconcile(targets).subscribe().with(ignored -> finished(), error -> {
            LogManager.getLogger(Events.class).error("Reconciliation failed ({})",error.getClass().getSimpleName());
            finished();
        });
    }

    private synchronized void finished() {
        active = false;
        if (closing && lifecycle!=null) lifecycle.complete(null);
        else if (!closing) {
            // Rearm after success or failure, never while the previous batch still owns the board.
            for (String key:intervals.keySet())
                if ((batch.isEmpty() || batch.contains(key)) && !queued.contains(key)) schedule(key);
            drain();
        }
    }

    public synchronized void stop() {
        closing = true;
        intervals.keySet().forEach(this::cancel);
        intervals.clear();
        queued.clear();
        if (console != null) console.cancel();
        if (!active && lifecycle != null) lifecycle.complete(null);
    }
}
