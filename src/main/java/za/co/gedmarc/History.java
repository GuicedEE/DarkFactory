package za.co.gedmarc;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonObject;
import io.vertx.sqlclient.*;
import org.apache.logging.log4j.LogManager;
import java.util.UUID;
import static za.co.gedmarc.Config.*;

record History(@com.google.inject.name.Named("factory-history") SqlClient pool) {
    @com.google.inject.Inject History {}

    Uni<Void> close() {
        return Uni.createFrom().completionStage(() -> pool.close().toCompletionStage());
    }

    enum State { SCANNED, CLAIMED, STARTED, FINISHED, REVIEWED, REJECTED, CHECKED_OUT, EDITED, TESTING, TESTED, COMMITTED, PUSHED, VERIFIED, REPORTED, FAILED }
    record Run(UUID id, Orchestrator team, Api.Issue issue) {
        Run(Orchestrator team, Api.Issue issue) { this(UUID.randomUUID(), team, issue); }
    }

    Uni<Void> initialize() {
        return Uni.createFrom().completionStage(() -> pool.query("""
            CREATE TABLE IF NOT EXISTS factory_history (
                event_id uuid primary key default gen_random_uuid(),
                recorded_at timestamptz not null default clock_timestamp(),
                run_id uuid not null, organization text not null, project integer not null, orchestrator text not null,
                issue text, revision text, agent text, role text, model text,
                state text not null, detail jsonb not null
            );
            ALTER TABLE factory_history ADD COLUMN IF NOT EXISTS organization text;
            CREATE UNIQUE INDEX IF NOT EXISTS factory_claim ON factory_history(issue,revision)
                WHERE state='CLAIMED';
            CREATE INDEX IF NOT EXISTS factory_run ON factory_history(run_id,recorded_at)
            """).execute().toCompletionStage()).replaceWithVoid();
    }

    Uni<Boolean> recordEvent(Run run, Agent agent, State state, JsonObject detail) {
        var issue = run.issue();
        String key = issue == null ? null : issue.key();
        String name = agent == null ? null : agent.name();
        var params = Tuple.of(run.id(),run.team.organization(),run.team.project(),run.team.name(),key,
            issue == null ? null : issue.revision(),name,agent == null ? null : agent.role().name(),
            agent == null ? null : agent.model().modelName(),state.name(),detail);
        return Uni.createFrom().completionStage(() -> pool.preparedQuery("""
            INSERT INTO factory_history(run_id,organization,project,orchestrator,issue,revision,agent,role,model,state,detail)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) ON CONFLICT DO NOTHING
            """).execute(params).toCompletionStage()).map(rows -> rows.rowCount() > 0).invoke(inserted -> {
            if (inserted) LogManager.getLogger(History.class).info(
                "organization={} project={} orchestrator={} issue={} run={} agent={} state={} {}",
                run.team.organization(),run.team.project(),run.team.name(),key,run.id(),name,state,
                switch (state) {
                    case SCANNED, STARTED, TESTING, COMMITTED, VERIFIED -> detail.encode();
                    case TESTED -> "exit="+detail.getInteger("exit");
                    default -> "";
                });
        });
    }
}
