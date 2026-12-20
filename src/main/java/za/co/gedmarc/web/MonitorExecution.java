package za.co.gedmarc.web;

/** Administrator-only board editor. API access is enforced independently in MonitorAdmin. */
final class MonitorExecution {
    static final String FIELDS="""
        catalog:any={models:[]};
        editing:any;
        plan:any;
        step='Agents';
        executionError='';
        """;

    static final String METHODS="""
        configureBoard(board:any) {
            this.editing=board;
            this.plan=structuredClone(board.plan || this.catalog.template);
            this.step='Agents';
            this.notice=this.problem=this.executionError='';
            this.scrollEditor();
        }
        scrollEditor() {
            requestAnimationFrame(()=>document.querySelector('.factory .admin-tabs')?.scrollIntoView({block:'start'}));
        }
        boardStep(step:string) {
            this.step=step;
            this.executionError='';
            this.scrollEditor();
        }
        runnerFor(a:any) {return a.harness || this.plan.harness || this.catalog.defaultRunner;}
        modelFor(a:any) {return this.catalog.models.find((m:any)=>m.id===a.model);}
        agentModel(a:any,id:string) {
            a.model=id;
            const runners=this.modelFor(a).runners;
            if(!runners.includes(this.runnerFor(a))) a.harness=runners.find((r:string)=>r==='Claude' || r==='Codex') || 'REST';
        }
        addAgent() {
            const sample=this.plan.agents[0] || this.catalog.template.agents[0];
            this.plan.agents.push({...sample,name:'',role:'ADVISOR',instructions:''});
        }
        boardRepos() {
            return [...new Set(this.projects.filter(r=>r.boardOrg?.toLowerCase()===this.editing.organization.toLowerCase()
                && r.project===this.editing.project && r.organization.toLowerCase()===this.editing.organization.toLowerCase())
                .map(r=>r.repository))].sort();
        }
        boardIssues(repo:string) {
            return this.projects.filter(r=>r.repository===repo && r.boardOrg?.toLowerCase()===this.editing.organization.toLowerCase()
                && r.project===this.editing.project && r.state==='OPEN');
        }
        addRepo() {
            const repo=this.boardRepos().find(name=>!this.plan.repositories.some((r:any)=>r.repository===name));
            this.plan.repositories.push({repository:repo || '',workspace:'',timeout:600,command:'',issues:[]});
        }
        scopeCount() {return this.plan.repositories.reduce((n:number,r:any)=>n+r.issues.length,0);}
        planProblem() {
            const p=this.plan;
            if(!Number.isInteger(p.pollMinutes) || p.pollMinutes<1 || p.pollMinutes>1440) return 'Enter a polling interval of 1–1440 whole minutes.';
            if(!p.label.trim() || !(p.concurrency>=1) || !Number.isInteger(p.concurrency)) return 'Enter a label and a positive whole number of concurrent issues.';
            if(p.agents.filter((a:any)=>a.role==='IMPLEMENTER').length!==1 || !p.agents.some((a:any)=>a.role==='REVIEWER'))
                return 'The team needs exactly one implementer and at least one reviewer.';
            if(new Set(p.agents.map((a:any)=>a.name.trim())).size!==p.agents.length) return 'Give each agent a unique name.';
            for(const a of p.agents){
                if(!a.name.trim() || !a.instructions.trim()) return 'Enter a name and instructions for every agent.';
                if(!this.modelFor(a)?.runners.includes(this.runnerFor(a))) return 'Choose a compatible runner for '+a.name+'.';
            }
            if(p.mode==='RUN' && !this.scopeCount()) return 'Add a checkout, a test command and at least one issue with file paths to run work.';
            for(const r of p.repositories){
                if(!r.repository.trim() || !r.workspace.trim()) return 'Complete the repository and checkout path.';
                if(p.mode==='RUN' && r.issues.length && !r.command.trim()) return 'Enter a test command for '+r.repository+'.';
                if(r.command.trim() && (!Number.isInteger(r.timeout) || r.timeout<1 || r.timeout>86400)) return 'Use a timeout of 1–86400 seconds.';
                for (const s of r.issues) if(!/^[1-9][0-9]*$/.test(s.number) || !s.paths.trim()) return 'Each issue needs a number and source paths.';
            }
            return '';
        }
        async savePlan(reset=false) {
            if(this.saving || !this.editing) return;
            const b=this.editing;
            if(reset && !confirm('Restore the startup settings for '+b.organization+' #'+b.project+'? Selection will stay unchanged.')) return;
            if(!reset && this.planProblem()){this.executionError=this.planProblem();return;}
            this.saving=true;
            this.executionError='';
            try {
                this.applySettings(await this.command('execution',{organization:b.organization,project:b.project,
                    revision:b.revision || 0,reset,plan:reset?undefined:this.plan}));
                this.editing=null;
                this.activity();
                this.notice=(reset?'Restored ':'Saved ')+b.organization+' #'+b.project+'. '+(b.enabled?'Applies on the next scan.':'Board remains paused.');
                this.scrollEditor();
            } catch(error:any){
                this.executionError=error.message || 'Unable to save board settings.';
            } finally {this.saving=false;this.cd.markForCheck();}
        }
        """;

    static final String TEMPLATE="""
        @if(panel==='Project boards' && editing){
          <section class="exec">
            <div class="admin-box exec-top">
              <div class="admin-line">
                <div><div class="eyebrow">{{editing.organization}} / #{{editing.project}} · {{editing.enabled?'Selected':'Paused'}}</div>
                  <h2>{{editing.title}}</h2></div>
                <button [disabled]="saving" (click)="editing=null">Back to boards</button>
              </div>
              <div class="exec-options">
                <label>Execution mode<select [(ngModel)]="plan.mode">
                  <option value="MONITOR">Monitor only</option><option value="RUN">Run scoped issues</option>
                </select></label>
                <label>Required issue label<input [(ngModel)]="plan.label" maxlength="128"></label>
                <label>Concurrent issues<input type="number" min="1" [(ngModel)]="plan.concurrency"></label>
                <label>Fallback interval (minutes)<input type="number" min="1" max="1440" step="1" [(ngModel)]="plan.pollMinutes"></label>
                <label>Default runner<select [(ngModel)]="plan.harness">
                  <option value="">Inherit · {{catalog.defaultRunner}}</option>
                  @for(h of ['Codex','Freehand','Claude','REST'];track h){<option [value]="h">{{h}}</option>}
                </select></label>
              </div>
              <small>Factory capacity · {{catalog.maxIssues}} issues and {{catalog.maxAgents}} agents across all boards. {{catalog.gitAuth}}.</small>
            </div>
            <div class="exec-tabs">
              @for(tab of ['Agents','Workspaces','Review'];track tab;let i=$index){
                <button [attr.aria-pressed]="step===tab" (click)="boardStep(tab)"><span>{{i+1}}</span>{{tab}}</button>
              }
            </div>
            @if(step==='Agents'){
              <div class="admin-line"><h2>Agent team · {{plan.agents.length}}</h2><button (click)="addAgent()">Add agent</button></div>
              <p>Advisors run first, followed by one implementer. Every reviewer must approve before the factory applies edits.</p>
              <div class="agent-cards">
                @for(a of plan.agents;track a;let i=$index){
                  <article class="admin-box agent-card" [attr.data-role]="a.role">
                    <div class="admin-line"><div class="eyebrow">Agent {{i+1}} · {{modelFor(a)?.provider}}</div>
                      <button class="remove-setting" [attr.aria-label]="'Remove agent '+(i+1)" (click)="plan.agents.splice(i,1)">Remove</button>
                    </div>
                    <div class="field-pair">
                      <label>Agent name<input [(ngModel)]="a.name" placeholder="Agent name"></label>
                      <label>Role<select [(ngModel)]="a.role">
                        <option value="ADVISOR">Advisor</option><option value="IMPLEMENTER">Implementer</option><option value="REVIEWER">Reviewer</option>
                      </select></label>
                    </div>
                    <div class="model-line">
                      <label>Model<select [ngModel]="a.model" (ngModelChange)="agentModel(a,$event)">
                        @for(m of catalog.models;track m.id){<option [value]="m.id">{{m.name}}</option>}
                      </select></label>
                      <label>Effort<select [(ngModel)]="a.effort">
                        @for(e of ['Light','Medium','High'];track e){<option [value]="e">{{e}}</option>}
                      </select></label>
                      <label>Runner<select [(ngModel)]="a.harness">
                        <option value="">Inherit · {{plan.harness || catalog.defaultRunner}}</option>
                        @for(h of modelFor(a)?.runners;track h){<option [value]="h">{{h}}</option>}
                      </select></label>
                    </div>
                    @if(!modelFor(a)?.runners.includes(runnerFor(a))){<div class="feedback bad">Select a runner compatible with this model.</div>}
                    <label>Instructions<textarea rows="3" [(ngModel)]="a.instructions" placeholder="What should this agent do?"></textarea></label>
                  </article>
                }
              </div>
            }
            @if(step==='Workspaces'){
              <div class="admin-line"><h2>Workspaces and issue scope</h2><button (click)="addRepo()">Add repository</button></div>
              <p>Use an existing checkout under {{editing.organization}}. Only open, Ready issues with the required label, completed blockers and an explicit file list are eligible.</p>
              <datalist id="board-repos">@for(name of boardRepos();track name){<option [value]="name"></option>}</datalist>
              @for(r of plan.repositories;track r;let j=$index){
                <article class="admin-box repo-card">
                  <div class="admin-line"><strong>Repository {{j+1}}</strong><button (click)="plan.repositories.splice(j,1)">Remove repository</button></div>
                  <div class="field-pair">
                    <label>Repository<input list="board-repos" [(ngModel)]="r.repository" placeholder="owner/repository"></label>
                    <label>Checkout path<input [(ngModel)]="r.workspace" placeholder="Local checkout directory"></label>
                    <label>Test command · one argument per line<textarea rows="3" [(ngModel)]="r.command" placeholder="mvn&#10;verify"></textarea></label>
                    <label>Test timeout (seconds)<input type="number" min="1" max="86400" [(ngModel)]="r.timeout"></label>
                  </div>
                  <div class="admin-line"><strong>Scoped issues · {{r.issues.length}}</strong>
                    <button (click)="r.issues.push({number:'',paths:''})">Add issue</button></div>
                  <datalist [id]="'issues-'+j">@for(issue of boardIssues(r.repository);track issue.node){
                    <option [value]="issue.issue.split('#')[1]">{{issue.title}}</option>
                  }</datalist>
                  @for(s of r.issues;track s;let k=$index){
                    <div class="scope-line">
                      <label>Issue number<input [attr.list]="'issues-'+j" inputmode="numeric" [(ngModel)]="s.number" placeholder="28"></label>
                      <label>Source files · one relative path per line<textarea rows="2" [(ngModel)]="s.paths" placeholder="src/main/java/Example.java"></textarea></label>
                      <button (click)="r.issues.splice(k,1)">Remove issue</button>
                    </div>
                  }
                </article>
              } @empty {<div class="admin-box">No workspaces assigned. Monitor mode can scan a board without a checkout.</div>}
            }
            @if(step==='Review'){
              <div class="admin-box exec-review">
                <h2>{{plan.mode==='RUN'?'Run scoped issues':'Monitor only'}} · {{scopeCount()}} scoped issues</h2>
                <p>Fallback scan {{plan.pollMinutes}} min after each batch. {{editing.polling?'Polling will continue.':'Click Start to enable polling.'}}</p>
                @for(a of plan.agents;track a){
                  <div class="review-row"><strong>{{a.name}}</strong><span>{{a.role}}</span><span>{{modelFor(a)?.name}}</span><span>{{a.effort}} · {{runnerFor(a)}}</span></div>
                }
                @for(r of plan.repositories;track r){
                  <h3>{{r.repository}}</h3><small>{{r.workspace}} · {{r.timeout}}s</small>
                  <pre>{{r.command}}</pre>
                  @for(s of r.issues;track s){<strong>Issue #{{s.number}}</strong><pre>{{s.paths}}</pre>}
                }
                @if(plan.mode==='RUN'){
                  <div class="feedback">On a selected board, a scan can update GitHub, send scoped source to models, run the listed tests, commit and push approved edits. Verify the checkout, runner credentials and test commands before saving.</div>
                } @else {<p>Monitor mode scans the board without starting agents or modifying files.</p>}
                <small>Saving keeps the board {{editing.enabled?'selected':'paused'}}. It does not start a scan. Active jobs keep their existing settings.</small>
              </div>
            }
            @if(executionError || (step==='Review' && planProblem())){<div class="feedback bad" role="alert">{{executionError || planProblem()}}</div>}
            <div class="admin-line exec-bottom">
              <button [disabled]="saving" (click)="savePlan(true)">Restore defaults</button>
              @if(step!=='Review'){
                <button class="action-btn" (click)="boardStep(step==='Agents'?'Workspaces':'Review')">{{step==='Agents'?'Next · Workspaces':'Review settings'}}</button>
              } @else {
                <button class="action-btn" [disabled]="saving || !!planProblem()" (click)="savePlan()">{{saving?'Saving…':'Save configuration'}}</button>
              }
            </div>
          </section>
        }
        """;
}
