package za.co.gedmarc.execution;

import io.smallrye.mutiny.Uni;
import java.util.ArrayDeque;
import java.util.Queue;

/** FIFO admission shared across teams, without blocking Vert.x threads. */
public final class Slots {
    private final Queue<Runnable> waiting = new ArrayDeque<>();
    private int available;

    public Slots(int available) { this.available = available; }

    public <T> Uni<T> run(Uni<T> job) {
        return Uni.createFrom().<Void>emitter(signal -> {
            synchronized (this) {
                if (available == 0) {
                    waiting.add(() -> signal.complete(null));
                    return;
                }
                available--;
            }
            signal.complete(null);
        }).chain(() -> job.eventually(this::release));
    }

    private void release() {
        Runnable next;
        synchronized (this) {
            next = waiting.poll();
            if (next == null) available++;
        }
        if (next != null) next.run();
    }
}
