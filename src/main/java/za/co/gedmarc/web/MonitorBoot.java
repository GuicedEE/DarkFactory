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
        const source = this.section==='Issues' ? this.issues : this.section==='Calls' ? this.calls : this.polls;
        const kind = this.section === 'Calls' && this.mix.find(m=>m.kind===this.query.trim().toUpperCase());
        this.rows = source.filter(r => (!kind || r.kind===kind.kind) && (!this.failures || r.state==='FAILED') &&
            [r.issue,r.kind,r.state,r.organization,r.project,r.orchestrator,r.model,r.agent,r.run_id,r.id,r.exception]
                .join(' ').toLowerCase().includes(this.query.trim().toLowerCase()));
        this.select((keep && this.rows.find(r=>r.id===this.selected?.id)) || this.rows[0]);
    }

    select(r:any) {
        this.selected = r;
        this.timeline = !r ? [] : [...this.events,...this.calls]
            .filter(e=>this.section==='Issues' ? e.issue===r.issue :
                e.run_id===r.run_id || e.scan===r.run_id || e.run_id===r.scan)
            .sort((a,b)=>Date.parse(b.ts)-Date.parse(a.ts));
    }

    inspect(c:any) {
        this.open('Calls');
        this.select(c);
    }

    title(r:any) {
        if (this.section==='Issues') return r.issue;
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
