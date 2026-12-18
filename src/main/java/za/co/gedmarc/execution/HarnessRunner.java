package za.co.gedmarc.execution;

import za.co.gedmarc.config.Config;
import za.co.gedmarc.config.Harness;
import za.co.gedmarc.config.Models;
import za.co.gedmarc.history.Call;

import com.guicedee.client.Environment;
import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonObject;
import java.io.File;
import java.nio.file.Path;
import java.util.*;

public record HarnessRunner(Harness harness) {
    public static List<String> launch(boolean windows, List<String> args) {
        if (!windows) return args;
        // WSL inherits ProcessBuilder's checkout and loads the Linux user's CLI path.
        var command = new ArrayList<>(List.of("wsl.exe","--shell-type","login","--"));
        command.addAll(args);
        return List.copyOf(command);
    }

    public List<String> command(Config.Agent agent, boolean windows) {
        String model = agent.model().modelName();
        String effort = switch (agent.effort()) {
            case Light -> "low";
            case Medium -> "medium";
            case High -> "high";
        };
        return launch(windows,switch (harness) {
            case Codex -> List.of(harness.getExecutableCLI(),"exec","--json","--ephemeral","--sandbox","read-only",
                "--model",model,"-c","model_reasoning_effort="+effort,"-");
            case Claude -> List.of(harness.getExecutableCLI(),"--print","--verbose","--output-format","stream-json","--tools=",
                "--no-session-persistence","--model",model,"--effort",effort);
            case Freehand -> List.of(harness.getExecutableCLI(),"--provider",
                agent.provider()==Models.Providers.Claude ? "anthropic" : "openai-responses",
                "--model",model,"--effort",effort,"--json","-p","-");
        });
    }

    public Uni<JsonObject> invoke(Call call, Path root, UUID runId, Config.Agent agent, String prompt) {
        String key = agent.keyEnv()==null ? null : Environment.getSystemPropertyOrEnvironment(agent.keyEnv());
        String variable = agent.provider()==Models.Providers.Claude ? "ANTHROPIC_API_KEY" : "OPENAI_API_KEY";
        Map<String,String> credentials = key == null || key.isBlank() ? Map.of() : Map.of(variable,key);
        return Commands.run(root,command(agent,File.separatorChar=='\\'),1800,false,prompt,credentials,
                "run="+runId+" agent="+agent.name()+" harness="+harness.name())
            .invoke(result -> {
                if (key==null || key.isBlank()) result.capture(call);
                else call.capture(result.output().replace(key,"[redacted]"),
                    result.stderr().replace(key,"[redacted]"),result.exit());
            }).map(this::response);
    }

    public JsonObject response(Commands.Result result) {
        if (result.exit()!=0) throw new Blocked(harness.name()+" exited "+result.exit());
        String answer = null;
        for (var line : result.output().lines().toList()) {
            if (!line.startsWith("{")) continue;
            var event = new JsonObject(line);
            String type = event.getString("type");
            if (harness == Harness.Codex) {
                if ("turn.failed".equals(type)) throw new Blocked("Codex turn failed");
                if ("item.completed".equals(type)) {
                    var item = event.getJsonObject("item");
                    if ("agent_message".equals(item.getString("type"))) answer = item.getString("text");
                }
            } else if ("result".equals(type)) {
                if (harness == Harness.Claude) {
                    if (event.getBoolean("is_error",false)) throw new Blocked("Claude failed");
                    answer = event.getString("result");
                } else {
                    if (!"done".equals(event.getString("status"))) throw new Blocked("Freehand did not complete");
                    answer = event.getString("summary");
                }
            }
        }
        if (answer == null) throw new Blocked("Missing "+harness.name()+" result");
        return new JsonObject(answer);
    }
}
