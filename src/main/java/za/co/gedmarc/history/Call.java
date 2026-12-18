package za.co.gedmarc.history;

import za.co.gedmarc.config.Harness;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonObject;
import io.vertx.sqlclient.Tuple;
import java.util.UUID;
import java.util.function.Function;
import static za.co.gedmarc.history.History.Run;
import static za.co.gedmarc.config.Config.Agent;

/** One subscription, one durable attempt. Persist the input before any external side effect. */
public final class Call {
    public enum Kind { MODEL, GITHUB, GIT, TEST, READ_FILES, WRITE_FILES }
    enum State { STARTED, FINISHED, FAILED, CANCELLED }
    final UUID id = UUID.randomUUID();
    private String output, stderr;
    private Integer code;

    public void capture(String output, String stderr, Integer code) {
        this.output = output;
        this.stderr = stderr;
        this.code = code;
    }

    public void files(JsonObject files) {
        capture(files.encode(),null,null);
    }

    public static <T> Uni<T> trace(History history, Run run, Kind kind, Agent agent, Harness harness,
                            JsonObject input, Function<Call,Uni<T>> action) {
        return Uni.createFrom().deferred(() -> {
            var call = new Call();
            var team = run.team();
            var issue = run.issue();
            var params = Tuple.of(call.id,run.id(),team.organization(),team.project(),team.name(),
                issue==null ? input.getString("issue") : issue.key(),issue==null ? null : issue.revision(),kind.name(),
                agent==null ? null : agent.name(),agent==null ? null : agent.role().name(),
                agent==null ? null : agent.provider().name(),agent==null ? null : agent.model().modelName(),
                agent==null ? null : agent.effort().name(),agent==null ? null : harness==null ? "REST" : harness.name(),input);
            return Uni.createFrom().completionStage(() -> history.pool().preparedQuery("""
                INSERT INTO factory_call(call_id,run_id,organization,project,orchestrator,issue,revision,kind,
                    agent,role,provider,model,effort,harness,input,state)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,'STARTED')
                """).execute(params).toCompletionStage())
                .chain(() -> Uni.createFrom().deferred(() -> action.apply(call))
                    .onTermination().call((result,failure,cancelled) -> {
                        var state = cancelled ? State.CANCELLED : failure!=null ||
                            (kind==Kind.TEST && call.code!=null && call.code!=0) ? State.FAILED : State.FINISHED;
                        var usage = agent==null ? Usage.UNKNOWN : Usage.read(call.output,harness,agent.provider(),agent.usdPerMillion());
                        var values = Tuple.of(call.id,state.name(),clean(call.output),clean(call.stderr),call.code,
                            failure==null ? null : failure.getClass().getSimpleName(),usage.tokens(),
                            usage.cost()==null ? null : usage.cost().toPlainString(),
                            usage.source()==null ? null : usage.source().name());
                        return Uni.createFrom().completionStage(() -> history.pool().preparedQuery("""
                            UPDATE factory_call SET finished_at=clock_timestamp(),state=$2,output=$3,stderr=$4,
                                result_code=$5,error=$6,usage=$7,cost_usd=$8::text::numeric,cost_source=$9
                            WHERE call_id=$1
                            """).execute(values).toCompletionStage()).replaceWithVoid();
                    }));
        });
    }

    private static String clean(String value) {
        return value==null ? null : value.replace("\0","\\0").replaceAll("(https?://)[^/\\s@]+@","$1[redacted]@");
    }
}
