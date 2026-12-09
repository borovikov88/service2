/* Coordinates and depths are in metres. Depth is positive down from the waterline. */
const PoolGeometry = (() => {
  const C = ClipperLib, scale = 100000, EPS = 0.00002;
  const copy = p => [p[0],p[1]];
  const signed = r => r.reduce((s,p,i) => {const q=r[(i+1)%r.length];return s+(p[0]*q[1]-q[0]*p[1])/2},0);
  const area = paths => paths.reduce((s,r)=>s+signed(r),0);
  const length = (p,q) => Math.hypot(q[0]-p[0],q[1]-p[1]);
  const perimeter = rings => rings.reduce((s,r)=>s+r.reduce((v,p,i)=>v+length(p,r[(i+1)%r.length]),0),0);
  const positive = r => signed(r)<0 ? [...r].reverse() : r;
  const rect = (x,y,w,h) => [[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]];
  const asInts = rings => rings.map(r=>r.map(([x,y])=>({X:Math.round(x*scale),Y:Math.round(y*scale)})));
  const asFloats = rings => rings.map(r=>r.map(p=>[p.X/scale,p.Y/scale])).filter(r=>r.length>=3&&Math.abs(signed(r))>1e-10);
  function clip(a,b,method) {
    if(!a.length) return [];
    if(!b.length) return method===C.ClipType.ctIntersection?[]:a;
    const c=new C.Clipper(),out=[];
    c.AddPaths(asInts(a),C.PolyType.ptSubject,true);c.AddPaths(asInts(b),C.PolyType.ptClip,true);
    c.Execute(method,out,C.PolyFillType.pftNonZero,C.PolyFillType.pftNonZero);
    return asFloats(out);
  }
  const intersect=(a,b)=>clip(a,b,C.ClipType.ctIntersection);
  const subtract=(a,b)=>clip(a,b,C.ClipType.ctDifference);
  function unite(rings){
    if(!rings.length)return [];
    const c=new C.Clipper(),out=[];c.AddPaths(asInts(rings),C.PolyType.ptSubject,true);
    c.Execute(C.ClipType.ctUnion,out,C.PolyFillType.pftNonZero,C.PolyFillType.pftNonZero);return asFloats(out);
  }
  function grow(paths,d) {
    if(!d)return paths;
    const op=new C.ClipperOffset(5,0.0001*scale),out=[];
    op.AddPaths(asInts(paths),C.JoinType.jtMiter,C.EndType.etClosedPolygon);
    op.Execute(out,d*scale);return asFloats(out);
  }
  function bounds(paths) {
    const p=paths.flat();return {x0:Math.min(...p.map(v=>v[0])),x1:Math.max(...p.map(v=>v[0])),y0:Math.min(...p.map(v=>v[1])),y1:Math.max(...p.map(v=>v[1]))};
  }
  function inside(p,rings) {
    let hit=false;
    for(const r of rings)for(let i=0,j=r.length-1;i<r.length;j=i++){
      const a=r[i],b=r[j];
      if((a[1]>p[1])!==(b[1]>p[1]) && p[0]<(b[0]-a[0])*(p[1]-a[1])/(b[1]-a[1])+a[0])hit=!hit;
    }
    return hit;
  }
  function requireValue(ok,msg) {if(!ok)throw new Error(msg)}
  const orient=(a,b,p)=>(b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0]);
  function meets(a,b,c,d){
    if(Math.max(a[0],b[0])+EPS<Math.min(c[0],d[0])||Math.max(c[0],d[0])+EPS<Math.min(a[0],b[0])||Math.max(a[1],b[1])+EPS<Math.min(c[1],d[1])||Math.max(c[1],d[1])+EPS<Math.min(a[1],b[1]))return false;
    return orient(a,b,c)*orient(a,b,d)<=1e-12 && orient(c,d,a)*orient(c,d,b)<=1e-12;
  }
  function validateRing(r,limit=100) {
    requireValue(r.length>=3&&r.length<=limit,'Проверьте число точек контура.');
    requireValue(r.every(p=>p.length===2&&p.every(v=>Number.isFinite(v)&&Math.abs(v)<=1000)),'Проверьте координаты вершин в метрах.');
    for(let i=0;i<r.length;i++){
      const b=r[(i+1)%r.length];requireValue(length(r[i],b)>.00001,'Соседние вершины контура совпадают.');
      for(let j=i+2;j<r.length;j++)if(!(i===0&&j===r.length-1))requireValue(!meets(r[i],b,r[j],r[(j+1)%r.length]),'Стороны контура пересекаются. Измените координаты вершин.');
    }
    requireValue(Math.abs(signed(r))>.002,'Площадь контура слишком мала.');
  }
  function arcCount(radius,angle=2*Math.PI){
    const delta=2*Math.acos(Math.max(-1,1-.00035/Math.max(radius,.001)));
    return Math.max(12,Math.min(4096,Math.ceil(angle/delta/4)*4));
  }
  const plane=(a,b=0)=>({a,b});
  const z=(v,p)=>v.a+v.b*p[0]+(v.c||0)*p[1];
  function integral(rings,v) {
    let sum=0;
    for(const r of rings)for(let i=0;i<r.length;i++){
      const p=r[i],q=r[(i+1)%r.length],cross=p[0]*q[1]-q[0]*p[1];
      sum+=cross*(v.a/2+(v.b*(p[0]+q[0])+(v.c||0)*(p[1]+q[1]))/6);
    }
    return sum;
  }
  function band(rings,lo,hi) {
    if(hi-lo<1e-8||!rings.length)return [];
    return intersect(rings,rect(lo,-4000,hi-lo,8000));
  }
  function pieces(rings,s,b,under=false) {
    const add=(xs,depth)=>xs.length?{r:xs,v:depth,kind:'floor'}:null;
    if(s.floor==='flat'||Math.abs(s.d1-s.d2)<1e-9)return [add(rings,plane(s.d1))].filter(Boolean);
    if(s.floor==='levels'){
      let cut=b.x0+s.split;
      if(under)cut+=(s.d1>s.d2?1:-1)*s.wall/1000;
      return [add(band(rings,-3000,cut),plane(s.d1)),add(band(rings,cut,3000),plane(s.d2))].filter(Boolean);
    }
    const slope=(s.d2-s.d1)/(b.x1-b.x0);
    return [add(band(rings,-3000,b.x0),plane(s.d1)),add(band(rings,b.x0,b.x1),plane(s.d1-slope*b.x0,slope)),add(band(rings,b.x1,3000),plane(s.d2))].filter(Boolean);
  }
  const volume=parts=>parts.reduce((sum,p)=>sum+integral(p.r,p.v),0);
  function overlay(parts,shape,v,kind,mode,extra={}) {
    const after=[];
    for(const p of parts){
      let overlap=intersect(p.r,shape);
      if(overlap.length&&mode){
        const side=mode==='deeper'?1:-1;
        const slope=p.v.b-v.b;
        if(Math.abs(slope)<1e-10){
          if(side*(v.a-p.v.a)<=1e-10)overlap=[];
        }else{
          const x=(v.a-p.v.a)/slope;
          overlap=side*slope>0?band(overlap,-3000,Math.min(3000,x)):band(overlap,Math.max(-3000,x),3000);
        }
      }
      if(!overlap.length){after.push(p);continue}
      const rest=subtract(p.r,overlap);
      if(rest.length)after.push({...p,r:rest});
      after.push({...p,r:overlap,v,kind,...extra});
    }
    return after;
  }
  function splitPositions(rings,axis,c){
    const k=axis==='x'?1:0,u=1-k,values=[];
    for(const r of rings)for(let i=0;i<r.length;i++){
      const a=r[i],b=r[(i+1)%r.length];
      if((a[k]<=c&&b[k]>c)||(b[k]<=c&&a[k]>c))values.push(a[u]+(c-a[k])*(b[u]-a[u])/(b[k]-a[k]));
    }
    return values.sort((a,b)=>a-b);
  }
  function stairs(s,b,pool) {
    if(s.stair==='none')return [];
    const alongX=['left','right'].includes(s.side),start=['left','top'].includes(s.side);
    const transverse=alongX?[b.y0,b.y1]:[b.x0,b.x1];
    const span=transverse[1]-transverse[0];
    requireValue(s.stairAlong<=span+.00001,'Расстояние до оси лестницы превышает длину выбранной стороны.');
    const pos=transverse[0]+Math.max(span*.00005,Math.min(span*.99995,s.stairAlong));
    const hits=splitPositions(pool,alongX?'x':'y',pos);
    requireValue(hits.length>0,'В выбранном месте борт отсутствует. Измените положение лестницы.');
    const origin=start?hits[0]:hits[hits.length-1],sign=start?1:-1;
    const total=s.steps.reduce((a,t)=>a+t.t/1000,0);
    const toPlan=(u,v)=>alongX?[origin+sign*u,pos+v]:[pos+v,origin+sign*u];
    let run=0,depth=0,previous=[];const out=[];
    for(const st of s.steps){
      run+=st.t/1000;depth+=st.h/1000;let points;
      if(s.stair==='rect')points=[[0,-s.stairW/2],[run,-s.stairW/2],[run,s.stairW/2],[0,s.stairW/2]];
      else if(s.stair==='corner'){
        const a=run*Math.SQRT2,k=s.stairAlong>span/2?-1:1;points=[[0,0],[a,0],[0,k*a]];
      }else{
        const full=s.stair==='round',angle=full?2*Math.PI:Math.PI,n=arcCount(run,angle);
        points=Array.from({length:full?n:n+1},(_,i)=>{const t=-Math.PI/2+angle*i/n;return [(full?total:0)+run*Math.cos(t),run*Math.sin(t)]});
      }
      const raw=[positive(points.map(p=>toPlan(...p)))],foot=intersect(pool,raw);
      out.push({r:subtract(foot,previous),foot,raw,depth});previous=foot;
    }
    return out;
  }
  function walkBoundaries(parts,visit) {
    const endpoints=parts.flatMap(p=>p.r.flat());
    for(const p of parts)for(const ring of p.r)for(let i=0;i<ring.length;i++){
      const a=ring[i],b=ring[(i+1)%ring.length],dx=b[0]-a[0],dy=b[1]-a[1],len=Math.hypot(dx,dy);
      if(len<EPS)continue;
      const ticks=[0,1],tol=EPS*1.6;
      for(const q of endpoints){
        if(q[0]<Math.min(a[0],b[0])-tol||q[0]>Math.max(a[0],b[0])+tol||q[1]<Math.min(a[1],b[1])-tol||q[1]>Math.max(a[1],b[1])+tol)continue;
        const vx=q[0]-a[0],vy=q[1]-a[1],t=(vx*dx+vy*dy)/(len*len);
        if(t>tol/len&&t<1-tol/len&&Math.abs(dx*vy-dy*vx)<tol*len)ticks.push(t);
      }
      ticks.sort((u,v)=>u-v);
      for(let j=0;j<ticks.length-1;j++){
        const f=ticks[j],g=ticks[j+1];if((g-f)*len<EPS)continue;
        const mid=(f+g)/2,offset=Math.min(.00012,(g-f)*len/8);
        const across=[a[0]+dx*mid+dy/len*offset,a[1]+dy*mid-dx/len*offset];
        const n=parts.find(k=>inside(across,k.r));
        const l=[a[0]+dx*f,a[1]+dy*f],r=[a[0]+dx*g,a[1]+dy*g];
        visit(p,n,l,r);
      }
    }
  }
  function collectFaces(parts,top){
    const faces=[];
    walkBoundaries(parts,(p,n,l,r)=>{
      const other=n?n.v:plane(top);
        const h0=z(p.v,l)-z(other,l),h1=z(p.v,r)-z(other,r);
        if(Math.max(h0,h1)<EPS)return;
        let start=l,end=r;
        if(h0*h1<0){
          const crossing=PoolContour.mix(l,r,h0/(h0-h1));
          if(h0<0)start=crossing;else end=crossing;
        }
        const kind=!n?'wall':p.kind==='pit'||n.kind==='pit'?'pitSide':p.kind==='stair'||n.kind==='stair'?'stairSide':'riser';
        const lo=[z(p.v,start),z(p.v,end)],hi=[z(other,start),z(other,end)];
        faces.push({kind,a:start,b:end,v:p.v,lo,hi,area:(lo[0]-hi[0]+lo[1]-hi[1])/2*length(start,end)});
    });
    return faces;
  }
  // Clip a footprint where an affine depth is at or below an elevation (positive down).
  function deeperPart(r,v,depth){
    if(!r.length)return [];
    const b=bounds(r),corners=rect(b.x0-.01,b.y0-.01,b.x1-b.x0+.02,b.y1-b.y0+.02)[0],cut=[];
    for(let i=0;i<4;i++){
      const a=corners[i],c=corners[(i+1)%4],da=z(v,a)-depth,dc=z(v,c)-depth;
      if(da>=0)cut.push(a);
      if((da<0)!==(dc<0)){const t=da/(da-dc);cut.push([a[0]+t*(c[0]-a[0]),a[1]+t*(c[1]-a[1])])}
    }
    return cut.length>=3?intersect(r,[cut]):[];
  }
  function haunchFaces(outer,ring,run,drop,depth){
    if(!drop)return [];
    // Each straight piece (including a chord of a curved wall) has its own soffit plane.
    // At a re-entrant corner the concrete follows the closer of the two wall faces.
    let remaining=subtract(ring,outer);
    const faces=[];
    for(const path of outer){
      const normals=path.map((a,i)=>{const b=path[(i+1)%path.length],l=length(a,b);return [(b[1]-a[1])/l,(a[0]-b[0])/l]});
      const rim=path.map((p,i)=>{
        const n=normals[i],before=normals[(i+path.length-1)%path.length],den=Math.max(1e-8,1+n[0]*before[0]+n[1]*before[1]);
        return p.map((c,k)=>c+run*(before[k]+n[k])/den);
      });
      for(let i=0;i<path.length;i++){
        const j=(i+1)%path.length,a=path[i],n=normals[i],b=-drop*n[0]/run,c=-drop*n[1]/run;
        const v={a:depth-b*a[0]-c*a[1],b,c},quad=[positive([a,path[j],rim[j],rim[i]])];
        const fresh=intersect(remaining,quad),box2=bounds(quad);
        // Offset fronts can meet across a narrow inlet before reaching their full width.
        const overlaps=[];
        for(const f of faces){
          const box=f.box;
          if(box2.x1<=box.x0+EPS||box2.x0>=box.x1-EPS||box2.y1<=box.y0+EPS||box2.y0>=box.y1-EPS)continue;
          const overlap=intersect(f.r,quad);
          if(!overlap.length)continue;
          const take=deeperPart(overlap,{a:v.a-f.v.a,b:v.b-f.v.b,c:v.c-f.v.c},0);
          if(take.length){f.r=subtract(f.r,take);overlaps.push(...take)}
        }
        const r=overlaps.length?unite([...fresh,...overlaps]):fresh;
        if(r.length)faces.push({r,v,box:bounds(r)});
        if(fresh.length)remaining=subtract(remaining,fresh);
      }
    }
    // Clipper can bevel very acute mitres; interpolate their small residual faces.
    if(remaining.length){
      const distance=p=>Math.sqrt(Math.min(...outer.flatMap(path=>path.map((a,i)=>{
        const q=path[(i+1)%path.length],dx=q[0]-a[0],dy=q[1]-a[1];
        const t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/(dx*dx+dy*dy)));
        return (p[0]-a[0]-t*dx)**2+(p[1]-a[1]-t*dy)**2;
      }))));
      for(const [a,b,c] of PoolMesh.triangulate(remaining,p=>depth-drop*Math.min(1,distance(p)/run))){
        const det=orient(a,b,c);if(Math.abs(det)<1e-12)continue;
        const x=((b[2]-a[2])*(c[1]-a[1])-(c[2]-a[2])*(b[1]-a[1]))/det;
        const y=((b[0]-a[0])*(c[2]-a[2])-(c[0]-a[0])*(b[2]-a[2]))/det;
        faces.push({r:[positive([a,b,c].map(copy))],v:{a:a[2]-x*a[0]-y*a[1],b:x,c:y}});
      }
    }
    return faces.filter(f=>f.r.length);
  }
  function gutter(s,outer) {
    if(s.type!=='overflow')return null;
    const w=s.gW/1000,h=s.gD/1000,t=s.gT/1000,baseT=s.gBaseT/1000,near=s.gNear/1000,slot=s.slot/1000,lip=s.cover/1000;
    const body=near+w+t,baseDepth=h+baseT,sloped=s.gIncline==='sloped';
    const seat=s.gSeat==='on',seatDrop=s.gSeatDrop/1000,extent=body+(seat?s.gSeatW/1000:0);
    const drop=sloped?s.gHaunchDrop/1000:0,run=sloped?(s.gHaunchRun/1000||extent):0,depth=baseDepth+drop;
    requireValue(run<=extent+1e-9,'Вылет скоса должен помещаться под жёлобом. Полный вылет — '+Math.round(extent*1000)+' мм.');
    let prof;
    if(s.channel==='trap'){
      const b=s.gBottom/1000;requireValue(b<=w,'Ширина дна жёлоба должна быть не больше ширины сверху.');
      const start=(w-b)*s.gBottomPos/100;prof=[[0,0],[start,h],[start+b,h],[w,0]];
    }else if(s.channel==='arc'){
      prof=Array.from({length:33},(_,i)=>{const a=Math.PI*i/32;return [w*(1-Math.cos(a))/2,h*Math.sin(a)]});
    }else if(s.channel==='slot'){
      requireValue(slot<w&&lip<h,'Щель должна быть уже камеры, а перекрытие тоньше глубины жёлоба.');
      const l=(w-slot)*s.gSlotPos/100;prof=[[l,0],[l,lip],[0,lip],[0,h],[w,h],[w,lip],[l+slot,lip],[l+slot,0]];
    }else prof=[[0,0],[0,h],[w,h],[w,0]];
    prof=prof.map(([x,d])=>[near+x,d]);
    if(seat)requireValue(seatDrop<baseDepth,'Опорная полка под террасу должна находиться выше низа лотка.');
    function envelope(withSeat,withHaunch=sloped){
      const walk=[[body,0]];
      if(withSeat){if(seatDrop>0)walk.push([body,seatDrop]);walk.push([extent,seatDrop])}
      walk.push([withSeat?extent:body,baseDepth]);
      if(withHaunch&&length(walk.at(-1),[run,baseDepth])>1e-7)walk.push([run,baseDepth]);
      walk.push([0,withHaunch?depth:baseDepth],[0,0]);return walk;
    }
    const wallPath=envelope(seat),cache=new Map(),base=area(outer);
    function at(s){const key=Math.round(s*1e7);if(!cache.has(key)){const r=grow(outer,s);cache.set(key,{r,area:area(r)-base,per:perimeter(r)})}return cache.get(key)}
    function sweep(points){
      let volume=0,lining=0;
      for(let i=0;i<points.length-1;i++){
      const [x,y]=points[i],[u,v]=points[i+1],a=at(x),b=at(u);
      if(Math.abs(x-u)<1e-9){lining+=a.per*Math.abs(v-y);continue}
      const mid=at((x+u)/2);
      volume+=v*b.area-y*a.area-(v-y)*(a.area+4*mid.area+b.area)/6;
      lining+=Math.abs(b.area-a.area)*Math.hypot(x-u,y-v)/Math.abs(x-u);
      }return {volume,lining};
    }
    const cavity=sweep(prof),gross=-sweep(wallPath).volume,grossSquare=sloped?-sweep(envelope(seat,false)).volume:gross;
    const seatV=seat?grossSquare+sweep(envelope(false,false)).volume:0;
    const bevel=haunchFaces(outer,at(run).r,run,drop,depth);
    const underside=[...bevel,{r:subtract(at(extent).r,at(run).r),v:plane(baseDepth)}];
    const haunchV=gross-grossSquare;
    const wall=s.wall/1000;
    const profileOutline=[[-wall,0],...prof,...wallPath.slice(0,-1),[0,depth+.045],[-wall,depth+.045]];
    return {profileOutline,wall,w,h,t,baseT,near,depth,baseDepth,run,drop,body,extent,wallPath,prof,at,bevel,underside,boundary:at(extent).r,voidV:cavity.volume,lining:cavity.lining,length:at(near+w/2).per,concrete:gross-cavity.volume,seatV,haunchV};
  }
  function grouped(parts){
    const groups=new Map();
    for(const p of parts){
      const key=p.v.a.toFixed(9)+'/'+p.v.b.toFixed(9);
      if(!groups.has(key))groups.set(key,{r:[],v:p.v,kind:'floor'});
      groups.get(key).r.push(...p.r);
    }
    return [...groups.values()].map(p=>({...p,r:unite(p.r)}));
  }
  function zonesFloor(s,pool,edges,base){
    const zones=s.zones.map((zone,index)=>{
      const r=PoolAnchors.prepare({pool,edges},zone);
      return {...zone,r,index,fillVolume:0};
    });
    for(let i=0;i<zones.length;i++)for(let j=0;j<i;j++)
      requireValue(area(intersect(zones[i].r,zones[j].r))<1e-6,'Зоны «'+zones[i].name+'» и «'+zones[j].name+'» перекрываются. Совместите их границы.');
    let target=base;
    for(const z of zones)target=overlay(target,z.r,plane(z.depth),'floor',null,{zone:z.index});
    const contacts=zones.map(()=>new Map()),stepped=zones.filter(zone=>zone.transition==='steps');
    if(stepped.length)walkBoundaries(target,(p,n,a,b)=>{
      if(!n||p.zone===undefined||p.zone===n.zone||zones[p.zone].transition!=='steps')return;
      const adjacent=zones[n.zone],count=adjacent?.transition==='steps'?adjacent.n:0;
      const key=[count,n.v.a,n.v.b].join('/'),groups=contacts[p.zone];
      if(!groups.has(key))groups.set(key,{count,v:n.v,parts:new Set(),edges:[]});
      const group=groups.get(key);group.parts.add(n);group.edges.push([a,b]);
    });
    let parts=target;
    for(const zone of stepped){
      const neighbors=[...contacts[zone.index].values()].map(n=>({...n,r:unite([...n.parts].flatMap(p=>p.r))}));
      for(let j=zone.n;j>=1;j--){
        for(const n of neighbors){
          if(Math.abs(n.v.b)<1e-10&&Math.abs(n.v.a-zone.depth)<1e-8)continue;
          const k=(n.count+j)/(n.count+zone.n+1);
          const width=j*zone.run/1000,offset=new C.ClipperOffset(5,.0001*scale),mask=[];
          offset.AddPaths(asInts(n.edges),C.JoinType.jtMiter,C.EndType.etOpenSquare);
          offset.Execute(mask,width*scale);
          const strip=intersect(intersect(zone.r,grow(n.r,width)),asFloats(mask));
          if(strip.length)parts=overlay(parts,strip,plane(n.v.a*(1-k)+zone.depth*k,n.v.b*(1-k)),'floor',null,{zone:zone.index,tread:j});
        }
      }
      requireValue(parts.some(p=>p.zone===zone.index&&!p.tread&&area(p.r)>.0001),'Ступени заняли всю зону «'+zone.name+'». Уменьшите число или ширину проступей.');
    }
    return {parts,zones};
  }
  function extendedFloor(base,pool,outer,initial,t,top){
    const wallRing=subtract(outer,pool);let wall=initial.map(p=>({...p,r:intersect(p.r,wallRing)})).filter(p=>p.r.length);
    const r=pool[0],norm=r.map((a,i)=>{const b=r[(i+1)%r.length],l=length(a,b);return [(b[1]-a[1])/l,(a[0]-b[0])/l]});
    const corners=r.map((a,i)=>{const n=norm[i],m=norm[(i+r.length-1)%r.length],div=Math.max(.02,1+n[0]*m[0]+n[1]*m[1]);return [a[0]+t*(n[0]+m[0])/div,a[1]+t*(n[1]+m[1])/div]});
    const strips=[];
    for(const face of collectFaces(base,top).filter(f=>f.kind==='wall')){
      const mid=PoolContour.mix(face.a,face.b,.5);
      const i=r.findIndex((a,i)=>{const b=r[(i+1)%r.length];return Math.abs(orient(a,b,mid))<.00003*length(a,b)&&mid[0]>=Math.min(a[0],b[0])-.00002&&mid[0]<=Math.max(a[0],b[0])+.00002&&mid[1]>=Math.min(a[1],b[1])-.00002&&mid[1]<=Math.max(a[1],b[1])+.00002});
      if(i<0)continue;
      const j=(i+1)%r.length;
      const out=p=>length(p,r[i])<.00003?corners[i]:length(p,r[j])<.00003?corners[j]:[p[0]+t*norm[i][0],p[1]+t*norm[i][1]];
      strips.push({r:[positive([face.a,face.b,out(face.b),out(face.a)])],v:face.v});
    }
    for(const q of grouped(strips))wall=overlay(wall,q.r,q.v,'floor');
    const natural=grouped([...base,...wall]);
    let under=natural;
    for(const q of natural)under=overlay(under,grow(q.r,t),q.v,'floor','deeper');
    return {natural,under};
  }
  function smoothRoomPath(edges,direction,chosen){
    const sums=[0];
    for(const e of edges)sums.push(sums.at(-1)+e.len);
    const total=sums.at(-1);
    let anchor=sums[chosen]+edges[chosen].len/2;
    if(direction){
      let best=-Infinity;
      edges.forEach((e,i)=>{
        for(let j=0;j<=e.n;j++){
          const u=j/e.n,p=e.at(u),score=p[0]*direction[0]+p[1]*direction[1];
          if(score>best){best=score;anchor=sums[i]+u*e.len}
        }
      });
    }
    const locate=t=>{
      const d=((anchor+(t-.5)*total/2)%total+total)%total;
      let i=0;while(i+1<edges.length&&sums[i+1]<d)i++;
      return {e:edges[i],u:(d-sums[i])/edges[i].len};
    };
    return {n:Math.max(80,edges.reduce((sum,e)=>sum+e.n,0)),at:t=>{const {e,u}=locate(t);return e.at(u)},dir:t=>{const {e,u}=locate(t);return e.dir(u)}};
  }
  function technicalRoom(s,pool,outer,edges,g,top,legacy){
    if(s.room!=='attached')return null;
    const directions={top:[0,-1],bottom:[0,1],left:[-1,0],right:[1,0]},sign=Math.sign(signed(PoolContour.sample(edges)));
    let chosen=s.roomEdge,path;
    const circle=edges[0].center&&edges.every(e=>e.center&&length(e.center,edges[0].center)<.00001&&Math.abs(e.radius-edges[0].radius)<.00001);
    if(s.roomSide!=='edge'&&(circle||s.shape==='ell')){
      const center={right:0,bottom:1,left:2,top:3}[s.roomSide],rx=circle?edges[0].radius:s.L/2,ry=circle?rx:s.W/2;
      const middle=circle?edges[0].center:[rx,ry];
      const angle=t=>(center-1+2*t)*Math.PI/2;
      path={n:Math.max(64,...edges.map(e=>e.n*2)),at:t=>[middle[0]+rx*Math.cos(angle(t)),middle[1]+ry*Math.sin(angle(t))],dir:t=>{const x=-rx*Math.sin(angle(t)),y=ry*Math.cos(angle(t)),l=Math.hypot(x,y);return [x*sign/l,y*sign/l]}};
    }else{
      if(s.roomSide!=='edge'){
        const direction=directions[s.roomSide],bb=bounds(pool);
        const score=e=>{const d=e.dir(.5),pt=e.at(.5);return (d[1]*direction[0]-d[0]*direction[1])*sign*10+(direction[0]*(pt[0]-bb.x0)/(bb.x1-bb.x0)+direction[1]*(pt[1]-bb.y0)/(bb.y1-bb.y0))*.5+Math.min(e.len,.99)*.001};
        chosen=edges.reduce((best,e,i)=>score(e)>score(edges[best])+1e-8?i:best,0);
      }
      requireValue(chosen>=0&&chosen<edges.length,'Выберите существующую стену для техпомещения.');path=edges[chosen];
      // An inserted construction point must not interrupt a continuous wall.
      const smooth=edges.every((e,i)=>e.center&&Math.sign(e.k)===Math.sign(path.k)&&length(e.dir(1),edges[(i+1)%edges.length].dir(0))<.055);
      if(smooth&&!circle&&(s.roomSide!=='edge'||s.roomL>path.len))path=smoothRoomPath(edges,directions[s.roomSide],chosen);
      else if(!path.ell&&!circle){
        const first=path,matches=e=>first.k?e.center&&length(e.center,first.center)<.00003&&Math.sign(e.k)===Math.sign(first.k):!e.k&&!e.ell&&length(e.dir(.5),first.dir(.5))<.00001;
        let a=chosen,b=chosen,count=1;
        while(count<edges.length&&matches(edges[(a+edges.length-1)%edges.length])){a=(a+edges.length-1)%edges.length;count++}
        while(count<edges.length&&matches(edges[(b+1)%edges.length])){b=(b+1)%edges.length;count++}
        if(count>1){
          let sweep=0;for(let i=0;i<count;i++)sweep+=edges[(a+i)%edges.length].sweep||0;
          path=PoolContour.edge(edges[a].a,edges[b].b,Math.tan(sweep/4));
        }
      }
    }
    const t=s.wall/1000,rt=s.roomWall/1000,slab=s.roomSlab/1000,roof=s.roomRoof/1000;
    const offset=(u,d)=>{const a=path.at(u),dir=path.dir(u);return [a[0]+sign*d*dir[1],a[1]-sign*d*dir[0]]};
    const samples=Math.max(16,path.n),chain=[0];for(let i=1;i<=samples;i++)chain.push(chain[i-1]+length(offset((i-1)/samples,t),offset(i/samples,t)));
    const available=chain.at(-1),start=legacy?Math.max(0,available-s.roomL)*legacy.roomPos/100:s.roomAlong;
    requireValue(s.roomL<=available+.0001,'Помещение длиннее выбранной стены ('+available.toFixed(2).replace('.',',')+' м). Выберите другую стену или уменьшите длину.');
    requireValue(start+s.roomL<=available+.0001,'Помещение выходит за конец стены. Уменьшите отступ от её начала или длину помещения.');
    const atDistance=x=>{let i=1;while(i<samples&&chain[i]<x)i++;return Math.max(0,Math.min(1,(i-1+(x-chain[i-1])/Math.max(1e-9,chain[i]-chain[i-1]))/samples))};
    const a=atDistance(Math.max(0,start)),b=atDistance(Math.min(available,start+s.roomL));
    const us=[a,...Array.from({length:samples-1},(_,i)=>(i+1)/samples).filter(u=>u>a+1e-8&&u<b-1e-8),b];
    const footprint=[positive([...us.map(u=>offset(u,0)),...us.slice().reverse().map(u=>offset(u,t+s.roomW))])];
    requireValue(area(intersect(footprint,pool))<Math.max(.0005,s.roomL*.0006),'Помещение пересекает другую часть чаши. Смените стену, вылет или положение.');
    const ip=subtract(footprint,outer),op=subtract(grow(ip,rt),outer);
    requireValue(area(ip)>.005&&ip.length===1,'Для техпомещения не хватает места с этой стороны.');
    const back=intersect(grow(footprint,rt),subtract(outer,pool));
    const roofTop=top+s.roomDrop/1000,ceil=roofTop+roof,d=ceil+s.roomH;
    // The common wall belongs to the bowl. Recess just the part occupied by the gutter.
    const partition=r=>{
      let level=r;
      const parts=[];
      if(g&&g.depth>roofTop)for(const face of g.underside){
        const overlap=deeperPart(intersect(r,face.r),face.v,roofTop);
        if(overlap.length){parts.push({r:overlap,v:face.v});level=subtract(level,overlap)}
      }
      if(level.length)parts.push({r:level,v:plane(roofTop)});
      return parts.map(p=>({...p,top:p.v.a}));
    };
    const wallParts=partition(subtract(op,ip));
    if(!g)for(const p of wallParts){p.v.a+=roof;p.top+=roof}
    const roofParts=[];
    const roofFace=(r,v,bottom)=>{if(r.length)roofParts.push({r,v,bottom})};
    if(roof){
      const high=plane(roofTop),low=plane(ceil);
      if(!g)roofFace(op,high,low);
      else{
        // Keep the slab at its design elevation. Intersect its thickness with the free space.
        roofFace(subtract(ip,g.boundary),high,low);
        if(s.gSeat==='on'&&roofTop<s.gSeatDrop/1000){
          const seat=intersect(ip,subtract(g.boundary,g.at(g.body).r));
          roofFace(seat,high,plane(Math.min(ceil,s.gSeatDrop/1000)));
        }
        for(const face of g.underside){
          const band=intersect(ip,face.r);
          const underTop=deeperPart(band,face.v,roofTop+.000001);
          roofFace(subtract(band,underTop),high,low);
          roofFace(subtract(underTop,deeperPart(underTop,face.v,ceil-.000001)),face.v,low);
        }
      }
    }
    requireValue(wallParts.every(p=>p.r.every(r=>r.every(pt=>z(p.v,pt)<d)))&&roofParts.every(p=>p.r.every(r=>r.every(pt=>z(p.bottom,pt)<d))),'Жёлоб занимает всю высоту техпомещения.');
    function roomBox(l,w,along,across){
      const u=atDistance(start+along+l/2),axis=path.dir(u),away=[axis[1]*sign,-axis[0]*sign],center=offset(u,t+across+w/2);
      const rect=(l,w)=>[positive([[-1,-1],[1,-1],[1,1],[-1,1]].map(([x,y])=>center.map((v,k)=>v+axis[k]*x*l/2+away[k]*y*w/2)))];
      return {r:rect(l,w),rect,axis,away,center,along,across};
    }
    let hatch=null;
    if(roof&&s.hatch==='on'){
      const lengthM=s.hatchL/1000,widthM=s.hatchW/1000;
      const clear=g?subtract(ip,g.boundary):ip;
      const positions=[[s.hatchOffsetAlong,s.hatchOffsetAcross]];
      if(legacy){
        const along=legacy.hatchAlong/100,across=legacy.hatchAcross/100,old=[[along,across]];
        for(let i=0;i<=16;i++)for(let j=0;j<=16;j++)old.push([i/16,j/16]);
        const delta=v=>Math.hypot((v[0]-along)*s.roomL,(v[1]-across)*s.roomW);
        old.sort((v,w)=>delta(v)-delta(w));
        positions.splice(0,1,...old.map(([i,j])=>[(s.roomL-lengthM)*i,(s.roomW-widthM)*j]));
      }
      for(const [along,across] of positions){
        if(along<0||across<0||along+lengthM>s.roomL+.00001||across+widthM>s.roomW+.00001)continue;
        const box=roomBox(lengthM,widthM,along,across);
        if(area(subtract(box.r,clear))>.000002)continue;
        hatch={...box,length:lengthM,width:widthM,depth:roofTop};break;
      }
    }
    let sump=null;
    if(s.sump==='on'){
      const wall=s.sumpWall/1000,base=s.sumpSlab/1000,length=s.sumpL,width=s.sumpW,depth=s.sumpDepth;
      const l=length+2*wall,w=width+2*wall,box=roomBox(l,w,s.sumpAlong,s.sumpAcross);
      requireValue(s.sumpAlong+l<=s.roomL+.00001&&s.sumpAcross+w<=s.roomW+.00001&&area(subtract(box.r,ip))<.000005,'Приямок с учётом толщины стен выходит за внутренние границы техпомещения. Измените размеры или отступы.');
      const ro=box.r,r=box.rect(length,width),wallV=(area(ro)-area(r))*depth,baseV=area(ro)*base;
      sump={r,ro,center:box.center,length,width,depth,wall,base,wallV,baseV,concrete:wallV+baseV};
    }
    for(const part of roofParts)if(hatch)part.r=subtract(part.r,hatch.r);
    const slabV=(area(op)-(sump?area(sump.ro):0))*slab,wallV=wallParts.reduce((v,p)=>v+area(p.r)*d-integral(p.r,p.v),0);
    const roofV=roofParts.reduce((v,p)=>v+integral(p.r,p.bottom)-integral(p.r,p.v),0);
    return {attached:true,chosen,start,available,ip,op,back,top:ceil,roofTop,roof,d,slab,slabV,wallV,roofV,wallParts,roofParts,hatch,sump,extension:0,concrete:slabV+wallV+roofV+(sump?.concrete||0),shared:us.map(u=>offset(u,t)),center:offset((a+b)/2,t+s.roomW/2)};
  }
  function migrateOffsets(s,old){
    const edges=PoolContour.of(s),pool=[positive(PoolContour.sample(edges))],b=bounds(pool);
    const percent=(k,d)=>Math.min(100,Math.max(0,PoolState.parse(old[k]??d)));
    s.stairAlong=(['left','right'].includes(s.side)?b.y1-b.y0:b.x1-b.x0)*percent('position',50)/100;
    const offsets={roomPos:percent('roomPos',50),hatchAlong:percent('hatchAlong',50),hatchAcross:percent('hatchAcross',65)};
    s.hatchOffsetAlong=Math.max(0,s.roomL-s.hatchL/1000)*offsets.hatchAlong/100;
    s.hatchOffsetAcross=Math.max(0,s.roomW-s.hatchW/1000)*offsets.hatchAcross/100;
    if(s.room==='attached'){
      const outer=grow(pool,s.wall/1000),g=s.type==='overflow'?gutter(s,outer):null;
      const r=technicalRoom(s,pool,outer,edges,g,s.type==='overflow'?0:-s.free/1000,offsets);
      s.roomAlong=r.start;
      if(r.hatch){s.hatchOffsetAlong=r.hatch.along;s.hatchOffsetAcross=r.hatch.across}
    }
    PoolFittings.migrateWallDistances(s,edges);
  }
  function jets(n,b,parts) {
    if(!n)return [];
    const L=b.x1-b.x0,W=b.y1-b.y0,rows=Math.max(1,Math.round(Math.sqrt(n*W/L))),cols=Math.ceil(n/rows);
    const zones=parts.filter(p=>p.kind==='floor'),depthAt=p=>zones.find(r=>inside(p,r.r));
    const candidates=[];
    const nx=Math.min(100,Math.max(14,cols*6)),ny=Math.min(100,Math.max(14,rows*6));
    for(let j=0;j<ny;j++)for(let i=0;i<nx;i++){
      const p=[b.x0+(i+.5)*L/nx,b.y0+(j+.5)*W/ny],zone=depthAt(p);
      if(zone)candidates.push({p,d:z(zone.v,p)});
    }
    const used=[],limit=Math.min(.22,Math.sqrt(L*W/n)*.20);
    for(let j=0,k=0;j<rows&&k<n;j++){
      const count=Math.ceil((n-k)/(rows-j));
      for(let i=0;i<count;i++,k++){
        const ideal=[b.x0+(i+.5)*L/count,b.y0+(j+.5)*W/rows],zone=depthAt(ideal);
        if(zone&&used.every(v=>length(v.p,ideal)>limit)){used.push({p:ideal,d:z(zone.v,ideal)});continue}
        let best=null,dist=Infinity;
        for(const v of candidates){const delta=length(v.p,ideal);if(delta<dist&&used.every(u=>length(u.p,v.p)>limit)){best=v;dist=delta}}
        if(best)used.push(best);
      }
    }
    return used;
  }
  function build(s) {
    const edges=PoolContour.of(s),ring=PoolContour.sample(edges);
    if(s.shape==='custom')validateRing(ring,12000);
    const pool=[positive(ring)],b=bounds(pool),outer=grow(pool,s.wall/1000),tb=s.slab/1000,top=s.type==='skimmer'?-s.free/1000:0;
    requireValue(area(pool)>.002,'Проверьте размеры чаши.');
    if(s.floor==='levels')requireValue(s.split>0&&s.split<b.x1-b.x0,'Граница уровней должна находиться внутри длины чаши.');
    let base=pieces(pool,s,b),structure=base,unshifted=pieces(outer,s,b),shell=pieces(outer,s,b,true),zones=[];
    if(s.zones.length){
      const zoned=zonesFloor(s,pool,edges,base);base=zoned.parts;zones=zoned.zones;
      const profiled=base.filter(p=>zones[p.zone]?.construction==='profile');
      for(const p of profiled)structure=overlay(structure,p.r,p.v,'floor');
      if(profiled.length){const ext=extendedFloor(structure,pool,outer,unshifted,s.wall/1000,top);unshifted=ext.natural;shell=ext.under}
      for(const p of base){
        const zone=zones[p.zone];if(zone?.construction!=='fill')continue;
        for(const support of structure){
          const overlap=intersect(support.r,p.r);
          requireValue(!overlap.some(r=>r.some(pt=>z(p.v,pt)>z(support.v,pt)+EPS)),'Надбетонка «'+zone.name+'» опускается ниже несущей плиты. Уменьшите глубину зоны или выберите перепад плиты.');
          zone.fillVolume+=integral(overlap,support.v)-integral(overlap,p.v);
        }
      }
    }
    const fill=zones.reduce((v,q)=>v+q.fillVolume,0),g=gutter(s,outer);
    const floorSlab=area(outer)*tb,wall=volume(unshifted)-volume(structure)-top*(area(outer)-area(pool)),web=volume(shell)-volume(unshifted);
    let inner=base,under=shell,pit=null,pitConcrete=0,ext=null;
    const notes=[];
    if(s.pit!=='none'){
      if(s.pit==='inside'){
        const r=rect(b.x0+s.pX-s.pL/2,b.y0+s.pY-s.pW/2,s.pL,s.pW);
        requireValue(area(subtract(r,pool))<1e-6,'Приямок выходит за внутренний контур. Измените координаты центра или размеры.');
        const cuts=base.flatMap(p=>intersect(r,p.r).flat().map(pt=>z(p.v,pt)));
        const pd=Math.max(...cuts)+s.pD,ro=intersect(outer,grow(r,s.wall/1000));
        inner=overlay(inner,r,plane(pd),'pit','deeper');under=overlay(under,ro,plane(pd),'pit','deeper');
        pit={r,ro,d:pd};pitConcrete=(volume(under)-volume(shell))-(volume(inner)-volume(base));
      }else{
        const outside=bounds(g?g.boundary:outer),t=s.wall/1000;
        const op=rect(outside.x1+s.pGap,b.y0+s.pY-(s.pW+2*t)/2,s.pL+2*t,s.pW+2*t);
        const bp=bounds(op),ip=rect(bp.x0+t,bp.y0+t,s.pL,s.pW);
        const d=top+s.pD,concrete=area(op)*tb+(area(op)-area(ip))*s.pD;
        ext={op,ip,d,top,concrete};
      }
    }
    if(s.room==='attached'){
      requireValue(!ext,'Сначала уберите отдельный короб старого проекта.');
      ext=technicalRoom(s,pool,outer,edges,g,top);
      if(ext.roof&&s.hatch==='on'&&!ext.hatch)notes.push('Проём люка по этим привязкам пересекает стену или жёлоб. Измените отступы либо размеры проёма.');
      const lowered=overlay(under,ext.back,plane(ext.d+ext.slab-tb),'floor','deeper');
      ext.extension=volume(lowered)-volume(under);ext.concrete+=ext.extension;under=lowered;
    }
    const unoccupied=volume(inner),steps=stairs(s,b,pool);
    if(steps.length){
      const last=steps[steps.length-1];
      requireValue(!pit||area(intersect(last.foot,pit.r))<1e-7,'Лестница и приямок пересекаются. Перенесите один из элементов.');
      if(area(last.foot)<area(last.raw)-.0002)notes.push('Край лестницы обрезан по контуру чаши.');
      for(const st of steps)inner=overlay(inner,st.r,plane(st.depth),'stair','shallower');
      if(steps.some(st=>!inner.some(p=>p.kind==='stair'&&Math.abs(p.v.a-st.depth)<EPS)))notes.push('Часть ступеней оказалась за контуром или ниже местного дна.');
    }
    const vertical=collectFaces(inner,top),water=volume(inner),stairV=unoccupied-water;
    const floors=inner.reduce((sum,p)=>sum+area(p.r)*Math.hypot(1,p.v.b),0),side=vertical.reduce((v,f)=>v+f.area,0);
    const total=floorSlab+wall+web+fill+pitConcrete+stairV+(g?g.concrete:0)+(ext?ext.concrete:0);
    for(const zone of zones){const p=inner.filter(q=>q.zone===zone.index);zone.water=volume(p);zone.area=area(zone.r)}
    const m={s,pool,edges,winding:Math.sign(signed(ring)),zones,b,outer,top,tb,inner,under,structure,vertical,pit,ext,steps,g,notes,
      q:{plan:area(pool),per:edges.reduce((sum,e)=>sum+e.len,0),water,floors,side,finish:floors+side,floorSlab,wall,web,fill,pitConcrete,stairV,gutter:g?g.concrete:0,gLength:g?g.length:0,gFinish:g?g.lining:0,external:ext?ext.concrete:0,total}};
    m.fittings=PoolFittings.calculate(m);m.notes.push(...m.fittings.notes);
    m.jetPoints=m.fittings.items.filter(f=>f.kind==='floorReturn');
    m.q.jets=m.jetPoints.length+m.fittings.counts.wallReturn;
    return m;
  }
  return {build,unite,migrateOffsets,jets,validateRing,gutter,area,perimeter,bounds,inside,subtract,intersect,splitPositions,plane,z,rect,positive,signed,grow,collectFaces,walkBoundaries};
})();
