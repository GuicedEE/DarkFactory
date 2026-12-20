package za.co.gedmarc.history;

import za.co.gedmarc.config.Config;
import za.co.gedmarc.config.Harness;
import za.co.gedmarc.config.Models;

import io.vertx.core.json.JsonArray;
import io.vertx.core.json.JsonObject;
import java.math.BigDecimal;

/** Monetary amounts are USD. Unknown usage and prices stay null. */
public record Usage(JsonObject tokens, BigDecimal cost, Source source) {
    public enum Source { REPORTED, HARNESS_ESTIMATE, CONFIGURED_RATES }
    static final Usage UNKNOWN = new Usage(null,null,null);

    public static Usage read(String body, Harness harness, Models.Providers provider, Config.Rates rates) {
        if (body == null || body.isBlank()) return UNKNOWN;
        try {
            var events = new JsonArray();
            if (harness == null) events.add(new JsonObject(body));
            else for (String line : body.lines().toList()) {
                if (!line.startsWith("{")) continue;
                var event = new JsonObject(line);
                if (harness == Harness.Codex && "turn.completed".equals(event.getString("type"))) events.add(event);
                if (harness != Harness.Codex && "result".equals(event.getString("type"))) {
                    events.clear();
                    events.add(event);
                }
            }
            if (events.isEmpty()) return UNKNOWN;
            long input = 0, output = 0, cached = 0, written = 0;
            boolean complete = true, allReported = true;
            BigDecimal reported = BigDecimal.ZERO;
            BigDecimal credits = BigDecimal.ZERO;
            boolean creditCoverage = true;
            var raw = new JsonArray();
            for (Object value : events) {
                var event = (JsonObject)value;
                var usage = event.getJsonObject("usage",new JsonObject());
                raw.add(usage);
                Object credit = event.getValue("ai_credits",event.getValue("aic",
                    usage.getValue("ai_credits",usage.getValue("aic"))));
                if (credit instanceof Number n && Double.isFinite(n.doubleValue()) && n.doubleValue()>=0)
                    credits = credits.add(new BigDecimal(n.toString()));
                else creditCoverage = false;
                Number amount = event.getNumber("total_cost_usd",event.getNumber("cost_usd",usage.getNumber("cost_usd")));
                if (amount == null || amount.doubleValue()<0) allReported = false;
                else reported = reported.add(new BigDecimal(amount.toString()));
                long in = usage.getLong("prompt_tokens",usage.getLong("input_tokens",-1L));
                long out = usage.getLong("completion_tokens",usage.getLong("output_tokens",-1L));
                long hit = usage.getLong("cache_read_input_tokens",usage.getLong("cached_input_tokens",
                    usage.getLong("cached_tokens",usage.getJsonObject("prompt_tokens_details",new JsonObject()).getLong("cached_tokens",0L))));
                long write = usage.getLong("cache_creation_input_tokens",
                    usage.getLong("cache_write_input_tokens",usage.getLong("cache_write_tokens",0L)));
                // Claude reports uncached input separately. Other formats include cache reads.
                if (harness == Harness.Freehand || provider != Models.Providers.Claude) in -= hit;
                if (harness == Harness.Freehand) in -= write;
                if (in<0 || out<0 || hit<0 || write<0) complete = false;
                input += in;
                output += out;
                cached += hit;
                written += write;
            }
            var tokens = new JsonObject().put("raw",raw);
            if (creditCoverage) tokens.put("aic",credits);
            if (complete) tokens.put("input",input).put("output",output).put("cached",cached).put("cacheWrite",written);
            if (allReported) return new Usage(tokens,reported,harness==Harness.Freehand ? Source.HARNESS_ESTIMATE : Source.REPORTED);
            if (!complete || rates == null || (cached>0 && rates.cached()==null) || (written>0 && rates.cacheWrite()==null))
                return new Usage(tokens,null,null);
            BigDecimal total = rates.input().multiply(BigDecimal.valueOf(input)).add(rates.output().multiply(BigDecimal.valueOf(output)));
            if (cached>0) total = total.add(rates.cached().multiply(BigDecimal.valueOf(cached)));
            if (written>0) total = total.add(rates.cacheWrite().multiply(BigDecimal.valueOf(written)));
            return new Usage(tokens,total.movePointLeft(6),Source.CONFIGURED_RATES);
        } catch (RuntimeException malformed) {
            // Preserve the original response even when no trustworthy usage can be extracted.
            return UNKNOWN;
        }
    }
}
