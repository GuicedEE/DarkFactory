package za.co.gedmarc;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonObject;
import java.io.*;
import java.nio.file.*;
import java.util.*;

record Workspace(Path root, List<String> paths) {
    static Uni<Workspace> open(History.Run run) {
        String key = run.issue().key();
        return Commands.io(() -> new Workspace(
            Path.of(run.team().workspaces().get(key.split("#")[0])).toRealPath(),
            run.team().files().get(key)));
    }

    private Path resolve(String relative) throws IOException {
        if (!paths.contains(relative)) throw new Delivery.Blocked("File outside configured scope");
        Path path = root.resolve(relative);
        for (Path current = path; !current.equals(root); current = current.getParent()) {
            if (Files.isSymbolicLink(current) || (Files.exists(current) && !current.toRealPath().startsWith(root)))
                throw new Delivery.Blocked("Unsafe path "+relative);
        }
        return path;
    }

    JsonObject read() throws IOException {
        var files = new JsonObject();
        for (String relative : paths) {
            Path path = resolve(relative);
            if (Files.notExists(path)) {
                files.putNull(relative);
                continue;
            }
            if (!Files.isRegularFile(path) || Files.size(path)>1_000_000)
                throw new Delivery.Blocked("Unsupported source "+relative);
            String text = Files.readString(path);
            if (text.indexOf(0)>=0) throw new Delivery.Blocked("Binary source "+relative);
            files.put(relative,text);
        }
        return files;
    }

    static void validate(JsonObject originals, JsonObject replacements) {
        if (replacements == null || replacements.isEmpty()) throw new Delivery.Blocked("Empty changes");
        for (var entry : replacements) {
            if (!originals.containsKey(entry.getKey()) || !(entry.getValue() instanceof String after) ||
                after.isBlank() || after.equals(originals.getString(entry.getKey())) || after.indexOf(0)>=0)
                throw new Delivery.Blocked("Invalid or out-of-scope edit");
        }
    }

    JsonObject write(JsonObject before, JsonObject edits) throws IOException {
        validate(before,edits);
        if (!read().equals(before)) throw new Delivery.Blocked("Source changed during review");
        for (var entry : edits) {
            Path path = resolve(entry.getKey());
            Files.createDirectories(path.getParent());
            Files.writeString(path,(String)entry.getValue(), StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS,
                before.getValue(entry.getKey()) == null ? StandardOpenOption.CREATE_NEW : StandardOpenOption.TRUNCATE_EXISTING);
        }
        return before.copy().mergeIn(edits);
    }
}
