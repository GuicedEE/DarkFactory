package za.co.gedmarc.config;

import java.net.URI;
import java.math.BigDecimal;
import java.util.*;
import tools.jackson.databind.json.JsonMapper;

public record Config(String databaseEnv, String githubTokenEnv, Harness harness, int maxIssues,
              int maxAgents, List<Orchestrator> orchestrators) {
    public static final String OPENAI = "https://api.openai.com/v1";
    public static final String ANTHROPIC = "https://api.anthropic.com/v1";
    public static final String LOCAL = "http://localhost:8080";

    public enum Mode { MONITOR, RUN }
    public enum Role { ADVISOR, IMPLEMENTER, REVIEWER }
    public record Rates(BigDecimal input, BigDecimal cached, BigDecimal cacheWrite, BigDecimal output) {
        public Rates {
            if (input == null || output == null || input.signum()<0 || output.signum()<0 ||
                (cached != null && cached.signum()<0) || (cacheWrite != null && cacheWrite.signum()<0))
                throw new IllegalArgumentException("Expected nonnegative USD rates per million tokens");
        }
    }
    public record Agent(String name, Role role, Harness harness, Models.Providers provider, String endpoint, String keyEnv,
                 Models model, Models.Effort effort, String instructions, Rates usdPerMillion) {
        public Agent {
            required(name, instructions);
            if (model == null) model = Models.Astra63;
            if (effort == null) effort = Models.Effort.Light;
            Objects.requireNonNull(role);
            if (provider == null) provider = model.provider();
            if (provider != model.provider())
                throw new IllegalArgumentException("Model " + model + " requires provider " + model.provider());
            if (endpoint == null) endpoint = switch (provider) {
                case ChatGPT -> Config.OPENAI + "/chat/completions";
                case Claude -> Config.ANTHROPIC + "/messages";
                case Local -> Config.LOCAL + "/v1/chat/completions";
            };
            URI uri = URI.create(endpoint);
            if (uri.getHost() == null || uri.getUserInfo() != null ||
                !("https".equals(uri.getScheme()) || ("http".equals(uri.getScheme()) &&
                    Set.of("localhost","127.0.0.1","[::1]").contains(uri.getHost()))))
                throw new IllegalArgumentException("Expected HTTPS or loopback model endpoint");
        }
    }
    public record TestPlan(List<String> command, int timeoutSeconds) {
        public TestPlan {
            command = List.copyOf(command);
            if (command.isEmpty() || timeoutSeconds < 1 || timeoutSeconds > 86400)
                throw new IllegalArgumentException("Configure a test command and timeout");
            required(command.getFirst());
        }
    }
    public record Orchestrator(String name, String organization, int project, Mode mode, Harness harness, String label, int concurrency,
                        boolean updateGitHub, Map<String,String> workspaces, Map<String,TestPlan> tests,
                        List<Agent> agents, Map<String,List<String>> files) {
        public Orchestrator {
            required(name, organization, label);
            if (!organization.matches("[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*") || organization.length()>39)
                throw new IllegalArgumentException("Invalid GitHub organization");
            Objects.requireNonNull(mode);
            if (project < 1 || concurrency < 1) throw new IllegalArgumentException("Invalid project or concurrency");
            agents = List.copyOf(agents);
            workspaces = Map.copyOf(workspaces);
            tests = tests == null ? Map.of() : Map.copyOf(tests);
            for (var repositories : List.of(workspaces.keySet(), tests.keySet()))
                for (String repository : repositories)
                    if (!repository.startsWith(organization+"/") || !validRepository(organization,repository))
                        throw new IllegalArgumentException("Expected a repository under " + organization);
            if (mode == Mode.RUN && (!updateGitHub || files.isEmpty()))
                throw new IllegalArgumentException("RUN requires GitHub updates and scoped issues");
            files = Map.copyOf(files);
            if (agents.stream().map(Agent::name).distinct().count() != agents.size() ||
                agents.stream().filter(a -> a.role == Role.IMPLEMENTER).count() != 1 ||
                agents.stream().noneMatch(a -> a.role == Role.REVIEWER))
                throw new IllegalArgumentException("Use unique agents, one implementer and at least one reviewer");
            var roots = workspaces;
            var checks = tests;
            files.forEach((key, paths) -> {
                if (!key.matches("[^#]+#[1-9][0-9]*") || paths.isEmpty() || paths.size()>30)
                    throw new IllegalArgumentException("Invalid issue scope");
                String repository = key.split("#")[0];
                required(roots.get(repository));
                if (mode == Mode.RUN && !checks.containsKey(repository))
                    throw new IllegalArgumentException("Missing test plan for " + repository);
                for (String path : paths)
                    if (!path.matches("[a-zA-Z0-9_][a-zA-Z0-9_./-]*") || path.contains("..") ||
                        path.toLowerCase(Locale.ROOT).matches("(.*/)?factory[.](credentials[.]txt|webhook[.]secret)") ||
                        path.contains("/.") || path.contains("//") || path.endsWith("/") ||
                        path.toLowerCase(Locale.ROOT).matches(".*(\\.(pem|key|p12|pfx|jks|keystore)|/id_rsa|^id_rsa|credentials\\.json)$"))
                        throw new IllegalArgumentException("Invalid source path");
            });
        }

        private static boolean validRepository(String owner, String repository) {
            return repository != null && repository.regionMatches(true,0,owner+"/",0,owner.length()+1)
                && repository.substring(owner.length()+1).matches("[\\w.-]+")
                && !repository.endsWith("/.") && !repository.contains("..");
        }

        public String scopedRepository(String repository) {
            return validRepository(organization,repository) ? organization + repository.substring(organization.length()) : null;
        }

        public String projectPath() { return "/orgs/" + organization + "/projectsV2/" + project; }

        public Harness harnessFor(Agent agent, Harness factoryDefault) {
            var selected = agent.harness()!=null ? agent.harness() : harness!=null ? harness : factoryDefault;
            return selected==Harness.REST ? null : selected;
        }
    }
    public Config {
        required(databaseEnv, githubTokenEnv);
        orchestrators = List.copyOf(orchestrators);
        var owners = new HashMap<String,String>();
        for (var team : orchestrators) {
            for (var agent : team.agents()) {
                Harness selected = team.harnessFor(agent,harness);
                if (selected == null) {
                    if (agent.provider() != Models.Providers.Local) required(agent.keyEnv());
                } else if (!selected.supports(agent.provider())) {
                    throw new IllegalArgumentException(selected + " cannot run " + agent.model());
                }
            }
            if (team.mode() != Mode.RUN) continue;
            team.files().forEach((issue,paths) -> {
                for (String path : paths) {
                    String key = (issue.split("#")[0]+"/"+path).toLowerCase(Locale.ROOT);
                    String previous = owners.putIfAbsent(key,issue);
                    if (previous != null) throw new IllegalArgumentException("Overlapping file "+path+" in "+previous+" and "+issue);
                }
            });
        }
        if (maxIssues < 1 || maxAgents < 1 || orchestrators.isEmpty() ||
            orchestrators.stream().map(Orchestrator::name).distinct().count()!=orchestrators.size() ||
            orchestrators.stream().map(team -> team.projectPath().toLowerCase(Locale.ROOT)).distinct().count()!=orchestrators.size())
            throw new IllegalArgumentException("Check limits and unique project assignments");
    }
    public static Config parse(String json) {
        return JsonMapper.builder().enable(tools.jackson.databind.DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
            .enable(tools.jackson.databind.cfg.EnumFeature.FAIL_ON_NUMBERS_FOR_ENUMS)
            .build().readValue(json, Config.class);
    }
    private static void required(String... values) {
        for (String value : values)
            if (value == null || value.isBlank()) throw new IllegalArgumentException("Missing configuration value");
    }
}
