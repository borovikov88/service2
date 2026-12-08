const PoolMesh=(()=>{
  const G=PoolGeometry;
  function triangulate(paths,depth){
    const outers=paths.filter(r=>G.signed(r)>0).map(r=>({r,holes:[]}));
    for(const h of paths.filter(r=>G.signed(r)<0)){
      const owner=outers.filter(o=>G.inside(h[0],[o.r])).sort((a,b)=>G.signed(a.r)-G.signed(b.r))[0];
      if(owner)owner.holes.push(h);
    }
    const result=[];
    for(const o of outers){
      const pts=o.r.slice(),ix=[];
      for(const h of o.holes){ix.push(pts.length);pts.push(...h)}
      const ids=earcut(pts.flat(),ix,2), xyz=pts.map(p=>[p[0],p[1],depth(p)]);
      for(let j=0;j<ids.length;j+=3)result.push([xyz[ids[j]],xyz[ids[j+1]],xyz[ids[j+2]]]);
    }
    return result;
  }
  function make(m){
    const tris=[],edges=[],orbitFaces=[];
    const push=(p,k,g)=>tris.push({p,k,g});
    const panel=(r,depth,k,g,edge=true)=>{
      for(const t of triangulate(r,depth))push(t,k,g);
      if(edge)for(const path of r)for(let i=0;i<path.length;i++){
        const a=path[i],b=path[(i+1)%path.length],segment=[[...a,depth(a)],[...b,depth(b)]];segment.group=g;edges.push(segment);
      }
    };
    const quad=(a,b,c,d,k,g)=>{push([a,b,c],k,g);push([a,c,d],k,g)};
    const side=(r,lo,hi,k,g)=>{const low=typeof lo==='function'?lo:()=>lo,high=typeof hi==='function'?hi:()=>hi;for(const path of r)for(let i=0;i<path.length;i++){
      const a=path[i],b=path[(i+1)%path.length];quad([...a,low(a)],[...b,low(b)],[...b,high(b)],[...a,high(a)],k,g);
    }};
    const at=v=>()=>v;
    for(const p of m.inner)panel(p.r,q=>G.z(p.v,q),p.kind,'shell');
    for(const f of m.vertical)quad([...f.a,f.hi[0]],[...f.b,f.hi[1]],[...f.b,f.lo[1]],[...f.a,f.lo[0]],f.kind,'shell');
    panel(G.subtract(m.outer,m.pool),at(m.top),'cap','shell',!m.g);
    const under=m.under.map(p=>({...p,v:{a:p.v.a+m.tb,b:p.v.b}}));
    const basePlanes=new Map();
    for(const p of under){
      const k=[p.v.a,p.v.b].join(',');
      if(!basePlanes.has(k))basePlanes.set(k,{v:p.v,rings:[]});
      basePlanes.get(k).rings.push(...p.r);
    }
    for(const {v,rings} of basePlanes.values())panel(G.unite(rings),q=>G.z(v,q),'base','shell');
    const g=m.g;
    // The closed shell and gutter remain available for sectioning. Render only exposed concrete at their joint.
    for(const f of G.collectFaces(under,m.top)){
      const contact=g&&f.kind==='wall';
      quad([...f.a,f.hi[0]],[...f.b,f.hi[1]],[...f.b,f.lo[1]],[...f.a,f.lo[0]],contact?'joint':'outer','shell');
      if(!contact)continue;
      const voids=[];
      for(let i=1;i<g.prof.length;i++){
        const a=g.prof[i-1],b=g.prof[i];
        if(a[0]===0&&b[0]===0)voids.push([Math.min(a[1],b[1]),Math.max(a[1],b[1])]);
      }
      const levels=[...new Set([0,...voids.flat(),g.depth,Math.max(g.depth,...f.lo)])].sort((a,b)=>a-b);
      for(let i=1;i<levels.length;i++){
        const low=levels[i-1],high=levels[i],mid=(low+high)/2,open=voids.some(([a,b])=>mid>a&&mid<b);
        const shellOutside=open||mid>g.depth,ticks=[0,1];
        for(const d of [low,high]){const t=(d-f.lo[0])/(f.lo[1]-f.lo[0]);if(t>0&&t<1)ticks.push(t)}
        ticks.sort((a,b)=>a-b);
        const pair=t=>{
          const xy=PoolContour.mix(f.a,f.b,t),base=f.lo[0]+t*(f.lo[1]-f.lo[0]),cut=Math.max(low,Math.min(high,base));
          return [[...xy,shellOutside?low:cut],[...xy,shellOutside?cut:high]];
        };
        for(let j=1;j<ticks.length;j++){
          const [a,d]=pair(ticks[j-1]),[b,c]=pair(ticks[j]),k=open?'channel':'outer';
          if(c[2]-b[2]>.0000001)orbitFaces.push({p:[a,b,c],k,g:'shell'});
          if(d[2]-a[2]>.0000001)orbitFaces.push({p:[a,c,d],k,g:'shell'});
        }
      }
    }
    if(g){
      const strip=(a,b)=>G.subtract(g.at(b).r,g.at(a).r);
      function sweepFace(a,b,kind,edge=true){
        const [u,h]=a,[v,j]=b;
        if(Math.abs(u-v)<1e-8){if(Math.abs(h-j)>1e-8)side(g.at(u).r,h,j,u===0?'joint':kind,'gutter');return}
        const band=strip(Math.min(u,v),Math.max(u,v));
        if(Math.abs(h-j)<1e-8){panel(band,at(h),kind,'gutter',edge);return}
        const from=new Set(g.at(u).r.flat().map(p=>p.map(c=>Math.round(c*1e5)).join('/')));
        panel(band,p=>from.has(p.map(c=>Math.round(c*1e5)).join('/'))?h:j,kind,'gutter',edge);
      }
      for(let i=0;i<g.prof.length-1;i++)sweepFace(g.prof[i],g.prof[i+1],'channel',m.s.channel!=='arc'||i===0||i===g.prof.length-2);
      const entry=g.prof[0][0],exit=g.prof[g.prof.length-1][0];
      if(entry>0)panel(strip(0,entry),at(0),'cap','gutter',false);
      for(const path of G.subtract(g.at(entry).r,m.pool))for(let i=0;i<path.length;i++){
        const line=[[...path[i],0],[...path[(i+1)%path.length],0]];line.group='shell';edges.push(line);
      }
      sweepFace([exit,0],g.wallPath[0],'cap');
      for(let i=0;i<g.wallPath.length-1;i++){
        const a=g.wallPath[i],b=g.wallPath[i+1];
        if(g.drop&&a[0]===g.run&&b[0]===0&&b[1]===g.depth){
          for(const f of g.bevel)panel(f.r,p=>G.z(f.v,p),'base','gutter',false);
        }else sweepFace(a,b,i===g.wallPath.length-2?'interface':a[1]===g.baseDepth&&b[1]===g.baseDepth?'base':'outer');
      }
    }
    if(m.ext){
      const e=m.ext,slab=e.slab??m.tb;
      const walls=e.wallParts||[{r:G.subtract(e.op,e.ip),top:e.top}];
      for(const part of walls){const top=p=>part.v?G.z(part.v,p):part.top;panel(part.r,top,'cap','external');side(part.r,top,e.d,'extWall','external')}
      const sump=e.sump;
      panel(sump?G.subtract(e.ip,sump.r):e.ip,at(e.d),'extFloor','external');
      side(e.op,e.d,e.d+slab,'outer','external');panel(sump?G.subtract(e.op,sump.ro):e.op,at(e.d+slab),'base','external');
      if(sump){
        const bottom=e.d+sump.depth;
        side(sump.r,e.d,bottom,'extWall','external');panel(sump.r,at(bottom),'extFloor','external');
        side(sump.ro,e.d+slab,bottom+sump.base,'outer','external');panel(sump.ro,at(bottom+sump.base),'base','external');
      }
      for(const part of e.roofParts||[]){
        const top=p=>G.z(part.v,p),bottom=p=>G.z(part.bottom,p);
        panel(part.r,top,'roof','roof');panel(part.r,bottom,'roof','roof',false);side(part.r,top,bottom,'roof','roof');
      }
      if(e.hatch){
        const h=e.hatch,frame=G.subtract(G.grow(h.r,.025),h.r);
        panel(frame,at(h.depth-.004),'metal','roof');
        for(const [group,angle] of [['lidClosed',0],['lidOpen',Math.PI*.43]]){
          const gap=Math.min(.004,h.length/20,h.width/20),half=h.length/2-gap;
          const lidPoint=(u,v,t)=>{
            const across=h.width/2-gap-v*Math.cos(angle)-t*Math.sin(angle);
            return [h.center[0]+u*h.axis[0]+across*h.away[0],h.center[1]+u*h.axis[1]+across*h.away[1],h.depth-.005-v*Math.sin(angle)+t*Math.cos(angle)];
          };
          const span=h.width-2*gap,corners=[[-half,0],[half,0],[half,span],[-half,span]];
          const top=corners.map(v=>lidPoint(...v,0)),bottom=corners.map(v=>lidPoint(...v,.022));
          quad(...top,'hatchLid',group);quad(...bottom,'hatchLid',group);
          for(let i=0;i<4;i++){const j=(i+1)%4;quad(top[i],top[j],bottom[j],bottom[i],'metal',group)}
          const handle=Math.min(.065,half*.45);
          quad(lidPoint(-handle,span*.74,-.005),lidPoint(handle,span*.74,-.005),lidPoint(handle,span*.80,-.005),lidPoint(-handle,span*.80,-.005),'jet',group);
        }
      }
    }
    for(const f of m.fittings.items){
      const xy=(u,v)=>f.p.map((q,i)=>q+(f.tangent?.[i]??(1-i))*u+(f.inward?.[i]??i)*v);
      const fixturePanel=(points,kind)=>{for(let i=1;i<points.length-1;i++)push([points[0],points[i],points[i+1]],kind,'hardware')};
      if(f.kind==='ladder'){
        const step=.25, railHeight=.40, offsets=[-.22,.22], reach=.13;
        const rod=(u0,u1,v0,v1,d0,d1)=>{
          const r=[G.positive([[u0,v0],[u1,v0],[u1,v1],[u0,v1]].map(([u,v])=>xy(u,v)))];
          panel(r,at(d0),'metal','hardware',false);side(r,d0,d1,'metal','hardware');panel(r,at(d1),'metal','hardware',false);
        };
        for(const u of offsets){rod(u-.014,u+.014,reach-.014,reach+.014,-railHeight,f.steps*step+.035);rod(u-.014,u+.014,-.06,reach,-railHeight,-railHeight+.028)}
        for(let i=1;i<=f.steps;i++)rod(-.22,.22,reach-.035,reach+.035,i*step,i*step+.023);
      }else if(f.kind==='drain'||f.kind==='floorReturn'){
        const radius=f.kind==='drain'?.12:.07,patch=m.inner.find(v=>G.inside(f.p,v.r));
        const surface=(u,v)=>{const p=xy(u,v);return patch?G.z(patch.v,p):f.d};
        for(const [size,shift,kind] of [[radius,.003,'metal'],[radius*.67,.005,'jet']])
          fixturePanel(Array.from({length:16},(_,i)=>{const u=size*Math.cos(i*Math.PI/8),v=size*Math.sin(i*Math.PI/8);return [...xy(u,v),surface(u,v)-shift]}),kind);
        if(f.kind==='drain')for(const v of [-.045,-.015,.015,.045]){
          const half=Math.sqrt((radius*.66)**2-v*v)-.006;
          fixturePanel([[-half,v-.004],[half,v-.004],[half,v+.004],[-half,v+.004]].map(([u,w])=>[...xy(u,w),surface(u,w)-.007]),'metal');
        }
      }else{
        const rect=f.kind==='skimmer',size=f.kind==='light'?.13:.07;
        for(const [ratio,offset,kind] of [[1,.006,'metal'],[.78,.01,f.kind==='light'?'lamp':'jet']]){
          const uv=rect?[[-.19,-.067],[.19,-.067],[.19,.067],[-.19,.067]]:Array.from({length:16},(_,i)=>[size*Math.cos(i*Math.PI/8),size*Math.sin(i*Math.PI/8)]);
          fixturePanel(uv.map(([u,v])=>[...xy(u*ratio,offset),f.d+v*ratio]),kind);
        }
      }
    }
    return {tris,edges,orbitFaces};
  }
  function slice(mesh,axis,coord){
    const k=axis==='x'?1:0,u=1-k,lines=[];
    for(const t of mesh.tris){
      if(t.g==='lidOpen')continue;
      const pts=[];
      for(let i=0;i<3;i++){
        const a=t.p[i],b=t.p[(i+1)%3],h=a[k]-coord,j=b[k]-coord;
        if((h<=0&&j>0)||(j<=0&&h>0)){
          const v=-h/(j-h);pts.push([a[u]+v*(b[u]-a[u]),a[2]+v*(b[2]-a[2])]);
        }
      }
      if(pts.length===2&&Math.hypot(pts[0][0]-pts[1][0],pts[0][1]-pts[1][1])>1e-8)lines.push({a:pts[0],b:pts[1],k:t.k,g:t.g});
    }
    return lines;
  }
  function sectionConcrete(seg){
    function filled(groups){
      const rings=[];
      for(const group of groups){
        const lines=seg.filter(v=>v.g===group&&v.k!=='metal');
        const xs=[...new Set(lines.flatMap(v=>[+v.a[0].toFixed(7),+v.b[0].toFixed(7)]))].sort((a,b)=>a-b);
        const height=(l,x)=>l.a[1]+(l.b[1]-l.a[1])*(x-l.a[0])/(l.b[0]-l.a[0]);
        for(let i=1;i<xs.length;i++){
          const a=xs[i-1],b=xs[i],mid=(a+b)/2;if(b-a<1e-7)continue;
          const cross=lines.filter(l=>Math.min(l.a[0],l.b[0])<mid&&Math.max(l.a[0],l.b[0])>mid).sort((l,r)=>height(l,mid)-height(r,mid));
          for(let j=0;j+1<cross.length;j+=2){
            const lo=cross[j],hi=cross[j+1];
            rings.push([[a,height(lo,a)],[b,height(lo,b)],[b,height(hi,b)],[a,height(hi,a)]]);
          }
        }
      }
      return G.unite(rings);
    }
    return [filled(['shell','gutter']),filled(['external']),filled(['roof'])].filter(r=>r.length);
  }
  return {make,triangulate,slice,sectionConcrete};
})();
