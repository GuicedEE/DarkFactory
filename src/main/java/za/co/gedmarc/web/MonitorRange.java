package za.co.gedmarc.web;

import com.jwebmp.core.base.angular.components.NgFor;
import com.jwebmp.core.base.angular.components.NgIf;
import com.jwebmp.core.base.html.DivSimple;
import com.jwebmp.core.base.html.Input;
import com.jwebmp.webawesome.components.button.WaButton;

final class MonitorRange extends DivSimple<MonitorRange> {
    MonitorRange() {
        addClass("period");
        var tools = new DivSimple<>().addClass("period-tools");
        var presets = new DivSimple<>().addClass("presets");
        for (String value : new String[]{"7D","1M","3M","6M","1Y","All"}) {
            presets.add(new WaButton<>(value).addAttribute("(click)","preset('"+value+"')")
                .addAttribute("[attr.aria-pressed]","period === '"+value+"'"));
        }
        tools.add(presets);
        var dates = new DivSimple<>().addClass("dates");
        for (String field : new String[]{"From","To"}) {
            String edge = field.equals("From") ? "lo" : "hi";
            dates.add(new DivSimple<>().setTag("label").setText(field).setRenderTextBeforeChildren(true)
                .add(new Input<>().addAttribute("type","date").addAttribute("aria-label",field)
                    .addAttribute("[value]","iso("+edge+")").addAttribute("[max]","iso(today)")
                    .addAttribute("(change)","enterDate($any($event.target),'"+edge+"')")));
        }
        tools.add(dates);
        tools.add(new DivSimple<>().addClass("zoom")
            .add(new DivSimple<>("−").setTag("button").addAttribute("aria-label","Zoom out").addAttribute("(click)","zoom(2)"))
            .add(new DivSimple<>("{{hi-lo+1}} {{lo === hi ? 'day' : 'days'}}").addAttribute("aria-live","polite"))
            .add(new DivSimple<>("+").setTag("button").addAttribute("aria-label","Zoom in").addAttribute("(click)","zoom(0.5)")));
        add(tools);
        add(new NgIf<>("dateError").add(new DivSimple<>("{{dateError}}").addAttribute("role","alert")));
        var track = new DivSimple<>().addClass("brush").addAttribute("(pointerdown)","startDrag($event)")
            .addAttribute("(pointermove)","drag($event)").addAttribute("(pointerup)","endDrag($event)")
            .addAttribute("(pointercancel)","endDrag($event,true)");
        track.add(new NgFor<>("bin","bins","$index").add(new DivSimple<>().addClass("bin")
            .addAttribute("[style.height.%]","bin.height").addAttribute("[attr.title]","bin.label")));
        var window = new DivSimple<>().addClass("window").addAttribute("data-part","move")
            .addAttribute("[style.left.%]","100*(lo-floor)/span").addAttribute("[style.width.%]","100*(hi-lo+1)/span");
        for (String edge : new String[]{"lo","hi"}) {
            window.add(new DivSimple<>().addClass("grip").addClass(edge).addAttribute("data-part",edge));
        }
        add(track);
        track.add(window);
        add(new DivSimple<>().addClass("axis").add(new DivSimple<>("{{stamp(floor)}}"))
            .add(new DivSimple<>("Drag to select or move · Resize from either edge"))
            .add(new DivSimple<>("{{stamp(today)}}")));
    }

    static final String FIELDS = """
        today = this.day(new Date());
        floor = this.monthsAgo(12);
        lo = this.monthsAgo(3);
        hi = this.today;
        period = '3M';
        dateError = '';
        bins: {height:number,label:string}[] = [];
        private gesture?: {id:number, part:string, x:number, width:number, a:number, b:number, anchor:number};
        """;

    static final String METHODS = """
        // Local calendar dates represented as whole day numbers, independent of DST.
        day(d:Date) { return Date.UTC(d.getFullYear(),d.getMonth(),d.getDate())/86400000; }
        iso(n:number) { return new Date(n*86400000).toISOString().slice(0,10); }
        stamp(n:number) { return new Date(n*86400000).toLocaleDateString(undefined,
            {day:'numeric',month:'short',year:'numeric',timeZone:'UTC'}); }
        monthsAgo(n:number) {
            const d = new Date(this.today*86400000), m = d.getUTCMonth()-n, y = d.getUTCFullYear();
            return Math.min(Date.UTC(y,m,d.getUTCDate()),Date.UTC(y,m+1,0))/86400000;
        }
        get span() { return this.today-this.floor+1; }
        inside(n:number) { return n>=this.lo && n<=this.hi; }
        histogram(days:number[]) {
            const counts = Array<number>(96).fill(0);
            for (const d of days) {
                const i = Math.floor((d-this.floor)*counts.length/this.span);
                if (i>=0 && i<counts.length) counts[i]++;
            }
            const max = Math.log1p(Math.max(1,...counts));
            this.bins = counts.map((n,i)=>({
                height:5+90*Math.log1p(n)/max,
                label:this.stamp(this.floor+Math.ceil(i*this.span/counts.length))+' · '+n+' activities'
            }));
        }
        preset(p:string) {
            this.lo = p==='All' ? this.floor : p==='7D' ? this.today-6 : this.monthsAgo(p==='1Y'?12:parseInt(p));
            this.hi = this.today;
            this.applyRange(p);
        }
        applyRange(p='') {
            this.period=p;
            this.dateError='';
            this.filter(true);
        }
        enterDate(input:HTMLInputElement,edge:'lo'|'hi') {
            const value = input.valueAsNumber/86400000;
            if (!input.validity.valid || !input.value || value>this.today || value<0 ||
                (edge==='lo' ? value>this.hi : value<this.lo)) {
                input.value=this.iso(this[edge]);
                this.dateError='Choose a valid range from 1970 through today. The start must come first.';
                return;
            }
            this[edge]=value;
            this.floor=Math.min(this.floor,value);
            this.applyRange();
        }
        zoom(scale:number) {
            const size=Math.max(1,Math.min(this.span,Math.round((this.hi-this.lo+1)*scale)));
            const centered=Math.round((this.lo+this.hi-size+1)/2);
            this.lo=this.hi===this.today ? this.today-size+1 :
                Math.max(this.floor,Math.min(this.today-size+1,centered));
            this.hi=this.lo+size-1;
            this.applyRange();
        }
        startDrag(e:PointerEvent) {
            if (this.gesture || e.button!==0) return;
            const el=e.currentTarget as HTMLElement;
            const rect=el.getBoundingClientRect();
            el.setPointerCapture(e.pointerId);
            this.gesture={id:e.pointerId,part:(e.target as HTMLElement).dataset['part'] || 'new',
                x:e.clientX,width:rect.width,a:this.lo,b:this.hi,
                anchor:Math.min(this.today,this.floor+Math.floor((e.clientX-rect.left)*this.span/rect.width))};
            this.drag(e);
        }
        drag(e:PointerEvent) {
            const g=this.gesture;
            if (!g || e.pointerId!==g.id) return;
            const dx=Math.round((e.clientX-g.x)*this.span/g.width);
            switch(g.part) {
                case 'move':
                    this.lo=Math.max(this.floor,Math.min(this.today-(g.b-g.a),g.a+dx));
                    this.hi=this.lo+g.b-g.a;
                    break;
                case 'lo': this.lo=Math.max(this.floor,Math.min(g.b,g.a+dx)); break;
                case 'hi': this.hi=Math.min(this.today,Math.max(g.a,g.b+dx)); break;
                default:
                    this.lo=Math.max(this.floor,Math.min(g.anchor,g.anchor+dx));
                    this.hi=Math.min(this.today,Math.max(g.anchor,g.anchor+dx));
            }
        }
        endDrag(e:PointerEvent,cancel=false) {
            const g=this.gesture;
            if (!g || e.pointerId!==g.id) return;
            this.drag(e);
            this.gesture=undefined;
            if (cancel) { this.lo=g.a; this.hi=g.b; }
            else this.applyRange();
        }
        """;
}
