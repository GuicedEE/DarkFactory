package za.co.gedmarc;

import com.guicedee.client.Environment;
import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonObject;
import java.io.File;
import java.nio.file.Path;
import java.util.*;

public enum Harness
{
    Codex("codex"),
    Freehand("freehand"),
    Claude("claude");

    private final String executableCLI;

    Harness(String executable)
    {
        this.executableCLI = executable;
    }

    public String getExecutableCLI()
    {
        return executableCLI;
    }

    boolean supports(Models.Providers provider) {
        return switch (this) {
            case Codex -> provider == Models.Providers.ChatGPT;
            case Claude -> provider == Models.Providers.Claude;
            case Freehand -> provider != Models.Providers.Local;
        };
    }

    static List<String> launch(boolean windows, List<String> args) {
        if (!windows) return args;
        // WSL inherits ProcessBuilder's checkout and loads the Linux user's CLI path.
        var command = new ArrayList<>(List.of("wsl.exe","--shell-type","login","--"));
        command.addAll(args);
        return List.copyOf(command);
    }

    List<String> command(Config.Agent agent, boolean windows) {
        String model = agent.model().modelName();
        String effort = switch (agent.effort()) {
            case Light -> "low";
            case Medium -> "medium";
            case High -> "high";
        };
        return launch(windows,switch (this) {
            case Codex -> List.of(getExecutableCLI(),"exec","--json","--ephemeral","--sandbox","read-only",
                "--model",model,"-c","model_reasoning_effort="+effort,"-");
            case Claude -> List.of(getExecutableCLI(),"--print","--verbose","--output-format","stream-json","--tools=",
                "--no-session-persistence","--model",model,"--effort",effort);
            case Freehand -> List.of(getExecutableCLI(),"--provider",
                agent.provider()==Models.Providers.Claude ? "anthropic" : "openai-responses",
                "--model",model,"--effort",effort,"--json","-p","-");
        });
    }

    Uni<JsonObject> invoke(Call call, Path root, UUID runId, Config.Agent agent, String prompt) {
        String key = agent.keyEnv()==null ? null : Environment.getSystemPropertyOrEnvironment(agent.keyEnv());
        String variable = agent.provider()==Models.Providers.Claude ? "ANTHROPIC_API_KEY" : "OPENAI_API_KEY";
        Map<String,String> credentials = key == null || key.isBlank() ? Map.of() : Map.of(variable,key);
        return Commands.run(root,command(agent,File.separatorChar=='\\'),1800,false,prompt,credentials,
                "run="+runId+" agent="+agent.name()+" harness="+name())
            .invoke(result -> {
                call.process(result);
                if (key!=null && !key.isBlank()) {
                    call.output = call.output.replace(key,"[redacted]");
                    call.stderr = call.stderr.replace(key,"[redacted]");
                }
            }).map(this::response);
    }

    JsonObject response(Commands.Result result) {
        if (result.exit()!=0) throw new Delivery.Blocked(name()+" exited "+result.exit());
        String answer = null;
        for (var line : result.output().lines().toList()) {
            if (!line.startsWith("{")) continue;
            var event = new JsonObject(line);
            String type = event.getString("type");
            if (this == Codex) {
                if ("turn.failed".equals(type)) throw new Delivery.Blocked("Codex turn failed");
                if ("item.completed".equals(type)) {
                    var item = event.getJsonObject("item");
                    if ("agent_message".equals(item.getString("type"))) answer = item.getString("text");
                }
            } else if ("result".equals(type)) {
                if (this == Claude) {
                    if (event.getBoolean("is_error",false)) throw new Delivery.Blocked("Claude failed");
                    answer = event.getString("result");
                } else {
                    if (!"done".equals(event.getString("status"))) throw new Delivery.Blocked("Freehand did not complete");
                    answer = event.getString("summary");
                }
            }
        }
        if (answer == null) throw new Delivery.Blocked("Missing "+name()+" result");
        return new JsonObject(answer);
    }
}
