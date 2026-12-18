package za.co.gedmarc;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonObject;
import java.io.*;
import java.nio.file.*;
import java.security.*;
import java.util.HexFormat;

final class Workspace {
    static Uni<JsonObject> sources(History.Run run) {
        return Uni.createFrom().item(() -> {
            String key = run.issue().key();
            try {
                Path root = Path.of(run.team().workspaces().get(key.split("#")[0])).toRealPath();
                var files = new JsonObject();
                for (String relative : run.team().files().get(key)) {
                    Path path = root.resolve(relative).toRealPath();
                    if (!path.startsWith(root) || !Files.isRegularFile(path) || Files.size(path)>1_000_000)
                        throw new IOException("Invalid source");
                    String text = Files.readString(path);
                    if (text.indexOf(0)>=0) throw new IOException("Binary source");
                    files.put(relative,text);
                }
                var digest = MessageDigest.getInstance("SHA-256").digest(files.toBuffer().getBytes());
                return new JsonObject().put("base",HexFormat.of().formatHex(digest)).put("files",files);
            } catch (IOException | GeneralSecurityException e) {
                throw new IllegalStateException("Workspace read failed",e);
            }
        }).runSubscriptionOn(io.smallrye.mutiny.infrastructure.Infrastructure.getDefaultWorkerPool());
    }
}
