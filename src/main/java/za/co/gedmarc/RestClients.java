package za.co.gedmarc;

import com.google.inject.Inject;
import com.google.inject.name.Named;
import com.guicedee.rest.client.RestClient;
import com.guicedee.rest.client.annotations.*;
import io.smallrye.mutiny.Uni;
import io.vertx.core.http.HttpMethod;
import io.vertx.core.json.JsonObject;
import java.util.Map;

public final class RestClients {
    public static final String OPENAI = "https://api.openai.com/v1";
    public static final String ANTHROPIC = "https://api.anthropic.com/v1";
    public static final String LOCAL = "http://localhost:8080";

    @Inject @Named("factory.github.read")
    @Endpoint(url="https://api.github.com", options=@EndpointOptions(followRedirects=false,readTimeout=30000))
    private RestClient<byte[],String> read;

    @Inject @Named("factory.github.status")
    @Endpoint(url="https://api.github.com/orgs/{organization}/projectsV2/{project}/items/{item}",method="PATCH",
        options=@EndpointOptions(followRedirects=false,readTimeout=30000))
    private RestClient<byte[],String> status;

    @Inject @Named("factory.github.comment")
    @Endpoint(url="https://api.github.com/repos/{organization}/{repo}/issues/{number}/comments",method="POST",
        options=@EndpointOptions(followRedirects=false,readTimeout=30000))
    private RestClient<byte[],String> comment;

    @Inject @Named("factory.model")
    @Endpoint(url=OPENAI+"/chat/completions",method="POST",
        options=@EndpointOptions(followRedirects=false,readTimeout=120000))
    private RestClient<byte[],String> model;

    Uni<Api.Reply> send(String url, HttpMethod method, JsonObject body, Map<String,String> headers) {
        if (method==HttpMethod.GET && url.contains("per_page=")) {
            // RestClient.send returns the body alone. GitHub supplies its cursor only in Link.
            var page = read.getWebClient().getAbs(url).followRedirects(false).timeout(30000);
            headers.forEach(page::putHeader);
            return Uni.createFrom().completionStage(() -> page.send().toCompletionStage()).map(response -> {
                if (response.statusCode()!=200) throw new IllegalStateException("HTTP "+response.statusCode());
                return new Api.Reply(response.bodyAsString(),response.getHeader("Link"));
            });
        }
        var endpoint = method == HttpMethod.GET ? read : method == HttpMethod.PATCH ? status :
            headers.containsKey("X-GitHub-Api-Version") ? comment : model;
        var client = url.equals(endpoint.getBaseUrl()) ? endpoint :
            new RestClient<byte[],String>(endpoint.getWebClient(),endpoint.getEndpoint(),endpoint.getEndpointName(),
                url,byte[].class,String.class,String.class);
        return client.send(body==null ? null : body.toBuffer().getBytes(),headers,Map.of())
            .map(text -> new Api.Reply(text,null));
    }
}
