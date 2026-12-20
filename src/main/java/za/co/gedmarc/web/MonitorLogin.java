package za.co.gedmarc.web;

import com.google.inject.Inject;
import io.smallrye.mutiny.Uni;
import io.vertx.ext.auth.authentication.UsernamePasswordCredentials;
import io.vertx.ext.web.RoutingContext;
import jakarta.annotation.security.PermitAll;
import jakarta.ws.rs.*;
import jakarta.ws.rs.core.Response;
import io.vertx.core.http.Cookie;
import io.vertx.core.http.CookieSameSite;

@Path("/api/monitor")
@Produces("text/plain")
@PermitAll
public final class MonitorLogin {
    @Inject MonitorUsers provider;

    @POST @Path("login") @Consumes("application/json")
    public Uni<Response> login(RoutingContext ctx) {
        ctx.response().putHeader("Cache-Control","no-store");
        if (!MonitorRouter.local(ctx)) throw new ForbiddenException();
        String username, password;
        try {
            var body=ctx.body().asJsonObject();
            username=body.getString("username","");
            password=body.getString("password","");
        } catch (RuntimeException malformed) {
            throw new BadRequestException();
        }
        return Uni.createFrom().completionStage(provider.authenticate(new UsernamePasswordCredentials(username,password))
            .compose(user -> {
                var session=provider.sessions.createSession(1800000);
                session.put("monitor.username",username);
                session.put("monitor.revision",user.principal().getString("revision"));
                return provider.sessions.put(session).map(ignored -> {
                    ctx.response().addCookie(cookie(session.id()));
                    return Response.ok(user.principal().getString("role")).build();
                });
            }).recover(error -> {
                return io.vertx.core.Future.succeededFuture(Response.status(401).entity("denied").build());
            }).toCompletionStage());
    }

    private static Cookie cookie(String value) {
        return Cookie.cookie("factory.monitor",value).setPath("/api/monitor")
            .setHttpOnly(true).setSameSite(CookieSameSite.STRICT);
    }

    @POST @Path("logout")
    public Uni<String> logout(RoutingContext ctx) {
        ctx.response().putHeader("Cache-Control","no-store");
        if (!MonitorRouter.local(ctx)) throw new ForbiddenException();
        var current=ctx.request().getCookie("factory.monitor");
        ctx.response().addCookie(cookie("").setMaxAge(0));
        return current==null ? Uni.createFrom().item("guest")
            : Uni.createFrom().completionStage(provider.sessions.delete(current.getValue()).map("guest").toCompletionStage());
    }
}
