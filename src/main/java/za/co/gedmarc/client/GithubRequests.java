package za.co.gedmarc.client;

import com.guicedee.client.Environment;
import io.vertx.core.json.JsonArray;
import io.vertx.core.json.JsonObject;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.TimeUnit;

/** Explicit dashboard submissions run as the local GitHub CLI account, off the event loop. */
public final class GithubRequests {
    @FunctionalInterface public interface Command {
        String run(JsonObject input, String... args) throws Exception;
    }

    public static boolean enabled() {
        return Boolean.parseBoolean(Environment.getSystemPropertyOrEnvironment("FACTORY_GH_CLI","false"));
    }

    public static String cli(JsonObject input, String... args) throws Exception {
        if (!enabled()) throw new IllegalStateException("GitHub CLI disabled");
        var command=new java.util.ArrayList<>(List.of("gh"));
        command.addAll(List.of(args));
        var builder=new ProcessBuilder(command).redirectError(ProcessBuilder.Redirect.DISCARD);
        builder.environment().put("GH_PROMPT_DISABLED","1");
        builder.environment().put("GH_HOST","github.com");
        var process=builder.start();
        try {
            var output=java.util.concurrent.CompletableFuture.supplyAsync(()->{
                try { return process.getInputStream().readAllBytes(); }
                catch (IOException error) { throw new java.io.UncheckedIOException(error); }
            });
            try (var stdin=process.getOutputStream()) {
                if (input!=null) stdin.write(input.encode().getBytes(StandardCharsets.UTF_8));
            }
            if (!process.waitFor(60,TimeUnit.SECONDS) || process.exitValue()!=0)
                throw new IOException("GitHub command did not complete");
            return new String(output.get(5,TimeUnit.SECONDS),StandardCharsets.UTF_8);
        } finally { if (process.isAlive()) process.destroyForcibly(); }
    }

    public static boolean executionEnabled() {
        return enabled() && Boolean.parseBoolean(Environment.getSystemPropertyOrEnvironment("FACTORY_GH_EXECUTION_CLI","false"));
    }

    static String exchange(String path,String method,JsonObject body) throws Exception {
        var args=new java.util.ArrayList<>(List.of("api",path,"--method",method,"-H","X-GitHub-Api-Version: 2026-03-10"));
        if (body!=null) args.addAll(List.of("--input","-"));
        return cli(body,args.toArray(String[]::new));
    }

    static String pages(String path) throws Exception {
        var result=new JsonArray();
        for (var page:new JsonArray(cli(null,"api","--paginate","--slurp","-H","X-GitHub-Api-Version: 2026-03-10",path)))
            result.addAll((JsonArray)page);
        return result.encode();
    }

    public static JsonObject submit(JsonObject request, Command command) throws Exception {
        String title=request.getString("title","").strip(), body=request.getString("body","").strip();
        String target=request.getString("target","").strip();
        if (title.isBlank() || title.length()>180 || title.contains("\n") || body.isBlank() || body.length()>12000)
            throw new IllegalArgumentException();
        var result=new JsonObject();
        if ("project".equals(request.getString("kind"))) {
            if (!target.matches("[A-Za-z0-9-]{1,39}")) throw new IllegalArgumentException();
            var board=new JsonObject(command.run(null,"project","create","--owner",target,"--title="+title,"--format","json"));
            int number=board.getInteger("number");
            result.put("url","https://github.com/orgs/"+target+"/projects/"+number).put("project",number);
            try {
                command.run(null,"project","edit",String.valueOf(number),"--owner",target,"--readme="+body);
            } catch (Exception partial) {
                result.put("warning","Board created. Add the request text to its README manually.");
            }
        } else if ("issue".equals(request.getString("kind"))) {
            if (!target.matches("[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}") || target.contains("..") || target.endsWith("/."))
                throw new IllegalArgumentException();
            String board=request.getString("board","");
            if (!board.isEmpty() && !board.matches("[A-Za-z0-9-]{1,39}/[1-9][0-9]{0,8}")) throw new IllegalArgumentException();
            var issue=new JsonObject(command.run(new JsonObject().put("title",title).put("body",body),
                "api","repos/"+target+"/issues","--method","POST","--input","-"));
            String url="https://github.com/"+target+"/issues/"+issue.getInteger("number");
            result.put("url",url);
            if (!board.isEmpty()) {
                var parts=board.split("/");
                try {
                    command.run(null,"project","item-add",parts[1],"--owner",parts[0],"--url",url);
                } catch (Exception partial) {
                    result.put("warning","Issue created. GitHub did not confirm the board assignment.");
                }
            }
        } else throw new IllegalArgumentException();
        return result;
    }
}
