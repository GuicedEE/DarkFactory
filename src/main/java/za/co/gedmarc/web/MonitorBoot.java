package za.co.gedmarc.web;

import com.jwebmp.core.base.angular.client.annotations.angular.NgComponent;
import com.jwebmp.core.base.angular.client.annotations.functions.NgOnInit;
import com.jwebmp.core.base.angular.client.annotations.references.NgImportReference;
import com.jwebmp.core.base.angular.client.annotations.structures.NgField;
import com.jwebmp.core.base.angular.client.annotations.structures.NgMethod;
import com.jwebmp.core.base.angular.client.services.interfaces.INgComponent;
import com.jwebmp.core.base.html.DivSimple;

@NgComponent("dark-factory-monitor")
@NgImportReference(value="inject", reference="@angular/core")
@NgImportReference(value="ChangeDetectorRef", reference="@angular/core")
@NgImportReference(value="FormsModule", reference="@angular/forms")
@com.jwebmp.core.base.angular.client.annotations.references.NgImportModule("FormsModule")
@NgField("""
    private cd = inject(ChangeDetectorRef);
    busy = false;
    error = '';
    updated = '';
    section = 'Issues';
    query = '';
    failures = false;
    events: any[] = [];
    calls: any[] = [];
    polls: any[] = [];
    issues: any[] = [];
    metrics: any[] = [];
    mix: {kind:string,count:number}[] = [];
    rows: any[] = [];
    selected: any;
    timeline: any[] = [];
    projects: any[] = [];
    boards: any[] = [];
    board = '';
    projectMetrics: any[] = [];
    evidence: any;
    workError = '';
    private pending?: AbortController;
    """)
@NgOnInit("this.refresh();")
@NgMethod("""
    async refresh() {
        if (this.busy) return;
        this.busy = true;
        this.error = '';
        try {
            const response = await fetch('/api/monitor/history', {cache:'no-store', signal:AbortSignal.timeout(15000)});
            if (response.status === 403) {
                this.error = 'History access is disabled on this server.';
                return;
            }
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (response.headers.has('X-GitHub-History')) {
                const index = await fetch('/api/monitor/projects', {cache:'no-store',signal:AbortSignal.timeout(15000)});
                if (!index.ok) throw new Error();
                this.projects = await index.json();
                this.boards = Array.from(new Map(this.projects.map(r=>[r.project,r])).values())
                    .sort((a,b)=>b.project-a.project);
                if (!this.updated && this.projects.length) this.section = 'Projects';
            }
            this.events = data.events;
            this.calls = data.calls;
            this.polls = this.events.filter(e => !e.issue && ['SCANNED','FAILED'].includes(e.state));
            const latest = new Map<string, any>();
            for (const e of [...this.events, ...this.calls]) {
                if (e.issue && !latest.has(e.issue)) latest.set(e.issue,e);
            }
            this.issues = [...latest.values()].sort((a,b)=>Date.parse(b.ts)-Date.parse(a.ts));
            const counts = new Map<string,number>();
            for (const c of this.calls) counts.set(c.kind,(counts.get(c.kind) || 0)+1);
            this.mix = Array.from(counts,([kind,count])=>({kind,count})).sort((a,b)=>b.count-a.count);
            const priced = this.calls.filter(c => c.cost_usd != null);
            const failed = this.calls.filter(c => c.state === 'FAILED').length;
            this.metrics = [
                {icon:'code-branch', label:'Issues touched', value:this.issues.length, hint:this.events.length+' recorded events'},
                {icon:'wave-pulse', label:'Calls', value:this.calls.length, hint:failed+' failed'},
                {icon:'satellite-dish', label:'Board polls', value:this.polls.length, hint:this.polls.filter(p => p.state==='SCANNED').length+' successful'},
                {icon:'coins', label:'Known cost', value:priced.length ? this.money(priced.reduce((s,c)=>s+c.cost_usd,0)) : '—', hint:priced.length+' calls priced'}
            ];
            this.filter(true);
            this.updated = new Date().toLocaleTimeString();
        } catch {
            this.error = 'History unavailable. Check the connection and retry.';
        } finally {
            this.busy = false;
            this.cd.markForCheck();
        }
    }

    money(n:number) {
        return n == null ? '—' : n.toLocaleString('en-US',{style:'currency', currency:'USD', maximumFractionDigits:5});
    }

    time(ts:string) { return new Date(ts).toLocaleString(); }

    open(section:string, query='') {
        this.section = section;
        this.failures = false;
        this.query = query;
        this.filter();
    }

    filter(keep=false) {
        const scoped = this.projects.filter(r=>!this.board || String(r.project)===this.board);
        const distinct = Array.from(new Map(scoped.map(r=>[r.node,r])).values());
        this.projectMetrics = [
            {icon:'code-branch',label:'Issues',value:distinct.length,hint:scoped.length+' board entries'},
            {icon:'folder-open',label:'Open',value:distinct.filter(r=>r.state==='OPEN').length,hint:'GitHub issue state'},
            {icon:'circle-check',label:'Closed',value:distinct.filter(r=>r.state==='CLOSED').length,hint:'Includes unplanned closures'},
            {icon:'clock-rotate-left',label:'History',value:distinct.reduce((n,r)=>n+r.entries,0),hint:'Comments and events'}
        ];
        const source = this.section==='Projects' ? scoped : this.section==='Issues' ? this.issues : this.section==='Calls' ? this.calls : this.polls;
        const kind = this.section === 'Calls' && this.mix.find(m=>m.kind===this.query.trim().toUpperCase());
        this.rows = source.filter(r => (!kind || r.kind===kind.kind) && (!this.failures || r.state==='FAILED') &&
            [r.issue,r.title,r.status,r.kind,r.state,r.organization,r.project,r.orchestrator,r.model,r.agent,r.run_id,r.id,r.exception]
                .join(' ').toLowerCase().includes(this.query.trim().toLowerCase()));
        this.select((keep && this.rows.find(r=>r.id===this.selected?.id)) || this.rows[0]);
    }

    select(r:any) {
        this.pending?.abort();
        this.selected = r;
        this.evidence = null;
        this.workError = '';
        if (r?.node) {
            this.pending = new AbortController();
            this.loadWork(r.node,this.pending.signal);
        }
        this.timeline = !r ? [] : [...this.events,...this.calls]
            .filter(e=>this.section==='Issues' ? e.issue===r.issue :
                e.run_id===r.run_id || e.scan===r.run_id || e.run_id===r.scan)
            .sort((a,b)=>Date.parse(b.ts)-Date.parse(a.ts));
    }

    async loadWork(node:string, signal:AbortSignal) {
        try {
            const res = await fetch('/api/monitor/projects?issue='+encodeURIComponent(node),
                {cache:'no-store',signal:AbortSignal.any([signal,AbortSignal.timeout(15000)])});
            if (!res.ok) throw new Error();
            const detail = await res.json();
            if (!signal.aborted) this.evidence = detail;
        } catch {
            if (!signal.aborted) this.workError = 'Could not load issue history. Select the issue again to retry.';
        } finally {
            if (!signal.aborted) this.cd.markForCheck();
        }
    }

    workTitle(e:any) {
        const ref = e.commit || e.closer || e.source || e.subject;
        if (ref?.oid) return 'Commit '+ref.oid.slice(0,10)+' · '+ref.messageHeadline;
        if (ref?.title) return (ref.__typename==='PullRequest' ? 'Pull request' : 'Related issue')+' · '+ref.title;
        return e.kind==='Comment' ? 'Comment' : e.kind.replace('Event','');
    }

    workLink(e:any) {
        const url = (e.commit || e.closer || e.source || e.subject || e).url;
        return url?.startsWith('https://github.com/') ? url : '';
    }

    inspect(c:any) {
        this.open('Calls');
        this.select(c);
    }

    title(r:any) {
        if (r.node || this.section==='Issues') return r.issue;
        if (this.section==='Calls') return r.kind+' · '+(r.agent || r.issue || r.orchestrator);
        return r.organization+' / Project '+r.project;
    }

    issueUrl(issue:string) {
        return /^[a-zA-Z0-9_.-]+\\/[a-zA-Z0-9_.-]+#[0-9]+$/.test(issue)
            ? 'https://github.com/'+issue.replace('#','/issues/') : '';
    }
    """)
public final class MonitorBoot extends DivSimple<MonitorBoot> implements INgComponent<MonitorBoot> {
    public MonitorBoot() {
        add(new MonitorPage());
        setTag("ng-container");
    }
}
