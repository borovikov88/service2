/* Development and cutting of the two independent PVC roll materials, in metres. */
const PoolLiner=(()=>{
  const G=PoolGeometry,C=PoolContour,lap=.10,rim=.05,eps=.00002,cache=new WeakMap();
  const key=p=>p.map(x=>Math.round(x*100000)).join(',');
  const mm=x=>Math.ceil((x-1e-8)*1000);
  const sum=(items,value)=>items.reduce((total,x)=>total+value(x),0);
  const mapRings=(rings,fn)=>rings.map(r=>r.map(fn));
  const transpose=rings=>rings.map(r=>r.map(([x,y])=>[y,x]).reverse());
  function groupedRings(rings){
    const groups=rings.filter(r=>G.signed(r)>0).map(r=>[r]);
    for(const hole of rings.filter(r=>G.signed(r)<0)){
      const owner=groups.filter(g=>G.inside(hole[0],[g[0]])).sort((a,b)=>G.signed(a[0])-G.signed(b[0]))[0];
      if(owner)owner.push(hole);
    }
    return groups;
  }
  function runs(start,end,limit){
    const result=[];
    for(let i=0;;i++){
      const lo=start+i*(limit-lap),hi=Math.min(end,lo+limit);
      if(hi-lo>eps)result.push([lo,hi]);
      if(hi>=end-eps)return result;
    }
  }
  // X is along the roll. Only adjoining panels receive the common 100 mm weld.
  function panels(surface,width,length,turned){
    const shape=turned?transpose(surface.shape):surface.shape;
    const b=G.bounds(shape),out=[];
    for(const [y,top] of runs(b.y0,b.y1,width))for(const [x,end] of runs(b.x0,b.x1,length)){
      const cut=G.intersect(shape,G.rect(x,y,end-x,top-y));
      for(const rings of groupedRings(cut)){
        const box=G.bounds(rings);
        out.push({surface,turned,rings,box,length:mm(box.x1-box.x0),width:mm(box.y1-box.y0)});
      }
    }
    return out;
  }
  // Guillotine cuts leave reusable rectangular offcuts; the template inside each
  // blank is trimmed afterwards. All stock and placement coordinates here are mm.
  function pack(pieces,rollWidth,rollLength){
    const rolls=[],W=Math.round(rollWidth*1000),L=Math.round(rollLength*1000);
    const order=[...pieces].sort((a,b)=>b.length*b.width-a.length*a.width||b.length-a.length);
    for(const p of order){
      let best=null;
      for(const roll of rolls)for(const slot of roll.free){
        if(p.length>slot.l||p.width>slot.w)continue;
        const extra=Math.max(0,slot.x+p.length-roll.used),waste=slot.l*slot.w-p.length*p.width;
        if(!best||extra<best.extra||(extra===best.extra&&waste<best.waste))best={roll,slot,extra,waste};
      }
      if(!best){
        const slot={x:0,y:0,l:L,w:W},roll={number:rolls.length+1,used:0,parts:[],free:[slot]};
        if(p.length>L||p.width>W)throw Error('Размер детали превышает выбранный рулон.');
        rolls.push(roll);best={roll,slot};
      }
      const {roll,slot}=best;
      roll.free.splice(roll.free.indexOf(slot),1);
      const put=(x,y,l,w)=>{if(l>0&&w>0)roll.free.push({x,y,l,w})};
      put(slot.x+p.length,slot.y,slot.l-p.length,slot.w);
      put(slot.x,slot.y+p.width,p.length,slot.w-p.width);
      p.x=slot.x;p.y=slot.y;p.roll=roll.number;
      roll.used=Math.max(roll.used,p.x+p.length);roll.parts.push(p);
    }
    return rolls;
  }
  function chooseLayout(surface,width,length){
    const first=panels(surface,width,length,surface.turn===true);
    if(surface.turn!=='auto')return first;
    const second=panels(surface,width,length,true);
    const cost=pieces=>sum(pack(pieces,width,length),r=>r.used);
    const a=cost(first),b=cost(second);
    return b<a||(b===a&&second.length<first.length)?second:first;
  }
  function stock(surfaces,width,length,prefix){
    const layouts=surfaces.map(s=>chooseLayout(s,width,length));
    let rolls=pack(layouts.flat(),width,length);
    const treads=surfaces.filter(s=>s.step);
    if(treads.length>1){
      // Concentric treads can share a blank. Preserve every individual tread
      // outline after nesting and compare against cutting them independently.
      const nested=chooseLayout({shape:G.unite(treads.flatMap(s=>s.shape)),turn:'auto'},width,length);
      const others=layouts.flatMap((panels,i)=>surfaces[i].step?[]:panels);
      const withNest=pack([...others.map(p=>({...p})),...nested],width,length);
      if(sum(withNest,r=>r.used)<=sum(rolls,r=>r.used)){
        rolls=withNest;
        for(const roll of rolls)roll.parts=roll.parts.flatMap(blank=>{
          if(blank.surface.name)return [blank];
          const details=[];
          for(const surface of treads){
            const rings=blank.turned?transpose(surface.shape):surface.shape;
            for(const cut of groupedRings(G.intersect(blank.rings,rings))){
              const box=G.bounds(cut);
              details.push({surface,turned:blank.turned,rings:cut,box,roll:roll.number,
                length:mm(box.x1-box.x0),width:mm(box.y1-box.y0),
                x:blank.x+(box.x0-blank.box.x0)*1000,y:blank.y+(box.y0-blank.box.y0)*1000,nested:true});
            }
          }
          return details;
        });
      }
    }
    const pieces=rolls.flatMap(r=>r.parts).sort((a,b)=>surfaces.indexOf(a.surface)-surfaces.indexOf(b.surface)||a.box.y0-b.box.y0||a.box.x0-b.box.x0);
    pieces.forEach((p,i)=>{p.id=prefix+(i+1)});
    const fullLength=Math.round(length*1000);
    for(const roll of rolls)roll.remaining=fullLength-roll.used;
    const linear=sum(rolls,r=>r.used)/1000,remaining=sum(rolls,r=>r.remaining)/1000;
    return {width,length,pieces,rolls,linear,remaining,area:linear*width,net:sum(surfaces,s=>s.net)};
  }
  function wallDevelopment(m){
    const offsets=[];let perimeter=0;
    for(const edge of m.edges){offsets.push(perimeter);perimeter+=edge.len}
    const profiles=[];
    for(const face of m.vertical.filter(f=>f.kind==='wall')){
      const i=PoolAnchors.wall(m.edges,C.mix(face.a,face.b,.5)).edge,e=m.edges[i];
      const at=p=>C.dist(p,e.a)<eps?0:C.dist(p,e.b)<eps?e.len:C.distanceAt(e,C.nearest(e,p));
      const a=[offsets[i]+at(face.a),face.lo[0]-m.top+rim+lap];
      const b=[offsets[i]+at(face.b),face.lo[1]-m.top+rim+lap];
      profiles.push(a[0]<=b[0]?[a,b]:[b,a]);
    }
    profiles.sort((a,b)=>a[0][0]-b[0][0]);
    const bottom=profiles.flat();
    // Closing seam follows the actual depth at the beginning of wall 1.
    for(const [a,b] of profiles){
      if(a[0]>=lap-eps)break;
      bottom.push([perimeter+a[0],a[1]]);
      const stop=Math.min(lap,b[0]);
      const t=b[0]>a[0]?(stop-a[0])/(b[0]-a[0]):0;
      bottom.push([perimeter+stop,a[1]+(b[1]-a[1])*t]);
    }
    const envelope=G.unite([G.positive([[0,0],[perimeter+lap,0],...bottom.reverse()])]);
    return {shape:envelope,maxHeight:Math.max(...profiles.flat().map(p=>p[1])),net:sum(m.vertical.filter(f=>f.kind==='wall'),f=>f.area)};
  }
  function chains(faces){
    const start=new Map(),end=new Set(),available=new Set(faces);
    for(const f of faces){
      const k=key(f.a);if(!start.has(k))start.set(k,[]);start.get(k).push(f);
      end.add(key(f.b));
    }
    const grouped=[];
    function trace(first){
      if(!available.has(first))return;
      const path=[];let f=first;
      while(f&&available.delete(f)){
        path.push(f);
        const last=f;
        f=(start.get(key(last.b))||[]).find(n=>available.has(n)&&Math.abs(last.hi[1]-n.hi[0])<eps&&Math.abs(last.lo[1]-n.lo[0])<eps);
      }
      grouped.push(path);
    }
    faces.filter(f=>!end.has(key(f.a))).forEach(trace);faces.forEach(trace);
    return grouped;
  }
  function uprightSurface(chain,name){
    const upper=[],lower=[];let at=0;
    for(const f of chain){
      upper.push([at,f.hi[0]-lap]);lower.push([at,f.lo[0]+lap]);
      at+=C.dist(f.a,f.b);
      upper.push([at,f.hi[1]-lap]);lower.push([at,f.lo[1]+lap]);
    }
    const closed=key(chain[0].a)===key(chain.at(-1).b);
    // Ends against adjoining faces are welded. A closed run has one end seam.
    if(!closed){upper.unshift([-lap,upper[0][1]]);lower.unshift([-lap,lower[0][1]])}
    upper.push([at+lap,upper.at(-1)[1]]);lower.push([at+lap,lower.at(-1)[1]]);
    return {name,shape:G.unite([G.positive([...upper,...lower.reverse()])]),net:sum(chain,f=>f.area),turn:false};
  }
  function horizontalSurfaces(m){
    const byDepth=new Map();
    for(const p of m.inner){
      const isStep=p.kind==='stair',step=isStep?m.steps.findIndex(s=>Math.abs(s.depth-p.v.a)<eps)+1:0;
      const k=[p.kind,p.v.a,p.v.b].join('/');
      if(!byDepth.has(k))byDepth.set(k,{step,v:p.v,parts:[],name:isStep?'Проступь '+step:p.kind==='pit'?'Дно углубления':'Дно'});
      byDepth.get(k).parts.push(...p.r);
    }
    const surfaces=[];
    for(const s of byDepth.values()){
      const factor=Math.hypot(1,s.v.b),rings=G.unite(s.parts);
      for(const group of groupedRings(rings)){
        surfaces.push({name:s.name,step:s.step,net:G.area(group)*factor,shape:mapRings(group,([x,y])=>[x*factor,y]),plan:group,plane:s.v,factor,turn:'auto'});
      }
    }
    // A continuous fold between two developed floor planes has no vertical face
    // to provide the weld. Extend one of the two panels along the joining edge.
    for(let i=0;i<surfaces.length;i++){
      const s=surfaces[i],extensions=[];
      for(const r of s.plan)for(let j=0;j<r.length;j++){
        const a=r[j],b=r[(j+1)%r.length],dist=C.dist(a,b);
        if(dist<eps)continue;
        const nx=(b[1]-a[1])/dist,ny=(a[0]-b[0])/dist,mid=C.mix(a,b,.5);
        const across=[mid[0]+nx*.00008,mid[1]+ny*.00008];
        if(!surfaces.slice(0,i).some(n=>G.inside(across,n.plan)&&[a,b].every(p=>Math.abs(G.z(s.plane,p)-G.z(n.plane,p))<eps)))continue;
        const p=[a[0]*s.factor,a[1]],q=[b[0]*s.factor,b[1]],l=C.dist(p,q);
        const dx=(q[1]-p[1])*lap/l,dy=(p[0]-q[0])*lap/l;
        extensions.push(G.positive([p,q,[q[0]+dx,q[1]+dy],[p[0]+dx,p[1]+dy]]));
      }
      s.outline=s.shape;
      if(extensions.length)s.shape=G.unite([...s.shape,...extensions]);
    }
    return surfaces.sort((a,b)=>a.step-b.step);
  }
  function exteriorEdges(m){
    const edges=[];
    const vertices=new Map(),wallTurns=new Map(),smoothTreads=new Map();
    const turn=(u,v)=>Math.atan2(u[0]*v[1]-u[1]*v[0],u[0]*v[0]+u[1]*v[1]);
    const vec=(a,b)=>[b[0]-a[0],b[1]-a[1]];
    m.edges.forEach((e,i)=>{
      edges.push({kind:'rim',points:Array.from({length:e.n+1},(_,j)=>e.at(j/e.n)),length:e.len});
      const before=m.edges[(i+m.edges.length-1)%m.edges.length];
      wallTurns.set(key(e.a),m.winding*turn(before.dir(1),e.dir(0)));
    });
    if(['half','round'].includes(m.s.stair)){
      for(const st of m.steps)for(const r of st.raw)r.forEach((p,i)=>{
        if(m.s.stair==='half'&&(i===0||i===r.length-1))return;
        smoothTreads.set(key(p),[vec(r[(i+r.length-1)%r.length],p),vec(p,r[(i+1)%r.length])]);
      });
    }
    function add(p,side,f){
      const k=key(p);if(!vertices.has(k))vertices.set(k,{incoming:[],outgoing:[]});vertices.get(k)[side].push(f);
    }
    for(const f of m.vertical){
      const len=Math.hypot(C.dist(f.a,f.b),f.hi[1]-f.hi[0]);
      if(f.kind!=='wall')edges.push({kind:f.kind==='stairSide'?'stair':'levels',points:[f.a,f.b],length:len});
      add(f.b,'incoming',f);add(f.a,'outgoing',f);
    }
    for(const [k,{incoming,outgoing}] of vertices){
      const intervals=[];
      for(const f of incoming)for(const n of outgoing){
        const low=Math.max(f.hi[1],n.hi[0]),high=Math.min(f.lo[1],n.lo[0]);if(high-low<eps)continue;
        const bothWalls=f.kind==='wall'&&n.kind==='wall';
        const u=vec(f.a,f.b),v=vec(n.a,n.b);
        const angle=bothWalls?(wallTurns.get(k)||0):turn(u,v);
        if(angle>=-.0002||angle<=-Math.PI+.0002)continue;
        const arc=smoothTreads.get(k);
        if(arc&&f.kind==='stairSide'&&n.kind==='stairSide'){
          const aligned=(u,v)=>Math.abs(Math.sin(turn(u,v)))<.003;
          if(aligned(u,arc[0])&&aligned(v,arc[1])||aligned(u,arc[1])&&aligned(v,arc[0]))continue;
        }
        intervals.push([low,high]);
      }
      let end=-Infinity,vertical=0;
      for(const [a,b] of intervals.sort((x,y)=>x[0]-y[0])){vertical+=Math.max(0,b-Math.max(a,end));end=Math.max(end,b)}
      if(vertical>0)edges.push({kind:'vertical',points:[incoming[0].b],length:vertical});
    }
    return edges;
  }
  function profiles(m){
    const edges=exteriorEdges(m),angle={rim:0,stair:0,levels:0,vertical:0};
    for(const edge of edges)angle[edge.kind]+=edge.length;
    angle.total=angle.rim+angle.stair+angle.levels+angle.vertical;
    angle.sticks=Math.ceil(Number(angle.total.toFixed(7))/2);
    const sloped=p=>p.kind==='floor'&&!p.tread&&Math.abs(p.v.b)>1e-9;
    const strip={hasSlope:m.inner.some(sloped),total:0};
    if(strip.hasSlope)G.walkBoundaries(m.inner,(p,n,a,b)=>{
      if(!sloped(p))return;
      const length=C.dist(a,b);
      // Interiors lie to the left of the oriented edge. Its outward normal must
      // point towards shallower water; the lower end and side walls get no strip.
      if((b[1]-a[1])*p.v.b>=0||Math.abs(b[0]-a[0])>1e-7*length)return;
      if(n&&(Math.abs(n.v.b-p.v.b)<1e-9||[a,b].some(q=>Math.abs(G.z(p.v,q)-G.z(n.v,q))>eps)))return;
      edges.push({kind:'strip',points:[a,b],length});
      strip.total+=length;
    });
    return {angle,strip,profileEdges:edges,profileLength:angle.total+strip.total};
  }
  function calculate(m){
    const s=m.s,width=Number(s.linerWidth),gripWidth=Number(s.linerGripWidth),wall=wallDevelopment(m);
    const direction=s.linerWallMode==='auto'?(wall.maxHeight<=width+eps?'horizontal':'vertical'):s.linerWallMode;
    const base=[{name:'Стены по периметру',...wall,turn:direction==='vertical'}],grip=[];
    const horizontals=horizontalSurfaces(m);
    for(const h of horizontals){
      base.push(h);
      if(h.step)grip.push({...h,shape:h.outline,name:'Накладка · проступь '+h.step});
    }
    const groups=new Map();
    for(const f of m.vertical.filter(f=>f.kind!=='wall')){
      const step=f.kind==='stairSide'?m.steps.findIndex(st=>Math.abs(st.depth-(f.hi[0]+f.hi[1])/2)<eps)+1:0;
      const name=step?'Подступенок / боковина '+step:f.kind==='pitSide'?'Стенка углубления':'Уступ дна';
      if(!groups.has(name))groups.set(name,[]);groups.get(name).push(f);
    }
    for(const [name,faces] of groups)for(const path of chains(faces))base.push(uprightSurface(path,name));
    return {direction,wallHeight:wall.maxHeight,base:stock(base,width,s.linerRollLength,'О'),grip:stock(grip,gripWidth,s.linerGripLength,'П'),...profiles(m)};
  }
  function of(m){
    if(m.s.liningMaterial!=='film')return null;
    if(!cache.has(m))cache.set(m,calculate(m));return cache.get(m);
  }
  return {of,lap,rim};
})();
