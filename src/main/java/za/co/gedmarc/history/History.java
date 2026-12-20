package za.co.gedmarc.history;

import io.smallrye.mutiny.Uni;
import io.vertx.core.json.JsonObject;
import io.vertx.sqlclient.*;
import org.apache.logging.log4j.LogManager;
import java.util.UUID;
import static za.co.gedmarc.config.Config.*;

public record History(@com.google.inject.name.Named("factory-history") SqlClient pool) {
    @com.google.inject.Inject public History {}

    public Uni<Void> close() {
        return Uni.createFrom().completionStage(() -> pool.close().toCompletionStage());
    }

    public enum State { SCANNED, CLAIMED, STARTED, FINISHED, REVIEWED, REJECTED, CHECKED_OUT, EDITED, TESTING, TESTED, COMMITTED, PUSHED, VERIFIED, REPORTED, FAILED }
    public record Issue(String key, String title, String body, String revision, long item, JsonObject field) {}
    public record Run(UUID id, Orchestrator team, Issue issue) {
        public Run(Orchestrator team, Issue issue) { this(UUID.randomUUID(), team, issue); }
    }

    public Uni<Void> initialize() {
        return Uni.createFrom().completionStage(() -> pool.query("""
            CREATE TABLE IF NOT EXISTS factory_board_selection (
                organization text NOT NULL, project integer NOT NULL, enabled boolean NOT NULL,
                PRIMARY KEY(organization,project));
            ALTER TABLE factory_board_selection ADD COLUMN IF NOT EXISTS execution jsonb;
            ALTER TABLE factory_board_selection ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 0;
            ALTER TABLE factory_board_selection ADD COLUMN IF NOT EXISTS polling boolean NOT NULL DEFAULT false;
            ALTER TABLE factory_board_selection ADD COLUMN IF NOT EXISTS poll_minutes integer NOT NULL DEFAULT 30;
            ALTER TABLE factory_board_selection ALTER COLUMN poll_minutes SET DEFAULT 30;
            UPDATE factory_board_selection SET poll_minutes=30 WHERE revision=0 AND poll_minutes=5;
            CREATE TABLE IF NOT EXISTS factory_history (
                event_id uuid primary key default gen_random_uuid(),
                recorded_at timestamptz not null default clock_timestamp(),
                run_id uuid not null, organization text not null, project integer not null, orchestrator text not null,
                issue text, revision text, agent text, role text, model text,
                state text not null, detail jsonb not null
            );
            ALTER TABLE factory_history ADD COLUMN IF NOT EXISTS organization text;
            CREATE INDEX IF NOT EXISTS factory_issue_history ON factory_history(issue,recorded_at);
            CREATE TABLE IF NOT EXISTS factory_call (
                call_id uuid PRIMARY KEY, run_id uuid NOT NULL,
                started_at timestamptz NOT NULL DEFAULT clock_timestamp(), finished_at timestamptz,
                organization text NOT NULL, project integer NOT NULL, orchestrator text NOT NULL,
                issue text, revision text, kind text NOT NULL, state text NOT NULL,
                agent text, role text, provider text, model text, effort text, harness text,
                input jsonb NOT NULL, output text, stderr text, result_code integer, error text,
                usage jsonb, cost_usd numeric, cost_source text
            );
            CREATE INDEX IF NOT EXISTS factory_call_run ON factory_call(run_id,started_at);
            CREATE INDEX IF NOT EXISTS factory_call_issue ON factory_call(issue,started_at);
            CREATE OR REPLACE VIEW factory_issue_trace AS
                SELECT issue,run_id,event_id AS id,recorded_at AS started_at,recorded_at AS finished_at,
                       organization,project,orchestrator,revision,'EVENT' AS kind,state,agent,role,model,
                       detail AS input,NULL::text AS output,NULL::text AS stderr,NULL::integer AS result_code,
                       NULL::text AS error,NULL::jsonb AS usage,NULL::numeric AS cost_usd,NULL::text AS cost_source
                FROM factory_history
                UNION ALL
                SELECT issue,run_id,call_id,started_at,finished_at,organization,project,orchestrator,revision,
                       kind,state,agent,role,model,input,output,stderr,result_code,error,usage,cost_usd,cost_source
                FROM factory_call;
            CREATE UNIQUE INDEX IF NOT EXISTS factory_claim ON factory_history(issue,revision)
                WHERE state='CLAIMED';
            CREATE INDEX IF NOT EXISTS factory_run ON factory_history(run_id,recorded_at)
            """).execute().toCompletionStage()).replaceWithVoid();
    }

    public Uni<Boolean> recordEvent(Run run, Agent agent, State state, JsonObject detail) {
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
