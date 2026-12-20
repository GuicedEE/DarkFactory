package za.co.gedmarc.web;

/** Angular state for the live monitor and the separately authorized administration view. */
final class MonitorConsole {
    static final String FIELDS=HostedBoards.FIELDS+"""
        pulse:any;
        pulseFailed=false;
        pulseTimer:any;
        pulseBusy=false;
        expanded=false;
        panel='';
        saving=false;
        notice='';
        problem='';
        users:any[]=[];
        teams:any[]=[];
        github=false;
        boardOwner='';
        boardNumber:number|null=null;
        editor:any={username:'',create:true,organizations:[]};
        draft:any={kind:'issue',title:'',body:'',target:'',board:''};
        previewing=false;
        receipt:any;
        administrator=false;
        get targets(){return [...new Set<string>(this.projects.map(r=>r.repository))].sort();}
        get grants(){return [...new Set<string>([...this.organizations,...this.editor.organizations])].filter(o=>o!=='*').sort();}
        """;
    static final String METHODS=HostedBoards.METHODS+"""
        async activity() {
            if(this.pulseBusy) return;
            this.pulseBusy=true;
            try {
                const response=await fetch('/api/monitor/activity',{cache:'no-store',signal:AbortSignal.timeout(8000)});
                if (!response.ok) throw new Error();
                const p=await response.json();
                if (!p.hours) return;
                if(this.updated && !this.remote && this.administrator!==p.admin){ location.reload(); return; }
                const max=Math.max(1,...p.hours);
                p.bars=p.hours.map((n:number,i:number)=>({height:n?Math.max(9,100*n/max):4,
                    count:n,label:(i===23?'This hour':(23-i)+'h ago')+' · '+n+' events'}));
                p.count=p.hours.reduce((a:number,b:number)=>a+b,0);
                for(const job of p.tasks || []) job.workers=p.workers.filter((w:any)=>w.run===job.id);
                this.pulse=p;
                if(this.remote && this.panel==='Hosted')this.readRemote();
                this.pulseFailed=false;
            } catch { this.pulseFailed=true; }
            finally { this.pulseBusy=false; this.cd.markForCheck(); }
        }

        async command(action:string,payload?:any) {
            const response=await fetch('/api/monitor/admin/'+action,{
                method:payload?'POST':'GET',cache:'no-store',signal:AbortSignal.timeout(135000),
                headers:{'Content-Type':'application/json','X-Factory-Admin':'1'},
                body:payload?JSON.stringify(payload):undefined
            });
            if(response.status===403){location.reload(); throw new Error();}
            if(!response.ok) {
                const message=await response.json().catch(()=>({}));
                throw new Error(message.error || 'Unable to save. Check the board settings and retry.');
            }
            return response.json();
        }

        applySettings(data:any) {
            this.catalog=data;
            this.users=data.users;
            this.github=data.github;
            const teams=new Map<string,any>();
            for(const b of [...this.boards,...data.teams]){
                if(!b.project) continue;
                const key=b.organization.toLowerCase()+'/'+b.project;
                const old=teams.get(key);
                teams.set(key,{enabled:false,mode:'MONITOR',...old,...b,key,title:old?.title || b.title,
                    organization:old?.organization || b.organization});
            }
            this.teams=[...teams.values()].filter(b=>b.state!=='CLOSED')
                .sort((a,b)=>(Date.parse(b.createdAt)||0)-(Date.parse(a.createdAt)||0)
                    || b.project-a.project || a.key.localeCompare(b.key));
        }

        async manage(tab:string) {
            if (this.saving) return;
            this.editing=null;
            this.panel=this.remote && tab?'Hosted':tab;
            this.problem=this.notice='';
            if(!tab) return;
            if(this.remote){this.remoteDraft=null;this.remoteQuery='';await this.readRemote();return;}
            this.saving=true;
            try { this.applySettings(await this.command('settings')); }
            catch { this.problem='Could not load administration settings.'; }
            finally { this.saving=false; this.cd.markForCheck(); }
        }

        editAccount(u?:any) {
            this.editor=u ? {...u,create:false,organizations:[...u.organizations]} : {username:'',organizations:[],create:true};
            this.problem=this.notice='';
        }
        toggleGrant(org:string) {
            const list=this.editor.organizations;
            this.editor.organizations=list.includes(org) ? list.filter((o:string)=>o!==org) : [...list,org];
        }

        async saveAccount(password:HTMLInputElement) {
            if(this.saving) return;
            this.problem=this.notice='';
            if(!/^[A-Za-z0-9_.-]{1,64}$/.test(this.editor.username) ||
                ((password.value || this.editor.create) && (password.value.length<15 || password.value.length>128))){
                this.problem='Enter a username and use 15–128 characters for a new password.'; return;
            }
            this.saving=true;
            try {
                const result=await this.command('users',{...this.editor,password:password.value});
                this.users=result.users;
                const name=this.editor.username;
                this.editAccount(this.users.find(u=>u.username===name));
                this.notice='Saved '+name+'. Changes apply on the next request.';
                if(name===this.account && password.value) location.reload();
            } catch {this.problem='Account was not saved. Check for a duplicate name or invalid grants.';}
            finally {password.value=''; this.saving=false; this.cd.markForCheck();}
        }

        async addBoard() {
            if(!this.boardNumber || !this.boardOwner.trim()) return;
            const key=this.boardOwner.trim().toLowerCase()+'/'+this.boardNumber;
            const board=this.teams.find(b=>b.key===key);
            if(board?.enabled){this.problem='Board is already selected.';return;}
            await this.toggleBoard(board || {organization:this.boardOwner.trim(),project:this.boardNumber,enabled:false});
            if(!this.problem) { this.boardNumber=null; this.boardOwner=''; }
        }

        async toggleBoard(b:any) {
            if(this.saving) return;
            this.saving=true;
            this.problem=this.notice='';
            try {
                this.applySettings(await this.command('boards',{organization:b.organization,project:b.project,enabled:!b.enabled}));
                this.notice=b.enabled?'Paused for future work. Active jobs can finish.':'Selected for the next scan.';
            } catch {this.problem='Could not change the board selection.';}
            finally {this.saving=false;this.cd.markForCheck();}
        }

        boardState(b:any) {
            const busy=this.pulse?.tasks?.some((t:any)=>t.board.toLowerCase()===(b.organization+' #'+b.project).toLowerCase());
            if(busy) return b.enabled?'Running':'Finishing';
            if(this.pulse?.queued?.includes(b.key)) return 'Queued';
            return b.polling?(this.catalog.webhook?'Listening':'Polling'):b.enabled?'Selected':'Stopped';
        }
        deliveryTime() {return new Date(this.catalog.lastDelivery).toLocaleString();}
        pollLabel(b:any) {
            const minutes=b.plan?.pollMinutes || this.catalog.template?.pollMinutes || 30;
            const due=this.pulse?.nextPolls?.[b.key];
            return 'Fallback '+minutes+' min'+(b.polling && due?' · Next '+new Date(due).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}):'');
        }

        async controlBoard(b:any,action:string) {
            if(this.saving) return;
            const name=b.organization+' #'+b.project;
            if(action==='start' && b.mode==='RUN' && !confirm('Start '+name+' with pickup until stopped? '+this.pollLabel(b)+'. Eligible issues can run agents, update GitHub and push changes.')) return;
            this.saving=true;
            this.problem=this.notice='';
            try {
                this.applySettings(await this.command('board-control',{organization:b.organization,project:b.project,action}));
                this.notice=action==='start'?'Started '+name+' · '+this.pollLabel(b)+'.':'Stopped '+name+'. Active issues will finish.';
                this.activity();
            } catch {this.problem='Could not '+action+' '+name+'. Refresh and check the board settings.';}
            finally {this.saving=false;this.cd.markForCheck();}
        }

        async scanNow() {
            if(this.saving || !confirm('Scan all selected boards now? RUN boards may start configured work.')) return;
            this.saving=true;
            this.problem=this.notice='';
            try { await this.command('run',{}); this.notice='Scan requested. Follow progress in Live activity.'; this.activity(); }
            catch {this.problem='Scan request failed.';}
            finally {this.saving=false; this.cd.markForCheck();}
        }

        changeKind(kind:string) {
            this.draft={...this.draft,kind,target:'',board:''};
            this.previewing=false;
            this.problem='';
        }

        async publishRequest() {
            if(this.saving || !this.previewing) return;
            this.saving=true;
            this.problem=this.notice='';
            try {
                this.receipt=await this.command('requests',{...this.draft,confirmed:true});
                this.previewing=false;
                if(this.draft.kind==='project') { this.boardOwner=this.draft.target; this.boardNumber=this.receipt.project; }
                if(!this.receipt.warning) this.draft={kind:'issue',title:'',body:'',board:'',target:''};
            } catch { this.problem='GitHub did not confirm creation. Check the destination before retrying.'; }
            finally { this.saving=false; this.cd.markForCheck(); }
        }
        """;

    static final String LIVE="""
        @if(pulse && !pulseFailed){
          <section class="live-band">
            <img data-ambiance-source src="/activity-skyline.svg" alt="" width="960" height="120">
            <div class="live-main">
              <div class="live-state"><span class="live-lamp"></span>Live activity · {{pulse.state}}</div>
              <div class="live-caption">{{pulse.recent.length ? 'Last event · '+time(pulse.recent[0].ts) : 'Waiting for the first event'}}</div>
            </div>
            <div class="live-totals">
              <div><b>{{pulse.scans}}</b>Boards scanning</div>
              <div><b>{{pulse.issues}}</b>Active issues</div>
              <div><b>{{pulse.agents}}</b>Agents working</div>
            </div>
            <div class="spark-wrap">
              <div class="spark">@for(bar of pulse.bars;track $index){
                <i [class.quiet]="!bar.count" [title]="bar.label" [style.height.%]="bar.height"></i>
              }</div>
              <div class="live-caption">{{pulse.count}} {{pulse.count===1?'event':'events'}} · Last 24 hours</div>
            </div>
            <button class="live-toggle" [attr.aria-expanded]="expanded" (click)="expanded=!expanded">{{expanded?'Hide activity':'View activity'}}</button>
          </section>
          @if(expanded){
            <div class="live-feed">
              @if(administrator && !remote){
                <h3>Current work</h3>
                @for(job of pulse.tasks;track job.id){
                  <div class="live-event"><strong>{{job.board}}</strong>
                    @if(job.issue){<a [href]="issueUrl(job.issue)" target="_blank" rel="noopener noreferrer">{{job.issue}}</a>}
                    {{job.title}}
                    @for(worker of job.workers;track worker.agent){
                      <span>{{worker.agent}} · {{worker.role}} · {{worker.model}}</span>
                    }
                  </div>
                } @empty {<div class="sub">No active jobs on this factory instance.</div>}
              }
              <h3>Recent activity · Latest 50 events</h3>
              @for(event of pulse.recent;track $index){
                <div class="live-event"><time>{{time(event.ts)}}</time><strong>{{event.state}}</strong>
                  @if(administrator && !remote){<span>{{event.organization}} #{{event.project}} · {{event.issue || 'Board scan'}} {{event.agent}} {{event.model}}</span>}
                </div>
              } @empty {<div class="sub">No events recorded yet.</div>}
            </div>
          }
        } @else if(pulseFailed){<div class="notice">Live activity unavailable. Retrying…</div>}
        """;
    static final String ADMIN="""
        @if(!remote){<nav class="admin-tabs" aria-label="Administration">
          @for(tab of ['Users','Project boards','Requests'];track tab){
            <button [attr.aria-pressed]="panel===tab" [disabled]="saving" (click)="manage(tab)">{{tab}}</button>
          }
        </nav>}
        @if(problem){<div class="feedback bad" role="alert">{{problem}}</div>}
        @if(notice){<div class="feedback" role="status">{{notice}}</div>}
        """+HostedBoards.TEMPLATE+"""
        @if(panel==='Users'){
          <div class="admin-grid">
            <section class="admin-box">
              <div class="admin-line"><h2>Accounts</h2><button class="action-btn" [disabled]="saving" (click)="editAccount(); secret.value=''">Add user</button></div>
              @for(u of users;track u.username){
                <button class="account-row" [disabled]="saving" [attr.aria-pressed]="editor.username===u.username"
                  (click)="editAccount(u); secret.value=''">
                  <span>{{u.username.slice(0,2).toUpperCase()}}</span>
                  <div><strong>{{u.username}}</strong>
                    <small>{{!u.enabled?'Disabled':u.administrator?'Administrator':u.organizations.includes('*')?'Full access':u.organizations.join(' · ') || 'Public only'}}</small>
                  </div>
                </button>
              }
            </section>
            <section class="admin-box">
              <h2>{{editor.create?'Add user':'Manage '+editor.username}}</h2>
              <div class="field-pair">
                <label>Username<input [(ngModel)]="editor.username" [disabled]="!editor.create || saving" autocomplete="off" maxlength="64"></label>
                <label>{{editor.create?'Password':'Reset password'}}<input #secret type="password" [disabled]="saving"
                  autocomplete="new-password" [placeholder]="editor.create?'15–128 characters':'Leave blank to keep current'"></label>
              </div>
              <h3>Private repository access</h3>
              @if(!editor.create && editor.administrator){
                <p>Administrator · All organizations and factory controls</p>
              } @else {
                <p>Public repositories are visible to everyone. Select the repository owners this account can access privately.</p>
                <div class="grant-grid">
                  @for(org of grants;track org){
                    <label><input type="checkbox" [disabled]="saving" [checked]="editor.organizations.includes(org)"
                      (change)="toggleGrant(org)">{{org}}</label>
                  }
                </div>
                @if(editor.organizations.includes('*')){<p>This account has full access. Saving will replace it with the selected organizations.</p>}
              }
              <div class="admin-line"><small>Changing access or a password ends the previous session.</small>
                <button class="action-btn" [disabled]="saving" (click)="saveAccount(secret)">{{editor.create?'Create account':'Save changes'}}</button>
              </div>
            </section>
          </div>
        }
        @if(panel==='Project boards' && !editing){
          <section class="admin-box">
            <div class="admin-line"><h2>Board selection</h2>
              <button class="action-btn" [disabled]="saving" (click)="scanNow()">Scan selected boards</button>
            </div>
            <div class="hook-state" [class.armed]="catalog.webhook">
              <strong>{{catalog.webhook?'Webhook receiver enabled':'Polling only'}}</strong>
              <span>{{catalog.gitAuth}} · {{!catalog.webhook?'Signing key not configured':catalog.lastDelivery?'Last signed delivery '+deliveryTime():'Awaiting a signed GitHub delivery'}}</span>
            </div>
            <p>Start scans now, accepts matching webhooks when configured and repeats on the fallback interval. Stop cancels both and lets active issues finish. Select includes a board in manual scans.</p>
            <div class="board-add">
              <label>Board owner<input placeholder="Organization" [(ngModel)]="boardOwner"></label>
              <label>Board number<input type="number" min="1" step="1" [(ngModel)]="boardNumber"></label>
              <button [disabled]="saving || !boardNumber || !boardOwner.trim()" (click)="addBoard()">Select by number</button>
            </div>
            @for(b of teams;track b.key){
              <div class="board-row">
                <div><strong><a [href]="b.url || 'https://github.com/orgs/'+b.organization+'/projects/'+b.project"
                    target="_blank" rel="noopener noreferrer">{{b.title}}</a></strong><small>{{b.organization}} / #{{b.project}} · {{pollLabel(b)}}</small></div>
                <span class="mode-tag">{{b.mode}}</span>
                <span [class.on]="b.enabled">{{boardState(b)}}</span>
                <button [disabled]="saving" [attr.aria-label]="'Configure '+b.title" (click)="configureBoard(b)">Configure</button>
                <button [disabled]="saving" [attr.aria-label]="(b.enabled?'Stop ':'Select ')+b.title"
                  (click)="b.enabled?controlBoard(b,'stop'):toggleBoard(b)">{{b.enabled?'Stop':'Select'}}</button>
                <button class="action-btn" [disabled]="saving || b.polling || ['Running','Queued','Finishing'].includes(boardState(b))"
                  [attr.aria-label]="'Start '+b.title" (click)="controlBoard(b,'start')">Start</button>
              </div>
            }
          </section>
        }
        @if(panel==='Requests'){
          <div class="admin-grid">
            <section class="admin-box">
              <h2>New request</h2>
              <p>Write the work you need. Review the destination and wording before creating it on GitHub.</p>
              <div class="admin-tabs">
                <button [attr.aria-pressed]="draft.kind==='issue'" [disabled]="saving" (click)="changeKind('issue')">Issue</button>
                <button [attr.aria-pressed]="draft.kind==='project'" [disabled]="saving" (click)="changeKind('project')">Project board</button>
              </div>
              @if(!github){<p>Publishing requires FACTORY_GH_CLI=true and an authenticated GitHub CLI.</p>}
              @if(receipt){
                <div class="feedback"><a [href]="receipt.url" target="_blank" rel="noopener noreferrer">Open on GitHub ↗</a>
                  <p>{{receipt.warning || 'Created successfully. Refresh the archive to import the new work.'}}</p></div>
              }
            </section>
            <section class="admin-box">
              @if(!previewing){
                <label>{{draft.kind==='issue'?'Repository':'Organization'}}
                  <input list="destinations" [(ngModel)]="draft.target" [placeholder]="draft.kind==='issue'?'owner/repository':'Organization name'">
                </label>
                <datalist id="destinations">@for(v of (draft.kind==='issue'?targets:organizations);track v){<option [value]="v"></option>}</datalist>
                @if(draft.kind==='issue'){
                  <label>Project board<select [(ngModel)]="draft.board"><option value="">No board</option>
                    @for(b of teams;track b.key){<option [value]="b.organization+'/'+b.project">{{b.organization}} #{{b.project}} · {{b.title}}</option>}
                  </select></label>
                }
                <label>Title<input [(ngModel)]="draft.title" maxlength="180" placeholder="What should change?"></label>
                <label>Request<textarea rows="8" [(ngModel)]="draft.body" maxlength="12000" placeholder="Describe the outcome, scope and how to verify it. Markdown is supported."></textarea></label>
                <button class="action-btn" [disabled]="!draft.target.trim() || !draft.title.trim() || !draft.body.trim()" (click)="previewing=true; receipt=null">Review request</button>
              } @else {
                <div class="eyebrow">Review · {{draft.kind}} · {{draft.target}}</div>
                <h2>{{draft.title}}</h2>
                @if(draft.board){<p>Attach to {{draft.board}}</p>}
                <div class="request-copy">{{draft.body}}</div>
                <p>GitHub will create this {{draft.kind==='issue'?'issue in the chosen repository':'board with the request as its README'}}. This does not start a factory run.</p>
                <div class="admin-line"><button [disabled]="saving" (click)="previewing=false">Edit</button>
                  <button class="action-btn" [disabled]="saving || !github" (click)="publishRequest()">{{saving?'Creating…':'Create on GitHub'}}</button>
                </div>
              }
            </section>
          </div>
        }
        """;
}
