package za.co.gedmarc.web;

/** Angular view for the restricted, hosted administration API. */
final class HostedBoards {
    static final String FIELDS="""
        remote=false;
        remoteCapacity=1;
        remoteDraft:any;
        remoteQuery='';
        remoteBusy=false;
        remoteOnline=false;
        """;
    static final String METHODS="""
        setRemote(data:any) {
            this.remoteOnline=true;
            this.remoteCapacity=data.capacity;
            this.teams=data.boards.map((b:any)=>({...b,key:b.organization.toLowerCase()+'/'+b.project}))
                .sort((a:any,b:any)=>Number(b.polling)-Number(a.polling)||a.title.localeCompare(b.title));
        }
        async readRemote() {
            if(this.remoteBusy || this.saving || this.panel!=='Hosted')return;
            this.remoteBusy=true;
            try {
                const data=await this.command('settings');
                if(this.panel==='Hosted' && !this.saving)this.setRemote(data);
            } catch {this.remoteOnline=false;}
            finally {this.remoteBusy=false;this.cd.markForCheck();}
        }
        get visibleBoards(){
            const q=this.remoteQuery.trim().toLowerCase();
            return this.teams.filter(b=>(b.title+' '+b.organization+' #'+b.project).toLowerCase().includes(q));
        }
        get listeningCount(){return this.teams.filter(b=>b.polling).length;}
        editRemote(b:any) {
            this.remoteDraft=structuredClone(b);
            this.problem=this.notice='';
        }
        remoteDue(b:any){
            return b.next ? 'Next check '+new Date(b.next).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}) : '';
        }
        async updateRemote(b:any,action:string) {
            if(this.saving || !this.remoteOnline)return;
            const name=b.organization+' #'+b.project;
            const configure=action==='configure';
            if(configure && (!Number.isInteger(b.minutes)||b.minutes<1||b.minutes>1440||
                !Number.isInteger(b.concurrency)||b.concurrency<1||b.concurrency>this.remoteCapacity)){
                this.problem='Enter 1–1440 whole minutes and 1–'+this.remoteCapacity+' concurrent issues.';return;
            }
            if(action==='start' && b.mode==='RUN' && !confirm('Start '+name+'? Eligible issues can run agents, update GitHub and push approved changes.'))return;
            this.problem=this.notice='';
            this.saving=true;
            try {
                const payload:any={action,organization:b.organization,project:b.project,revision:b.revision,mode:b.mode,polling:b.polling};
                if(configure)Object.assign(payload,{minutes:b.minutes,concurrency:b.concurrency,
                    agents:b.agents.map((a:any)=>({name:a.name,model:a.model,effort:a.effort}))});
                this.setRemote(await this.command('boards',payload));
                this.remoteDraft=null;
                this.notice=configure?'Saved settings for '+name+'.':action==='start'?'Started '+name+'.':'Stopped '+name+'. Active issues can finish.';
            } catch {
                this.problem='Change not confirmed. Refresh the boards and check the current settings before retrying.';
            } finally {this.saving=false;this.cd.markForCheck();}
        }
        """;
    static final String TEMPLATE="""
        @if(panel==='Hosted'){
          <section class="admin-box hosted">
            <div class="admin-line">
              <div><div class="eyebrow">Factory administration</div><h2>Project boards</h2></div>
              <button [disabled]="saving || remoteBusy" (click)="readRemote()">Refresh boards</button>
            </div>
            @if(!remoteOnline){
              <div class="feedback" role="status">{{remoteBusy?'Connecting to the factory…':'Factory unavailable. Changes are disabled until it reconnects.'}}</div>
            } @else {
              <div class="hook-state armed"><strong>Factory connected</strong><span>{{listeningCount}} listening · {{teams.length}} boards · {{remoteCapacity}} issue slots</span></div>
            }
            @if(saving){<div class="feedback" role="status">Waiting for the factory to confirm…</div>}
            @if(remoteDraft;as d){
              <div class="exec">
                <div class="admin-line">
                  <div><div class="eyebrow">{{d.organization}} / #{{d.project}} · {{d.mode}}</div><h2>{{d.title}}</h2></div>
                  <button [disabled]="saving" (click)="remoteDraft=null;problem=''">Back to boards</button>
                </div>
                <div class="field-pair">
                  <label>Fallback interval (minutes)<input type="number" [(ngModel)]="d.minutes" min="1" max="1440" step="1"></label>
                  <label>Concurrent issues<input type="number" [(ngModel)]="d.concurrency" min="1" [max]="remoteCapacity" step="1"></label>
                </div>
                <p>Ready issues need the {{d.label}} label. Execution mode, file scope, providers and test commands are managed on the factory host.</p>
                <div class="agent-cards">
                  @for(a of d.agents;track a.name){
                    <article class="admin-box agent-card" [attr.data-role]="a.role">
                      <div class="eyebrow">{{a.role}}</div><h3>{{a.name}}</h3>
                      <div class="field-pair">
                        <label>Model<select [(ngModel)]="a.model">
                          @for(m of a.options;track m.id){<option [value]="m.id">{{m.label}}</option>}
                        </select></label>
                        <label>Effort<select [(ngModel)]="a.effort">
                          @for(e of ['Light','Medium','High'];track e){<option [value]="e">{{e}}</option>}
                        </select></label>
                      </div>
                    </article>
                  }
                </div>
                <div class="admin-line"><small>Saving preserves the board’s current state.</small>
                  <button class="action-btn" [disabled]="saving || !remoteOnline" (click)="updateRemote(d,'configure')">Save configuration</button>
                </div>
              </div>
            } @else {
              <p>Start listens for GitHub events and schedules fallback scans. MONITOR checks eligibility. RUN also processes locally scoped issues.</p>
              <input type="search" aria-label="Search boards" placeholder="Search by board, organization or number" [(ngModel)]="remoteQuery">
              @for(b of visibleBoards;track b.key){
                <div class="board-row">
                  <div><strong>{{b.title}}</strong><small>{{b.organization}} / #{{b.project}} · {{b.minutes}} min · {{b.agents.length}} agents {{remoteDue(b)}}</small></div>
                  <span class="mode-tag">{{b.mode}}</span>
                  <span [class.on]="b.polling">{{b.busy?(b.enabled?'Running':'Finishing'):b.queued?'Queued':b.polling?'Listening':b.enabled?'Selected':'Stopped'}}</span>
                  <button [disabled]="saving || !remoteOnline" [attr.aria-label]="'Configure '+b.title" (click)="editRemote(b)">Configure</button>
                  <button [disabled]="saving || !remoteOnline || !b.enabled" [attr.aria-label]="'Stop '+b.title" (click)="updateRemote(b,'stop')">Stop</button>
                  <button class="action-btn" [disabled]="saving || !remoteOnline || b.busy || b.queued || b.polling" [attr.aria-label]="'Start '+b.title" (click)="updateRemote(b,'start')">Start</button>
                </div>
              } @empty { @if(remoteOnline){<p>No matching boards.</p>} }
            }
          </section>
        }
        """;
}
