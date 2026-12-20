package za.co.gedmarc.config;

public enum Harness
{
    REST(null),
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

    public boolean supports(Models.Providers provider) {
        return switch (this) {
            case REST -> true;
            case Codex -> provider == Models.Providers.ChatGPT;
            case Claude -> provider == Models.Providers.Claude;
            case Freehand -> provider != Models.Providers.Local;
        };
    }
}
