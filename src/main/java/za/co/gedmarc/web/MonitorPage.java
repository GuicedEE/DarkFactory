package za.co.gedmarc.web;

import com.jwebmp.core.base.angular.components.NgFor;
import com.jwebmp.core.base.angular.components.NgIf;
import com.jwebmp.core.base.html.DivSimple;
import com.jwebmp.core.base.html.Input;
import com.jwebmp.webawesome.components.ambiance.WaAmbiance;
import com.jwebmp.webawesome.components.badge.WaBadge;
import com.jwebmp.webawesome.components.button.WaButton;
import com.jwebmp.webawesome.components.card.WaCard;
import com.jwebmp.webawesome.components.icon.WaIcon;
import com.jwebmp.webawesome.components.input.WaInput;
import com.jwebmp.webawesome.components.spinner.WaSpinner;
import com.jwebmp.webawesome.components.markdown.WaMarkdown;
import com.jwebmp.webawesomepro.components.chart.WaChart;

public class MonitorPage extends DivSimple<MonitorPage> {
    private static DivSimple<?> box(String style) {
        return new DivSimple<>().addClass(style);
    }

    private static DivSimple<?> text(String style, String value) {
        return box(style).setText(value);
    }

    private static WaBadge<?> status(String row) {
        return new WaBadge<>().setText("{{"+row+".state}}")
            .addAttribute("[variant]",row+".state === 'OPEN' ? 'success' : "+row+".state === 'FAILED' ? 'danger' : "+row+".state === 'STARTED' ? 'warning' : 'neutral'");
    }

    static WaButton<?> toggle(String label, String active) {
        return new WaButton<>(label).addAttribute("[attr.aria-pressed]",active)
            .addAttribute("[variant]",active+" ? 'brand' : 'neutral'")
            .addAttribute("[appearance]",active+" ? 'accent' : 'outlined'");
    }

    public MonitorPage() {
        addClass("factory");
        var header = box("mast").setTag("header");
        header.add(box("brand").setTag("h1")
            .add(new WaIcon<>("user-secret").addAttribute("aria-hidden","true"))
            .add(text("wordmark","<span>00</span>-Darkness").setTag("span"))
            .add(new NgIf<>("administrator && panel").add(text("section-name","Administration").setTag("span"))));
        header.add(text("stamp","{{updated ? 'Updated ' + updated : 'Read-only monitor'}}"));
        header.add(new NgIf<>("administrator").add(new WaButton<>("{{panel ? 'Dashboard' : 'Administration'}}")
            .setPrefix(new WaIcon<>("sliders")).addAttribute("(click)","manage(panel ? '' : 'Users')")));
        header.add(new WaButton<>("Refresh").setPrefix(new WaIcon<>("arrows-rotate"))
            .addAttribute("(click)","refresh()").addAttribute("[disabled]","busy"));
        header.add(new NgIf<>("!signedIn").add(new WaButton<>("Sign in").setPrefix(new WaIcon<>("user-lock"))
            .addAttribute("(click)","loginOpen = !loginOpen; loginError = ''").addAttribute("[attr.aria-expanded]","loginOpen")));
        header.add(new NgIf<>("signedIn").add(new WaButton<>("Sign out").setPrefix(new WaIcon<>("right-from-bracket"))
            .addAttribute("(click)","authenticate()").addAttribute("[disabled]","signing")));
        add(header);
        var login=box("login").setTag("form").addAttribute("(submit)","$event.preventDefault(); authenticate(password,username.value)");
        login.add(text("name","Sign in"));
        login.add(text("sub","Use your monitor account to view authorized private repositories."));
        login.add(new Input<>().addAttribute("#username","").addAttribute("name","username").addAttribute("type","text")
            .addAttribute("placeholder","Username").addAttribute("aria-label","Username")
            .addAttribute("autocomplete","username").addAttribute("required","required"));
        login.add(new Input<>().addAttribute("#password","").addAttribute("name","password").addAttribute("type","password")
            .addAttribute("placeholder","Password").addAttribute("aria-label","Password")
            .addAttribute("autocomplete","current-password").addAttribute("required","required"));
        login.add(new WaButton<>("Continue").addAttribute("type","submit").addAttribute("[disabled]","signing"));
        login.add(new NgIf<>("loginError").add(text("sub","{{loginError}}").addAttribute("role","alert")));
        add(new NgIf<>("loginOpen && !signedIn").add(login));
        add(new NgIf<>("signedIn && loginError").add(text("notice","{{loginError}}").addAttribute("role","alert")));
        var main = box("workspace").setTag("main");
        main.add(new WaAmbiance<>().addClass("live-panel").setText(MonitorConsole.LIVE));
        main.add(text("eyebrow","OPERATIONS   /   {{signedIn ? account + (owner ? ' · ALL ORGANIZATIONS' : ' · MEMBER') : 'GUEST · PUBLIC REPOSITORIES'}}"));
        main.add(new NgIf<>("administrator && panel").add(text("administration",MonitorConsole.ADMIN + MonitorExecution.TEMPLATE)));
        main.add(new NgIf<>("!panel").add(text("sub","{{archive ? 'GitHub archive · Current states · Activity in local time' : 'Latest 500 events and 500 calls across all projects · Local time'}}")));
        main.add(new NgIf<>("busy").add(box("notice").add(new WaSpinner<>()).add(text("label","Loading history…")).addAttribute("role","status")));
        main.add(new NgIf<>("error").add(text("notice","{{error}} {{updated ? 'Showing the previous snapshot.' : ''}}").addAttribute("role","alert")));
        var metric = new WaCard<>().addClass("metric");
        metric.add(box("caption").add(new WaIcon<>().addAttribute("[name]","m.icon")).add(text("label","{{m.label}}")));
        metric.add(text("value","{{m.value}}")).add(text("sub","{{m.hint}}"));
        var content = new NgIf<>("updated && !panel");
        var layout = box("monitor-layout");
        var dashboard = box("dashboard");
        layout.add(toolbar()).add(dashboard);
        content.add(layout);
        dashboard.add(navigation());
        dashboard.add(box("metrics").add(new NgFor<>("m","archive ? projectMetrics : metrics","m.label").add(metric)));
        var mix = box("mix");
        mix.add(text("eyebrow","CALL MIX"));
        mix.add(box("spectrum").add(new NgFor<>("part","mix","part.kind")
            .add(box("band").addAttribute("[style.flex-grow]","part.count"))));
        mix.add(box("legend").add(new NgFor<>("part","mix","part.kind")
            .add(text("key","{{part.kind}}  {{part.count}}").setTag("button")
                .addAttribute("(click)","open('Calls',part.kind)"))));
        dashboard.add(new NgIf<>("mix.length && !archive").add(mix));

        dashboard.add(new NgIf<>("section !== 'Projects' && section !== 'Poll audits'").add(charts()));
        dashboard.add(new NgIf<>("section === 'Projects'").add(projects()));
        dashboard.add(new NgIf<>("!rows.length").add(text("notice","No matches. Try a wider date range or reset filters.")));
        dashboard.add(new NgIf<>("selected").add(box("split").add(records()).add(detail())));
        main.add(content);
        add(main);
    }

    private DivSimple<?> navigation() {
        var nav = box("sections").setTag("nav");
        for (String section : new String[]{"Projects","Issues","Runs","Calls","Poll audits"}) {
            var button = toggle(section,"section === '"+section+"'").addAttribute("(click)","open('"+section+"')");
            String show=switch(section) {
                case "Projects" -> "boards.length";
                case "Issues" -> "owner || boards.length";
                case "Runs" -> "owner && boards.length";
                default -> "owner";
            };
            nav.add(new NgIf<>(show).add(button));
        }
        var top=box("topline").add(nav);
        var heading=box("crumb").add(new WaButton<>("← Projects").addAttribute("(click)","back()"))
            .add(text("name","{{board.project ? '#' + board.project + ' · ' : ''}}{{board.title}}")).add(status("board"));
        top.add(new NgIf<>("board").add(heading));
        top.add(new NgIf<>("!board && section === 'Issues' && projectQuery").add(box("crumb")
            .add(new WaButton<>("← Projects").addAttribute("(click)","back()"))
            .add(text("name","Projects matching “{{projectQuery}}”"))));
        return top;
    }

    private DivSimple<?> toolbar() {
        var bar = box("tools").setTag("aside").addAttribute("aria-label","Filters");
        bar.add(box("tile-top").add(text("name","Filters"))
            .add(new WaButton<>("Reset").addAttribute("(click)","resetFilters()")));
        bar.add(new MonitorRange());
        bar.add(new WaInput<>().addAttribute("aria-label","Search history").addAttribute("placeholder","Search history…")
            .addAttribute("[ngModel]","query").addAttribute("(ngModelChange)","query = $event; filter()"));

        var filters = box("dimensions");
        var project = new NgIf<>("section === 'Projects'");
        project.add(choice("groupBy","Group by","[{key:'',text:'Project'},{key:'organization',text:'Organization'},{key:'repository',text:'Repository'}]"));
        var states = "[{key:'',text:'All'},{key:'OPEN',text:'Open'},{key:'CLOSED',text:'Closed'}]";
        filters.add(new NgIf<>("!board").add(choice("projectState","Project state",states)));
        filters.add(choice("issueState","Issue state",states));
        filters.add(new NgIf<>("!board").add(dimension("organization","Organization","organizations")));
        filters.add(new NgIf<>("!board?.repo").add(dimension("repository","Repository","repositories")));
        project.add(toggle("Active only","activeOnly")
            .addAttribute("(click)","activeOnly = !activeOnly; filter()"));
        filters.add(project);
        filters.add(new NgIf<>("section === 'Issues'").add(choice("issueGroup","Group by",
            "[{key:'',text:'None'},{key:'organization',text:'Organization'},{key:'repository',text:'Repository'}]")));
        bar.add(new NgIf<>("archive").add(filters));
        var runtime = box("runtime-filters").add(choice("projectState","Project state",states));
        runtime.add(new NgIf<>("section !== 'Poll audits'").add(choice("issueState","Issue state",states)));
        bar.add(new NgIf<>("boards.length && !archive").add(runtime));
        bar.add(new NgIf<>("!archive").add(toggle("Failed only","failures")
            .addAttribute("(click)","failures = !failures; filter()")));
        return bar;
    }

    private DivSimple<?> choice(String field, String label, String options) {
        var select=box("filter").setTag("select").addAttribute("aria-label",label)
            .addAttribute("[ngModel]",field).addAttribute("(ngModelChange)",field+" = $event; filter()");
        select.add(new NgFor<>("v",options,"v.key").add(text("choice","{{v.text}}")
            .setTag("option").addAttribute("[value]","v.key")));
        return text("control",label).setTag("label").setRenderTextBeforeChildren(true).add(select);
    }

    private DivSimple<?> dimension(String field, String label, String values) {
        var select=box("filter").setTag("select").addAttribute("aria-label",label)
            .addAttribute("[ngModel]",field).addAttribute("(ngModelChange)",field+" = $event; "+
                (field.equals("organization") ? "repository = ''; " : "")+"filter()");
        select.add(text("choice","All").setTag("option").addAttribute("[value]","''"));
        select.add(new NgFor<>("v",values,"v").add(text("choice",field.equals("repository") ? "{{repositoryLabel(v)}}" : "{{v}}").setTag("option").addAttribute("[value]","v")));
        return text("control",label).setTag("label").setRenderTextBeforeChildren(true).add(select);
    }

    private DivSimple<?> charts() {
        var graph=box("graph");
        graph.add(box("tile-top").add(text("name","{{chart.title}}")).add(text("amount","{{chart.summary}}")));
        graph.add(new NgIf<>("chart.available").add(new WaChart<>().setConfig("chart.config")
            .addAttribute("[attr.aria-label]","chart.title").addAttribute("[withoutAnimation]","true")));
        graph.add(new NgIf<>("!chart.available").add(text("sub","No amounts recorded for this selection.")));
        return box("insights").add(box("graphs").add(new NgFor<>("chart","trends","chart.title").add(graph)))
            .add(text("sub","{{trends[0]?.interval}} · {{totals.measured}} timed attempts or model calls · Known amounts only. — means unavailable."))
            .add(new NgIf<>("totals.estimates").add(text("sub","Est. includes estimates for {{totals.estimates}} records. Missing amounts use standard Codex credits and short-context API prices where available.")));
    }

    private DivSimple<?> projects() {
        var panel = box("project-list");
        panel.add(toggle("All filtered projects","!focus").addAttribute("(click)","chooseProject(null)"));
        panel.add(text("sub","Issue counts cover the selected dates. Use Active only to hide projects with no activity."));
        var group = box("project-group");
        group.add(text("overline","{{group.key}} · {{group.items.length}}"));
        var tile=box("project-tile").setTag("button").addAttribute("(click)","chooseProject(b)").addAttribute("[attr.aria-pressed]","focus?.key === b.key");
        tile.add(box("tile-top").add(text("sub","{{b.owners || b.organization}}{{b.project ? ' / #' + b.project : ''}}")).add(status("b")));
        tile.add(new NgIf<>("b.hasPrivate || b.private").add(text("restricted","{{b.private ? 'Private project' : ''}} {{b.hasPrivate ? '· Private repositories' : ''}}")));
        tile.add(text("project-name","{{b.title}}"));
        tile.add(box("ratio").add(box("closed-fill").addAttribute("[style.width.%]","b.percent")));
        tile.add(box("tile-footer").add(text("sub","{{b.open}} open · {{b.closed}} closed"))
            .add(text("action","{{b.matching}} {{b.matching === 1 ? 'issue' : 'issues'}} →")));
        tile.add(box("tile-stats")
            .add(fact("Agent time","elapsed(b.stats.seconds)")).add(fact("Errors","b.stats.errors"))
            .add(fact("Tokens","number(b.stats.tokens)")).add(fact("AIC","amount(b.stats,'aic')"))
            .add(fact("USD","amount(b.stats,'usd')")).add(fact("Blocked","b.stats.blocked")));
        group.add(box("tiles").add(new NgFor<>("b","group.items","b.id").add(tile)));
        panel.add(new NgFor<>("group","groups","group.key").add(group));
        var detail=box("project-focus");
        detail.add(box("tile-top").add(text("title","{{focus?.title || 'All filtered projects'}}").setTag("h2"))
            .add(new NgIf<>("focus").add(status("focus")))
            .add(new WaButton<>("View issues").addAttribute("(click)","openBoard(focus)")));
        detail.add(new NgIf<>("focus?.repo").add(text("sub","{{repositoryLabel(focus.repo)}}")));
        detail.add(charts());
        detail.add(text("overline","Recently updated issues"));
        var shortcut=box("shortcut").setTag("button").addAttribute("(click)","openBoard(focus,r.issue)")
            .add(text("name","{{r.title}}")).add(status("r")).add(text("sub","{{r.issue}} {{r.visibility === 'PRIVATE' ? '· Private' : ''}}"));
        detail.add(new NgFor<>("r","preview","r.node").add(shortcut));
        detail.add(new NgIf<>("!preview.length").add(text("sub","No issues in this range.")));
        return box("project-browser").add(panel).add(detail);
    }

    private DivSimple<?> records() {
        var list = box("records");
        list.add(text("overline","{{section}} · {{rows.length}}").addAttribute("aria-live","polite"));
        var row = box("record").setTag("button").addAttribute("(click)","select(r)")
            .addAttribute("[attr.aria-pressed]","selected.id === r.id");
        row.add(text("name","{{title(r)}}")).add(status("r"));
        row.add(new NgIf<>("r.visibility === 'PRIVATE'").add(text("restricted","Private repository")));
        row.add(new NgIf<>("r.node").add(text("issue-title","{{r.title}}")));
        row.add(text("sub","{{time(r.ts)}} · {{r.orchestrator}}"));
        list.add(box("scroll").add(new NgFor<>("r","rows","r.id")
            .add(new NgIf<>("r.group").add(text("group-name","{{r.group}}"))).add(row)));
        return list;
    }

    private DivSimple<?> fact(String label, String expression) {
        return box("fact").add(text("sub",label)).add(text("datum","{{"+expression+"}}"));
    }

    private DivSimple<?> projectHistory() {
        var panel = box("archive");
        panel.add(new NgIf<>("selected.visibility === 'PRIVATE'").add(text("restricted","Private repository")));
        panel.add(text("title","{{selected.title}}").setTag("h3"));
        panel.add(text("sub","{{selected.status || selected.state}} · {{selected.entries}} history entries {{selected.archived ? '· Archived' : ''}}"));
        panel.add(new NgIf<>("!evidence").add(text("sub","{{workError || 'Loading history…'}}").addAttribute("role","status")));
        var details = new NgIf<>("evidence");
        var description=box("brief");
        description.add(box("tile-top").add(text("name","Issue description"))
            .add(new WaButton<>("{{sourceMode ? 'Preview' : 'Source'}}").addAttribute("(click)","sourceMode = !sourceMode")));
        description.add(new WaMarkdown<>().addClass("markdown").addAttribute("[hidden]","sourceMode"));
        description.add(new NgIf<>("sourceMode").add(text("body","{{evidence.body}}").setTag("pre")));
        details.add(description);
        details.add(text("overline","Work history · Newest first"));
        var work = box("work");
        work.add(text("name","{{workTitle(e)}}"));
        work.add(text("sub","{{time(e.createdAt)}} · {{e.author?.login || e.actor?.login || 'GitHub'}}"));
        work.add(new NgIf<>("e.body").add(text("body","{{e.body}}")));
        work.add(new NgIf<>("workLink(e)").add(text("link","View source ↗").setTag("a")
            .addAttribute("[href]","workLink(e)").addAttribute("target","_blank").addAttribute("rel","noopener noreferrer")));
        details.add(box("timeline").add(new NgFor<>("e","evidence.work","e.id").add(work))
            .add(text("sub","Opened {{time(evidence.created)}} · {{evidence.author || 'GitHub'}}")));
        panel.add(details);
        return panel;
    }

    private WaCard<?> detail() {
        var card = new WaCard<>().addClass("detail");
        card.add(box("caption").add(text("title","{{title(selected)}}").setTag("h2")).add(status("selected")));
        card.add(text("sub","{{selected.organization}}{{selected.project ? ' / Project ' + selected.project : ''}} · {{selected.orchestrator}} · {{time(selected.ts)}}"));
        card.add(new NgIf<>("issueUrl(selected.issue)").add(text("link","View {{selected.issue}} on GitHub ↗")
            .setTag("a").addAttribute("[href]","issueUrl(selected.issue)").addAttribute("target","_blank").addAttribute("rel","noopener noreferrer")));
        card.add(new NgIf<>("selected.node").add(projectHistory()));
        card.add(new NgIf<>("!selected.node").add(fact("Run","selected.run_id")));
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
            .add(fact("AIC","amount(selected,'aic')")).add(fact("Cost","amount(selected,'usd')")).add(fact("Source","selected.cost_source ?? '—'"))
            .add(fact("Effort","selected.effort ?? '—'"))));
        card.add(new NgIf<>("!selected.node").add(text("overline","{{section === 'Issues' ? 'Issue history' : 'Run activity'}} · Newest first")));
        var line = box("event").add(box("mark")).add(box("description")
            .add(text("name","{{e.kind || e.state}} · {{e.agent || e.issue || e.orchestrator}}"))
            .add(text("sub","{{time(e.ts)}} · {{e.state}}")));
        line.add(new NgIf<>("e.kind").add(new WaButton<>("Inspect").addAttribute("(click)","inspect(e)")));
        card.add(new NgIf<>("!selected.node").add(box("timeline").add(new NgFor<>("e","timeline","e.id").add(line))));
        return card;
    }
}
