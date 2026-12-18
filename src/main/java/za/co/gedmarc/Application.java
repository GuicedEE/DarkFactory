package za.co.gedmarc;

import com.google.inject.Inject;
import io.smallrye.mutiny.Uni;
import io.vertx.core.Vertx;
import io.vertx.core.buffer.Buffer;
import io.vertx.core.file.OpenOptions;
import java.util.UUID;

record Application(Vertx vertx, Factory factory, Events events, History history, RestClients rest) {
    @Inject Application {}

    Uni<Void> run(String[] args) {
        return history.initialize().chain(() -> switch (args.length) {
            case 3 -> export(UUID.fromString(args[2]));
            case 2 -> factory.reconcile();
            default -> events.start();
        }).eventually(events::close).eventually(rest::close).eventually(history::close);
    }

    private Uni<Void> export(UUID id) {
        var options = new OpenOptions().setCreateNew(true).setWrite(true).setRead(false);
        return history.patch(id).chain(text -> Uni.createFrom()
            .completionStage(() -> vertx.fileSystem().open(id+".patch",options).toCompletionStage())
            .chain(file -> Uni.createFrom().completionStage(() -> file.write(Buffer.buffer(text),0).toCompletionStage())
                .eventually(() -> Uni.createFrom().completionStage(() -> file.close().toCompletionStage()))));
    }
}
