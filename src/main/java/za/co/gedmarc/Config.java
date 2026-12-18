package za.co.gedmarc;

import java.net.URI;
import java.util.*;
import tools.jackson.databind.json.JsonMapper;

record Config(String databaseEnv, String githubTokenEnv, int maxIssues,
              int maxAgents, List<Orchestrator> orchestrators) {
    enum Mode { MONITOR, RUN }
    enum Role { ADVISOR, IMPLEMENTER, REVIEWER }
    record Agent(String name, Role role, Models.Providers provider, String endpoint, String keyEnv,
                 String model, Models.Effort effort, String instructions) {
        Agent {
            required(name, model, instructions);
            Objects.requireNonNull(role);
            if (provider == null) provider = Models.Providers.ChatGPT;
            if (provider != Models.Providers.Local) required(keyEnv);
            if (endpoint == null) endpoint = switch (provider) {
                case ChatGPT -> RestClients.OPENAI + "/chat/completions";
                case Claude -> RestClients.ANTHROPIC + "/messages";
                case Local -> RestClients.LOCAL + "/v1/chat/completions";
            };
            URI uri = URI.create(endpoint);
            if (uri.getHost() == null || uri.getUserInfo() != null ||
                !("https".equals(uri.getScheme()) || ("http".equals(uri.getScheme()) &&
                    Set.of("localhost","127.0.0.1","[::1]").contains(uri.getHost()))))
                throw new IllegalArgumentException("Expected HTTPS or loopback model endpoint");
        }
    }
    record Orchestrator(String name, int project, Mode mode, String label, int concurrency,
                        boolean updateGitHub, Map<String,String> workspaces,
                        List<Agent> agents, Map<String,List<String>> files) {
        Orchestrator {
            required(name, label);
            Objects.requireNonNull(mode);
            if (project < 1 || concurrency < 1) throw new IllegalArgumentException("Invalid project or concurrency");
            agents = List.copyOf(agents);
            workspaces = Map.copyOf(workspaces);
            files = Map.copyOf(files);
            if (agents.stream().map(Agent::name).distinct().count() != agents.size() ||
                agents.stream().filter(a -> a.role == Role.IMPLEMENTER).count() != 1 ||
                agents.stream().noneMatch(a -> a.role == Role.REVIEWER))
                throw new IllegalArgumentException("Use unique agents, one implementer and at least one reviewer");
            var roots = workspaces;
            files.forEach((key, paths) -> {
                if (!key.matches("GuicedEE/[\\w.-]+#[1-9][0-9]*") || paths.isEmpty() || paths.size()>30)
                    throw new IllegalArgumentException("Invalid issue scope");
                required(roots.get(key.split("#")[0]));
                for (String path : paths)
                    if (!path.matches("[a-zA-Z0-9_][a-zA-Z0-9_./-]*") || path.contains("..") ||
                        path.contains("/.") || path.contains("//") || path.endsWith("/"))
                        throw new IllegalArgumentException("Invalid source path");
            });
        }
    }
    Config {
        required(databaseEnv, githubTokenEnv);
        orchestrators = List.copyOf(orchestrators);
        if (maxIssues < 1 || maxAgents < 1 || orchestrators.isEmpty() ||
            orchestrators.stream().map(Orchestrator::name).distinct().count()!=orchestrators.size() ||
            orchestrators.stream().map(Orchestrator::project).distinct().count()!=orchestrators.size())
            throw new IllegalArgumentException("Check limits and unique project assignments");
    }
    static Config parse(String json) {
        return JsonMapper.builder().enable(tools.jackson.databind.DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
            .build().readValue(json, Config.class);
    }
    static String env(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) throw new IllegalArgumentException("Missing environment variable " + name);
        return value;
    }
    private static void required(String... values) {
        for (String value : values)
            if (value == null || value.isBlank()) throw new IllegalArgumentException("Missing configuration value");
    }
}
