package za.co.gedmarc.web;

import com.jwebmp.core.base.angular.components.NgFor;
import com.jwebmp.core.base.angular.components.NgIf;
import com.jwebmp.core.base.html.DivSimple;
import com.jwebmp.webawesome.components.badge.WaBadge;
import com.jwebmp.webawesome.components.button.WaButton;
import com.jwebmp.webawesome.components.card.WaCard;
import com.jwebmp.webawesome.components.icon.WaIcon;
import com.jwebmp.webawesome.components.input.WaInput;
import com.jwebmp.webawesome.components.spinner.WaSpinner;

public class MonitorPage extends DivSimple<MonitorPage> {
    private static DivSimple<?> box(String style) {
        return new DivSimple<>().addClass(style);
    }

    private static DivSimple<?> text(String style, String value) {
        return box(style).setText(value);
    }

    private static WaBadge<?> status(String row) {
        return new WaBadge<>().setText("{{"+row+".state}}")
            .addAttribute("[variant]",row+".state === 'FAILED' ? 'danger' : "+row+".state === 'STARTED' ? 'warning' : 'neutral'");
    }

    public MonitorPage() {
        addClass("factory");
        var header = box("mast").setTag("header");
        header.add(box("brand").add(new WaIcon<>("industry")).add(text("wordmark","Dark Factory")));
        header.add(text("stamp","{{updated ? 'Updated ' + updated : 'Read-only monitor'}}"));
        header.add(new WaButton<>("Refresh").setPrefix(new WaIcon<>("arrows-rotate"))
            .addAttribute("(click)","refresh()").addAttribute("[disabled]","busy"));
        add(header);
        var main = box("workspace").setTag("main");
        main.add(text("eyebrow","OPERATIONS   /   SCORECARD"));
        main.add(text("heading","Factory overview").setTag("h1"));
        main.add(text("sub","Latest 500 events and 500 calls across all projects · Local time"));
        main.add(new NgIf<>("busy").add(box("notice").add(new WaSpinner<>()).add(text("label","Loading history…")).addAttribute("role","status")));
        main.add(new NgIf<>("error").add(text("notice","{{error}} {{updated ? 'Showing the previous snapshot.' : ''}}").addAttribute("role","alert")));
        var metric = new WaCard<>().addClass("metric");
        metric.add(box("caption").add(new WaIcon<>().addAttribute("[name]","m.icon")).add(text("label","{{m.label}}")));
        metric.add(text("value","{{m.value}}")).add(text("sub","{{m.hint}}"));
        var content = new NgIf<>("updated");
        content.add(box("metrics").add(new NgFor<>("m","metrics","m.label").add(metric)));
        var mix = box("mix");
        mix.add(text("eyebrow","CALL MIX"));
        mix.add(box("spectrum").add(new NgFor<>("part","mix","part.kind")
            .add(box("band").addAttribute("[style.flex-grow]","part.count"))));
        mix.add(box("legend").add(new NgFor<>("part","mix","part.kind")
            .add(text("key","{{part.kind}}  {{part.count}}").setTag("button")
                .addAttribute("(click)","open('Calls',part.kind)"))));
        content.add(new NgIf<>("mix.length").add(mix));
        content.add(toolbar());
        content.add(new NgIf<>("!rows.length").add(text("notice","{{query || failures ? 'No matching records. Clear your filters to see more.' : 'No records in this snapshot.'}}")));
        content.add(new NgIf<>("selected").add(box("split").add(records()).add(detail())));
        main.add(content);
        add(main);
    }

    private DivSimple<?> toolbar() {
        var bar = box("tools");
        var nav = box("sections").setTag("nav");
        for (String section : new String[]{"Issues","Calls","Poll audits"}) {
            nav.add(new WaButton<>(section).addAttribute("(click)","open('"+section+"')")
                .addAttribute("[attr.aria-pressed]","section === '"+section+"'"));
        }
        bar.add(nav);
        bar.add(new WaInput<>().addAttribute("aria-label","Search history").addAttribute("placeholder","Search history…")
            .addAttribute("[ngModel]","query").addAttribute("(ngModelChange)","query = $event; filter()"));
        bar.add(new WaButton<>("Failed only").addAttribute("[attr.aria-pressed]","failures")
            .addAttribute("(click)","failures = !failures; filter()"));
        return bar;
    }

    private DivSimple<?> records() {
        var list = box("records");
        list.add(text("overline","{{section}} · {{rows.length}}").addAttribute("aria-live","polite"));
        var row = box("record").setTag("button").addAttribute("(click)","select(r)")
            .addAttribute("[attr.aria-pressed]","selected.id === r.id");
        row.add(text("name","{{title(r)}}")).add(status("r"));
        row.add(text("sub","{{time(r.ts)}} · {{r.orchestrator}}"));
        list.add(box("scroll").add(new NgFor<>("r","rows","r.id").add(row)));
        return list;
    }

    private DivSimple<?> fact(String label, String expression) {
        return box("fact").add(text("sub",label)).add(text("datum","{{"+expression+"}}"));
    }

    private WaCard<?> detail() {
        var card = new WaCard<>().addClass("detail");
        card.add(box("caption").add(text("title","{{title(selected)}}").setTag("h2")).add(status("selected")));
        card.add(text("sub","{{selected.organization}} / Project {{selected.project}} · {{selected.orchestrator}} · {{time(selected.ts)}}"));
        card.add(new NgIf<>("issueUrl(selected.issue)").add(text("link","View {{selected.issue}} on GitHub ↗")
            .setTag("a").addAttribute("[href]","issueUrl(selected.issue)").addAttribute("target","_blank").addAttribute("rel","noopener noreferrer")));
        card.add(fact("Run","selected.run_id"));
        card.add(new NgIf<>("selected.revision").add(fact("Revision","selected.revision")));
        card.add(new NgIf<>("section === 'Poll audits'").add(box("facts")
            .add(fact("Mode","selected.mode ?? '—'")).add(fact("Board items","selected.items ?? '—'"))
            .add(fact("Eligible","selected.ready ?? '—'"))));
        card.add(new NgIf<>("section === 'Calls'").add(fact("Call","selected.id")).add(box("facts")
            .add(fact("Duration","selected.ms == null ? '—' : selected.ms + ' ms'"))
            .add(fact("Result","selected.result_code ?? '—'")).add(fact("Exception","selected.exception ?? '—'"))
            .add(fact("Provider","selected.provider ?? '—'")).add(fact("Model","selected.model ?? '—'"))
            .add(fact("Harness","selected.harness ?? '—'")).add(fact("Input tokens","selected.tokens_in ?? '—'"))
            .add(fact("Output tokens","selected.tokens_out ?? '—'")).add(fact("Cached","selected.cached ?? '—'"))
            .add(fact("Cost","money(selected.cost_usd)")).add(fact("Source","selected.cost_source ?? '—'"))
            .add(fact("Effort","selected.effort ?? '—'"))));
        card.add(text("overline","{{section === 'Issues' ? 'Issue history' : 'Run activity'}} · Newest first"));
        var line = box("event").add(box("mark")).add(box("description")
            .add(text("name","{{e.kind || e.state}} · {{e.agent || e.issue || e.orchestrator}}"))
            .add(text("sub","{{time(e.ts)}} · {{e.state}}")));
        line.add(new NgIf<>("e.kind").add(new WaButton<>("Inspect").addAttribute("(click)","inspect(e)")));
        card.add(box("timeline").add(new NgFor<>("e","timeline","e.id").add(line)));
        return card;
    }
}
