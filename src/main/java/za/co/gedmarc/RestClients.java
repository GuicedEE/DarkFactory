package za.co.gedmarc;

import com.google.inject.Inject;
import com.guicedee.rest.client.RestClient;
import com.guicedee.rest.client.RestClientTransport;
import io.smallrye.mutiny.Uni;
import io.vertx.core.buffer.Buffer;
import io.vertx.core.http.*;
import io.vertx.core.json.JsonObject;
import tools.jackson.databind.json.JsonMapper;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.atomic.AtomicReference;

public final class RestClients {
    public static final String OPENAI = "https://api.openai.com/v1";
    public static final String ANTHROPIC = "https://api.anthropic.com/v1";
    public static final String LOCAL = "http://localhost:8080";

    private final HttpClient http;
    private final JsonMapper mapper = JsonMapper.builder().build();

    @Inject RestClients(HttpClient http) { this.http = http; }

    // GuicedEE's transport SPI supports runtime endpoints. Keep the pagination header per exchange.
    Uni<Api.Reply> send(String url, HttpMethod method, JsonObject body, Map<String,String> headers) {
        return Uni.createFrom().deferred(() -> {
            var link = new AtomicReference<String>();
            RestClient<byte[],String> client = RestClient.usingTransport(
                request -> exchange(request,link),mapper,"darkfactory",url,method.name(),
                byte[].class,String.class,String.class,
                new RestClientTransport.Options(120000,"application/json","application/json",false,false,0));
            return client.send(body == null ? null : body.toBuffer().getBytes(),headers,Map.of())
                .map(text -> new Api.Reply(text,link.get()));
        });
    }

    private Uni<RestClientTransport.Response> exchange(RestClientTransport.Request wire, AtomicReference<String> link) {
        var options = new RequestOptions().setHost(wire.host()).setPort(wire.port()).setSsl(wire.tls())
            .setURI(wire.requestTarget()).setMethod(HttpMethod.valueOf(wire.method()))
            .setConnectTimeout(15000).setIdleTimeout(wire.timeoutMillis());
        return Uni.createFrom().completionStage(() -> http.request(options).toCompletionStage())
            .chain(request -> {
                wire.headers().forEach(request::putHeader);
                return Uni.createFrom().completionStage(() -> (wire.body()==null
                    ? request.send() : request.send(Buffer.buffer(wire.body()))).toCompletionStage());
            })
            .chain(response -> {
                link.set(response.getHeader("Link"));
                return Uni.createFrom().completionStage(() -> response.body().toCompletionStage())
                    .map(bytes -> new RestClientTransport.Response(response.statusCode(),
                        response.statusMessage(),bytes.getBytes(),response.getHeader("Location")));
            }).ifNoItem().after(Duration.ofMillis(wire.timeoutMillis())).fail();
    }

    Uni<Void> close() {
        return Uni.createFrom().completionStage(() -> http.close().toCompletionStage());
    }
}
