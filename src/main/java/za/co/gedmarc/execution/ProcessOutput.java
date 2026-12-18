package za.co.gedmarc.execution;

import io.vertx.core.json.JsonObject;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.Collection;
import java.util.regex.Pattern;

/** Drain each pipe independently. Parsing receives the original output, including Git's NUL separators. */
public final class ProcessOutput {
    private static final Logger log = LogManager.getLogger(ProcessOutput.class);
    private static final Pattern SECRET = Pattern.compile(
        "(?i)(https?://)[^/\\s@]+@|(?:bearer|basic)\\s+\\S+|(?:[\\w.-]*(?:token|password|secret|api[_-]?key))[\"']?\\s*[:=]\\s*\\S+|(?:gh[pousr]_|github_pat_|sk-)[\\w-]+");
    private static final int TAIL = 65536;
    private static final int MAX_RESPONSE = 8 * 1024 * 1024;

    static String read(InputStream stream, String tag, boolean stderr, String prompt,
                       Collection<String> credentials) throws IOException {
        boolean response = prompt != null && !stderr;
        var output = new StringBuilder();
        var line = new StringBuilder();
        try (var reader = new InputStreamReader(stream, StandardCharsets.UTF_8)) {
            char[] buffer = new char[4096];
            for (int count; (count = reader.read(buffer)) != -1;) {
                output.append(buffer,0,count);
                if (response && output.length() > MAX_RESPONSE) throw new IOException("Harness output too large");
                if (!response && output.length() > TAIL * 2) output.delete(0,output.length()-TAIL);
                for (int i=0; i<count; i++) {
                    char ch = buffer[i];
                    if (ch == '\n' || ch == '\r') {
                        emit(tag,stderr,prompt,credentials,line);
                        line.setLength(0);
                    } else if (line.length() < 8192) line.append(ch);
                }
            }
            emit(tag,stderr,prompt,credentials,line);
        }
        return response ? output.toString() : output.substring(Math.max(0,output.length()-TAIL));
    }

    private static void emit(String tag, boolean stderr, String prompt, Collection<String> credentials, StringBuilder line) {
        if (line.isEmpty()) return;
        String text = line.toString();
        if (prompt != null && !stderr) text = event(text);
        else if (prompt != null && prompt.contains(text.strip())) text = "[prompt omitted]";
        else text = redact(text,credentials);
        if (stderr) log.warn("{} stderr | {}",tag,text);
        else log.info("{} stdout | {}",tag,text);
    }

    public static String redact(String text, Collection<String> credentials) {
        for (String value : credentials) if (!value.isEmpty()) text = text.replace(value,"[redacted]");
        return SECRET.matcher(text).replaceAll("[redacted]").replaceAll("\\p{Cntrl}", " ");
    }

    public static String event(String text) {
        // Agent events can contain entire files, tool inputs or the original prompt.
        try {
            var json = new JsonObject(text);
            String type = json.getString("type");
            if (type != null && type.matches("[a-z_.-]{1,64}")) {
                var item = json.getJsonObject("item");
                String kind = item == null ? null : item.getString("type");
                return kind != null && kind.matches("[a-z_.-]{1,64}") ? type+" "+kind : type;
            }
        } catch (RuntimeException ignored) {
            // A partial line is not a complete JSON message.
        }
        return "harness response received";
    }
}
