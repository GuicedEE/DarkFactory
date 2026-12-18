package za.co.gedmarc;

import com.guicedee.client.IGuiceContext;
import io.smallrye.mutiny.Uni;
import io.smallrye.mutiny.infrastructure.Infrastructure;
import java.io.*;
import java.nio.file.*;
import org.apache.logging.log4j.LogManager;

public final class Main {
    public static void main(String[] args) {
        System.setProperty("GUICEDEE_DISCOVERY_MODE","spi");
        if (args.length > 1 && !(args.length == 2 && args[1].equals("--once")) &&
            !(args.length == 3 && args[1].equals("--export")))
            throw new IllegalArgumentException("Expected [config.json [--once | --export RUN_UUID]]");
        var path = Path.of(args.length == 0 ? "factory.json" : args[0]);
        Uni.createFrom().item(() -> read(path))
            .runSubscriptionOn(Infrastructure.getDefaultWorkerPool())
            .chain(config -> launch(config,args))
            .subscribe().with(done -> shutdown(false),error -> {
                LogManager.getLogger(Main.class).error("Factory failed ({})",error.getClass().getSimpleName());
                shutdown(true);
            });
    }

    private static Config read(Path path) {
        try { return Config.parse(Files.readString(path)); }
        catch (IOException failure) { throw new UncheckedIOException(failure); }
    }

    private static Uni<Void> launch(Config config, String[] args) {
        IGuiceContext.registerModule(new FactoryModule(config));
        var context = IGuiceContext.instance();
        var injector = context.inject();
        return Uni.createFrom().completionStage(() -> context.getLoadingFinished().toCompletionStage())
            .chain(() -> injector.getInstance(Application.class).run(args));
    }

    private static void shutdown(boolean failed) {
        // GuicedEE destruction owns the event loops and must run outside them.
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
