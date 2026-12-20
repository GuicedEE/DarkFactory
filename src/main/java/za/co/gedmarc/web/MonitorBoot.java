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
@NgImportReference(value="DomSanitizer", reference="@angular/platform-browser")
@NgImportReference(value="SecurityContext", reference="@angular/core")
@NgField(MonitorExecution.FIELDS + MonitorConsole.FIELDS + MonitorRange.FIELDS + MonitorInsights.FIELDS + """
    private cd = inject(ChangeDetectorRef);
    owner=false;
    signedIn=false;
    account='';
    signing=false;
    loginOpen=false;
    loginError='';
    previousOrg='';
    private visibility=new Map<string,string>();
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
    groups: any[] = [];
    board: any;
    groupBy = '';
    organization = '';
    repository = '';
    organizations: string[] = [];
    repositories: string[] = [];
    projectState = '';
    issueState = '';
    activeOnly = false;
    issueGroup = '';
    previousRepo = '';
    projectQuery = '';
    allEvents: any[] = [];
    allCalls: any[] = [];
    get archive() { return this.section==='Projects' || (this.section==='Issues' && this.boards.length>0); }
    projectMetrics: any[] = [];
    evidence: any;
    workError = '';
    private pending?: AbortController;
    """)
@NgOnInit("new BroadcastChannel('factory-access').onmessage=()=>location.reload(); this.refresh(); this.activity(); this.pulseTimer=setInterval(()=>this.activity(),10000);")
@com.jwebmp.core.base.angular.client.annotations.functions.NgOnDestroy("clearInterval(this.pulseTimer);")
@NgMethod(MonitorExecution.METHODS + MonitorConsole.METHODS + MonitorRange.METHODS + MonitorInsights.METHODS + """
    async authenticate(input?:HTMLInputElement,username='') {
        if (this.signing) return;
        this.signing=true;
        this.loginError='';
        try {
            const response=await fetch('/api/monitor/'+(input?'login':'logout'),{
                method:'POST',headers:{'Content-Type':'application/json'},cache:'no-store',
                body:JSON.stringify(input ? {username,password:input.value} : {}),signal:AbortSignal.timeout(10000)
            });
            if (!response.ok || !(input?['member','owner']:['guest']).includes(await response.text())) throw new Error();
            new BroadcastChannel('factory-access').postMessage('reload');
            location.reload();
        } catch {
            this.loginError=input?'Sign-in failed. Check your username and password.':'Sign-out failed. Please retry.';
        } finally {
            if (input) input.value='';
            this.signing=false;
            this.cd.markForCheck();
        }
    }

    repositoryLabel(repo:string) {
        const visibility=this.visibility.get(repo);
        return repo+(visibility && visibility!=='PUBLIC' ? ' · '+(visibility==='PRIVATE'?'Private':visibility) : '');
    }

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
            const role=response.headers.get('X-Monitor-Role');
            const owner=role==='owner';
            const account=response.headers.get('X-Monitor-User') || '';
            const signedIn=owner || role==='member';
            const remote=signedIn && response.headers.get('X-Board-Admin')==='enabled';
            const administrator=remote || (owner && response.headers.get('X-Monitor-Admin')==='enabled');
            if (this.updated && (account!==this.account || owner!==this.owner || signedIn!==this.signedIn ||
                remote!==this.remote || administrator!==this.administrator)) {
                location.reload();
                return;
            }
            this.remote=remote;
            this.administrator=administrator;
            this.account=account;
            this.signedIn=signedIn;
            if (!this.updated && signedIn) {
                // Discard the rendered private snapshot when the session can have expired.
                setTimeout(()=>location.reload(),1800000);
                window.addEventListener('pageshow',e=>{ if (e.persisted) location.reload(); });
            }
            this.owner=owner;
            const data = await response.json();
            if (response.headers.has('X-GitHub-History')) {
                const index = await fetch('/api/monitor/projects', {cache:'no-store',signal:AbortSignal.timeout(15000)});
                if (!index.ok) throw new Error();
                const archive = await index.json();
                this.boards = archive.boards;
                const dated=(r:any)=>({...r,day:this.day(new Date(r.ts))});
                this.reports=(archive.reports || []).map((r:any)=>this.price(dated(r),true));
                this.execution=(archive.execution || []).map((r:any)=>this.price(dated(r)));
                this.projects = archive.issues.map((r:any)=>({...r,boardOrg:r.board_org??r.organization,organization:r.repository.split('/')[0],
                    days:[r.created,r.closed,r.ts,...r.activity].filter(Boolean).map(t=>this.day(new Date(t))),
                    workDays:r.activity.map((t:string)=>this.day(new Date(t)))}));
                this.organizations = [...new Set<string>(this.projects.map(b=>b.organization))].sort();
                this.visibility=new Map(this.projects.map(r=>[r.repository,r.visibility]));
                if (!this.updated && this.boards.length) this.section = 'Projects';
            }
            this.allEvents=data.events;
            this.allCalls=data.calls.map((r:any)=>this.price(r));
            for (const r of [...this.allEvents,...this.allCalls]) {
                r.day=this.day(new Date(r.ts));
                this.floor=Math.min(this.floor,r.day);
            }
            for (const r of [...this.reports,...this.execution]) this.floor=Math.min(this.floor,r.day);
            for (const r of this.projects) this.floor=Math.min(this.floor,...r.days);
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
        this.focus=undefined;
        this.section=section;
        this.failures=false;
        this.query=query;
        this.board=undefined;
        this.projectQuery='';
        this.filter();
    }

    openBoard(b:any, issue='') {
        this.projectQuery=this.query;
        this.previousRepo=this.repository;
        this.previousOrg=this.organization;
        if (b?.org) this.organization=b.org;
        this.query=issue;
        this.board=b;
        if (b?.repo) this.repository=b.repo;
        this.section='Issues';
        this.filter();
        document.querySelector('.factory .sections')?.scrollIntoView({block:'start'});
    }

    back() {
        this.section='Projects';
        this.board=undefined;
        this.query=this.projectQuery;
        this.repository=this.previousRepo;
        this.organization=this.previousOrg;
        this.filter();
    }

    resetFilters() {
        this.organization=this.repository=this.query=this.projectState=this.issueState=this.groupBy=this.issueGroup='';
        this.focus=undefined;
        this.activeOnly=this.failures=false;
        this.board=undefined;
        this.projectQuery='';
        this.preset('3M');
    }

    runtime() {
        const projects=new Set(this.boards.filter(b=>b.state===this.projectState).map(b=>b.organization+'/'+b.project));
        const issues=new Set(this.projects.filter(r=>r.state===this.issueState).map(r=>r.issue));
        const matches=(r:any)=>(!this.projectState || projects.has(r.organization+'/'+r.project))
            && (this.section==='Poll audits' || !this.issueState || issues.has(r.issue));
        const events=this.allEvents.filter(matches), calls=this.allCalls.filter(matches);
        this.histogram([...events,...calls].map(r=>r.day));
        this.events=events.filter(r=>this.inside(r.day));
        this.calls=calls.filter(r=>this.inside(r.day));
        this.polls = this.events.filter(e => !e.issue && ['SCANNED','FAILED'].includes(e.state));
        const latest = new Map<string, any>();
        for (const e of [...this.events, ...this.calls]) {
            if (e.issue && !latest.has(e.issue)) latest.set(e.issue,e);
        }
        this.issues = [...latest.values()].sort((a,b)=>Date.parse(b.ts)-Date.parse(a.ts));
        const counts = new Map<string,number>();
        for (const c of this.calls) counts.set(c.kind,(counts.get(c.kind) || 0)+1);
        this.mix = Array.from(counts,([kind,count])=>({kind,count})).sort((a,b)=>b.count-a.count);
    }

    runtimeTotals() {
        const ids=new Set(this.rows.map(r=>r.issue));
        const polls=this.section==='Poll audits';
        const calls=this.section==='Calls' ? this.rows : polls ? [] : this.calls.filter(r=>ids.has(r.issue));
        const events=polls ? this.rows : this.section==='Calls' ? [] : this.events.filter(r=>ids.has(r.issue));
        const failures=new Set<string>();
        const entries=[...events,...calls].map(r=>{
            const failed=r.state==='FAILED' && !failures.has(r.run_id);
            if (failed) failures.add(r.run_id);
            return {day:r.day,failed,aic:r.aic,usd:r.usd,aicEstimated:r.aicEstimated,usdEstimated:r.usdEstimated,
                seconds:r.kind==='MODEL' && r.ms!=null ? r.ms/1000 : null,
                tokens:r.tokens_in==null || r.tokens_out==null ? null :
                    r.tokens_in+r.tokens_out+(r.cached??0)+(r.cache_write??0)};
        });
        this.plot([],entries,true);
        const priced = calls.filter(c => c.usd != null);
        const failed = calls.filter(c => c.state === 'FAILED').length;
        const audits=polls ? events : this.polls;
        this.metrics = [
            {icon:'code-branch', label:'Issues touched', value:new Set([...events,...calls].map(r=>r.issue).filter(Boolean)).size, hint:events.length+' recorded events'},
            {icon:'wave-pulse', label:'Calls', value:calls.length, hint:failed+' failed'},
            {icon:'satellite-dish', label:'Board polls', value:audits.length, hint:audits.filter(p => p.state==='SCANNED').length+' successful'},
            {icon:'coins', label:'Cost in USD', value:this.amount(this.totals,'usd'), hint:priced.length+' priced · '+this.amount(this.totals,'aic')+' AIC'}
        ];
    }

    archiveRows() {
        const orgMatches=(r:any)=>!this.organization || this.organization===r.organization;
        this.repositories=[...new Set<string>(this.projects.filter(orgMatches).map(r=>r.repository))].sort();
        const matches=(r:any)=>!this.repository || r.repository===this.repository;
        const scope=this.projects.filter(r=>orgMatches(r) && matches(r));
        const runtimeDays=new Map<string,number[]>();
        for(const r of this.execution) {
            const key=r.organization+'/'+r.project+'/'+r.issue;
            if (!runtimeDays.has(key)) runtimeDays.set(key,[]);
            runtimeDays.get(key)!.push(r.day);
        }
        for (const r of scope) r.factoryDays=runtimeDays.get(r.boardOrg+'/'+r.project+'/'+r.issue) || [];
        const byProject=new Map<string,any[]>();
        for(const r of scope) {
            const key=r.boardOrg+'/'+r.project;
            if (!byProject.has(key)) byProject.set(key,[]);
            byProject.get(key)!.push(r);
        }
        const q=this.query.trim().toLowerCase();
        const listing=this.section==='Projects';
        const boards=this.boards.filter(b=>(!this.board || b.id===this.board.id)
            && ('#'+b.project+' '+b.title+' '+b.organization).toLowerCase().includes(listing?q:this.projectQuery.trim().toLowerCase()))
            .map(b=>({...b,items:byProject.get(b.organization+'/'+b.project) || []}))
            .filter(b=>(!this.repository && !this.organization) || b.items.length);
        const openFirst=(a:any,b:any)=>Number(b.state==='OPEN')-Number(a.state==='OPEN');
        const unique=(items:any[])=>Array.from(new Map(items.map(r=>[r.node,r])).values());
        const inPeriod=(r:any)=>[...r.days,...r.factoryDays].some((d:number)=>this.inside(d));
        const issueMatches=(r:any)=>!this.issueState || r.state===this.issueState;
        const visible=boards.filter(b=>!this.projectState || b.state===this.projectState);
        const candidates=unique(visible.flatMap(b=>b.items));
        const unassigned=!this.organization && !this.repository && !this.issueState && (listing || !q);
        this.histogram(candidates.filter(issueMatches).flatMap(r=>Array.from(new Set<number>([...r.days,...r.factoryDays]))));
        const summary=(b:any,items:any[])=>{
            const active=items.filter(inPeriod);
            const open=active.filter(r=>r.state==='OPEN').length;
            return {...b,items,count:active.length,open,closed:active.length-open,matching:active.filter(issueMatches).length,
                percent:active.length ? Math.round(100*(active.length-open)/active.length) : 0};
        };
        const summaries=boards.map(b=>summary(b,b.items))
            .filter(b=>!this.activeOnly || b.count>0)
            .filter(b=>!this.issueState || b.items.some((r:any)=>inPeriod(r) && issueMatches(r)));
        const current=summaries.filter(b=>!this.projectState || b.state===this.projectState);
        const distinct=unique(current.flatMap(b=>b.items).filter(inPeriod));
        if (listing) {
            const actual=summaries.filter(b=>b.id!=='other');
            const open=actual.filter(b=>b.state==='OPEN').length;
            this.projectMetrics=[
                {icon:'folder-open',label:'Projects',value:actual.length,hint:current.filter(b=>b.id!=='other').length+' shown'},
                {icon:'wave-pulse',label:'Open projects',value:open,hint:'Current board state'},
                {icon:'circle-check',label:'Closed projects',value:actual.length-open,hint:'Current board state'},
                {icon:'code-branch',label:'Active issues',value:distinct.filter(issueMatches).length,hint:'Unique in selected dates'}
            ];
            const grouped=new Map<string,any[]>();
            current.sort(openFirst);
            for(const b of current) {
                const dimension=this.groupBy;
                const keys:string[]=dimension && b.items.length
                    ? Array.from(new Set<string>(b.items.map((r:any)=>r[dimension])))
                    : [dimension ? 'No '+dimension : 'All projects'];
                for(const key of keys) {
                    const part=dimension && b.items.length
                        ? {...summary(b,b.items.filter((r:any)=>r[dimension]===key)),
                            ...(dimension==='repository'?{repo:key}:{org:key})} : b;
                    part.owners=Array.from(new Set(part.items.map((r:any)=>r.organization))).join(', ');
                    part.hasPrivate=part.items.some((r:any)=>r.visibility==='PRIVATE');
                    if ((this.activeOnly && !part.count) || (this.issueState && !(this.issueState==='OPEN'?part.open:part.closed))) continue;
                    part.stats=this.statistics(this.observations(part.items.filter(issueMatches),[part],unassigned && !part.repo && !part.org));
                    part.key=part.id+'|'+(part.repo || part.org || '');
                    if (!grouped.has(key)) grouped.set(key,[]);
                    grouped.get(key)!.push(part);
                }
            }
            this.groups=Array.from(grouped,([key,items])=>({key:this.groupBy==='repository'?this.repositoryLabel(key):key,items})).sort((a,b)=>a.key.localeCompare(b.key));
            this.focus=this.groups.flatMap(g=>g.items).find(b=>b.key===this.focus?.key);
            const scoped=this.focus ? this.focus.items.filter(issueMatches) : current.flatMap(b=>b.items).filter(issueMatches);
            this.preview=unique(scoped.filter(inPeriod)).sort((a,b)=>openFirst(a,b)||Date.parse(b.ts)-Date.parse(a.ts)).slice(0,5);
            this.plot(scoped,this.observations(scoped,this.focus ? [this.focus] : current,unassigned && !this.focus?.repo && !this.focus?.org));
            return current;
        }
        const results=distinct.filter(r=>[r.issue,r.title,r.orchestrator,r.status,r.project,r.state].join(' ').toLowerCase().includes(q));
        const shown=results.filter(issueMatches).map(r=>({...r,entries:r.workDays.filter((d:number)=>this.inside(d)).length}));
        const open=results.filter(r=>r.state==='OPEN').length;
        this.projectMetrics=[
            {icon:'code-branch',label:'Active issues',value:results.length,hint:shown.length+' shown'},
            {icon:'folder-open',label:'Open issues',value:open,hint:'Current issue state'},
            {icon:'circle-check',label:'Closed issues',value:results.length-open,hint:'Current issue state'},
            {icon:'clock-rotate-left',label:'History',value:shown.reduce((n,r)=>n+r.entries,0),hint:'Comments and events'}
        ];
        shown.sort(openFirst);
        if (this.issueGroup) {
            const key=(r:any)=>r[this.issueGroup] as string;
            shown.sort((a,b)=>key(a).localeCompare(key(b)));
            shown.forEach((r,i)=>r.group=(!i || key(r)!==key(shown[i-1])) ? key(r) : '');
        }
        const nodes=new Set(shown.map(s=>s.node));
        const scoped=current.flatMap(b=>b.items).filter(r=>nodes.has(r.node));
        this.plot(scoped,this.observations(scoped,current,unassigned));
        return shown;
    }

    filter(keep=false) {
        if (this.archive) {
            this.rows=this.archiveRows();
            this.select(this.section==='Projects' ? undefined :
                (keep && this.rows.find(r=>r.id===this.selected?.id)) || this.rows[0]);
            return;
        }
        this.runtime();
        const source = this.section==='Calls' ? this.calls : this.section==='Poll audits' ? this.polls : this.issues;
        const kind = this.section === 'Calls' && this.mix.find(m=>m.kind===this.query.trim().toUpperCase());
        this.rows = source.filter(r => (!kind || r.kind===kind.kind) && (!this.failures || r.state==='FAILED') &&
            [r.issue,r.title,r.status,r.kind,r.state,r.organization,r.project,r.orchestrator,r.model,r.agent,r.run_id,r.id,r.exception]
                .join(' ').toLowerCase().includes(this.query.trim().toLowerCase()));
        this.runtimeTotals();
        this.select((keep && this.rows.find(r=>r.id===this.selected?.id)) || this.rows[0]);
    }

    select(r:any) {
        this.pending?.abort();
        this.selected = r;
        this.sourceMode=false;
        this.evidence = null;
        this.workError = '';
        if (r?.node) {
            this.pending = new AbortController();
            this.loadWork(r.node,this.pending.signal);
        }
        this.timeline = !r || r.node ? [] : [...this.events,...this.calls]
            .filter(e=>(this.section==='Issues' || this.section==='Runs') ? e.issue===r.issue :
                e.run_id===r.run_id || e.scan===r.run_id || e.run_id===r.scan)
            .sort((a,b)=>Date.parse(b.ts)-Date.parse(a.ts));
    }

    async loadWork(node:string, signal:AbortSignal) {
        try {
            const res = await fetch('/api/monitor/projects?issue='+encodeURIComponent(node),
                {cache:'no-store',signal:AbortSignal.any([signal,AbortSignal.timeout(15000)])});
            if (!res.ok) throw new Error();
            const detail = await res.json();
            if (signal.aborted) return;
            this.evidence = {...detail,
                work:detail.work.filter((e:any)=>this.inside(this.day(new Date(e.createdAt))))};
            await this.renderDescription(this.evidence);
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
        if (r.node || this.section==='Issues' || this.section==='Runs') return r.issue;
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
