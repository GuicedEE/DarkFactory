package za.co.gedmarc.web;

/** Client-side aggregation uses the same scoped issue set as the archive list. */
final class MonitorInsights {
    static final String FIELDS = """
        // Standard rates per million uncached input, cached input and output tokens.
        // See docs/java-runtime.md for the rate snapshot and assumptions.
        private rates=new Map([
            ['gpt-6.1-terra',{aic:[25,1.25,125],usd:[1,0.05,5]}],
            ['gpt-6.2-sol',{aic:[50,2.5,250],usd:[2,0.10,10]}],
            ['gpt-6.3-astra',{aic:[200,10,1000],usd:[8,0.40,40]}]
        ]);
        reports:any[] = [];
        execution:any[] = [];
        focus:any;
        totals:any;
        trends:any[] = [];
        preview:any[] = [];
        sourceMode=false;
        private sanitizer=inject(DomSanitizer);
        private markdownReady=false;
        """;

    static final String METHODS = """
        async renderDescription(detail:any) {
            this.cd.detectChanges();
            const element=document.querySelector('.factory wa-markdown');
            if (!element) return;
            const component:any=await customElements.whenDefined('wa-markdown');
            if (this.evidence!==detail || !element.isConnected) return;
            if (!this.markdownReady) {
                // The Web Awesome renderer inserts HTML. Disable embedded markup and remote images
                // before parsing the HTML, then apply Angular's HTML and URL sanitization.
                component.getMarked().use({
                    renderer:{html:()=>'',image:()=>''},
                    hooks:{postprocess:(html:string)=>this.sanitizer.sanitize(SecurityContext.HTML,html) || ''}
                });
                this.markdownReady=true;
            }
            const script=document.createElement('script');
            script.type='text/markdown';
            script.textContent=detail.body || 'No description supplied.';
            // WA 3.16 listens for slot changes, including changes made by its own renderer.
            // This viewer is immutable for one selection. Render exactly once per description.
            await (element as any).updateComplete;
            if (this.evidence!==detail || !element.isConnected) return;
            element.shadowRoot?.addEventListener('slotchange',event=>event.stopPropagation(),true);
            element.replaceChildren(script);
            (element as any).renderMarkdown();
        }

        elapsed(n:number|null) {
            if (n==null) return '—';
            const s=Math.round(n);
            if (s<60) return s+'s';
            const m=Math.floor(s/60);
            return m<60 ? m+'m '+s%60+'s' : Math.floor(m/60)+'h '+m%60+'m';
        }
        number(n:number|null) {
            return n==null ? '—' : n.toLocaleString(undefined,{maximumFractionDigits:6});
        }

        price(r:any,receipt=false) {
            const rates=this.rates.get(r.model);
            const counts=[r.tokens_in,r.cached,r.tokens_out];
            const complete=counts.every(n=>Number.isSafeInteger(n) && n>=0) && !(r.cache_write??0);
            const codex=receipt || r.harness==='Codex';
            const eligible=receipt || (r.kind==='MODEL' && r.provider==='ChatGPT');
            const estimate=(prices:number[])=>counts.reduce((n,c,i)=>n+c*prices[i],0)/1e6;
            const usd=r.usd??r.cost_usd;
            const usdEstimated=usd!=null && (receipt || ['CONFIGURED_RATES','HARNESS_ESTIMATE'].includes(r.cost_source));
            const result={...r,usd,usdEstimated,aicEstimated:false};
            if (!eligible || !rates || !complete) return result;
            if (codex && r.aic==null) {
                result.aic=estimate(rates.aic);
                result.aicEstimated=true;
            }
            if (usd==null) {
                result.usd=estimate(rates.usd);
                result.usdEstimated=true;
                result.cost_source='API rate estimate';
            }
            return result;
        }

        amount(r:any,key:'aic'|'usd') {
            if (!r[key+'Estimated']) return key==='usd' ? this.money(r.usd) : this.number(r.aic);
            const digits=r[key]>0 && r[key]<0.01 ? 8 : 2;
            return 'Est. '+(key==='usd'
                ? r.usd.toLocaleString('en-US',{style:'currency',currency:'USD',maximumFractionDigits:digits})
                : r.aic.toLocaleString(undefined,{maximumFractionDigits:digits}));
        }

        observations(items:any[],boards:any[],allowUnassigned:boolean) {
            const nodes=new Set(items.map(r=>r.node));
            const keys=new Set(items.map(r=>r.organization+'/'+r.project+'/'+r.issue));
            const projects=new Set(boards.map(b=>b.organization+'/'+b.project));
            const entries=this.reports.filter(r=>nodes.has(r.issue_id) && this.inside(r.day));
            const failures=new Set<string>();
            for (const r of this.execution) {
                const key=r.organization+'/'+r.project;
                if (!this.inside(r.day) || !projects.has(key)) continue;
                if (r.issue ? !keys.has(key+'/'+r.issue) : !allowUnassigned) continue;
                const failed=r.failed && !failures.has(r.run_id);
                if (failed) failures.add(r.run_id);
                entries.push({...r,failed});
            }
            return entries;
        }

        statistics(entries:any[]) {
            const sum=(key:string)=>{
                const known=entries.filter(e=>e[key]!=null);
                return known.length ? known.reduce((n,e)=>n+Number(e[key]),0) : null;
            };
            return {seconds:sum('seconds'),tokens:sum('tokens'),aic:sum('aic'),usd:sum('usd'),
                aicEstimated:entries.some(e=>e.aicEstimated),usdEstimated:entries.some(e=>e.usdEstimated),
                estimates:entries.filter(e=>e.aicEstimated || e.usdEstimated).length,
                errors:entries.filter(e=>e.failed || e.outcome==='failed').length,
                blocked:entries.filter(e=>e.outcome==='blocked').length,
                measured:entries.filter(e=>e.seconds!=null).length};
        }

        chooseProject(b:any) {
            this.focus=b;
            this.filter(true);
        }

        plot(items:any[],entries:any[],runtime=false) {
            this.totals=this.statistics(entries);
            const days=this.hi-this.lo+1;
            const width=days<=31 ? 1 : days<=168 ? 7 : Math.ceil(days/24);
            const bins=Array.from({length:Math.ceil(days/width)},(_,i)=>({
                label:this.stamp(this.lo+i*width),opened:0,closed:0,entries:[] as any[]
            }));
            const bin=(d:number)=>bins[Math.floor((d-this.lo)/width)];
            const seen=new Set<string>();
            for (const item of items) {
                if (seen.has(item.node)) continue;
                seen.add(item.node);
                const created=this.day(new Date(item.created));
                if (this.inside(created)) bin(created).opened++;
                for (const ts of item.closures?.length ? item.closures : item.closed ? [item.closed] : []) {
                    const closed=this.day(new Date(ts));
                    if (this.inside(closed)) bin(closed).closed++;
                }
            }
            for (const e of entries) bin(e.day).entries.push(e);
            const values=bins.map(b=>this.statistics(b.entries));
            const series=(label:string,data:any[],color:string)=>({
                label,data,backgroundColor:color,borderColor:color,borderRadius:4,maxBarThickness:24
            });
            const chart=(title:string,summary:string,datasets:any[])=>({
                title,summary,interval:width===1?'Daily':width===7?'Weekly':width+'-day intervals',
                available:datasets.some(ds=>ds.data.some((n:any)=>n!=null)),
                config:{type:'bar',data:{labels:bins.map(b=>b.label),datasets},
                    options:{animation:false,responsive:true,maintainAspectRatio:false,
                        interaction:{mode:'index',intersect:false},
                        scales:{x:{ticks:{maxTicksLimit:4,maxRotation:0}},y:{beginAtZero:true,ticks:{maxTicksLimit:5}}},
                        plugins:{legend:{display:datasets.length>1,position:'bottom'}}}}
            });
            const t=this.totals;
            this.trends=[
                chart('Issue velocity',bins.reduce((n,b)=>n+b.closed,0)+' closures',[
                    series('Opened',bins.map(b=>b.opened),'#719bea'),
                    series('Closed',bins.map(b=>b.closed),'#13816a')]),
                chart('Factory errors',t.errors+' failed · '+t.blocked+' blocked',[
                    series('Failed',values.map(v=>v.errors),'#ce555b'),
                    series('Blocked',values.map(v=>v.blocked),'#da9136')]),
                chart('Agent time',this.elapsed(t.seconds),[
                    series('Minutes',values.map(v=>v.seconds==null?null:v.seconds/60),'#8261bf')]),
                chart('Tokens',this.number(t.tokens),[
                    series('Tokens incl. cache',values.map(v=>v.tokens),'#2b8898')]),
                chart('AI credits',this.amount(t,'aic'),[series(t.aicEstimated?'AIC incl. estimates':'AIC',values.map(v=>v.aic),'#9060bb')]),
                chart('Cost in USD',this.amount(t,'usd'),[series(t.usdEstimated?'USD incl. estimates':'USD',values.map(v=>v.usd),'#be7829')])
            ];
            if (runtime) this.trends.shift();
        }
        """;
}
