const PoolAnchors=(()=>{
  const C=PoolContour;
  function wall(edges,p){
    let best=null;
    edges.forEach((e,i)=>{
      const t=C.nearest(e,p),q=e.at(t),d=C.dist(q,p);
      if(!best||d<best.distance)best={edge:i,t,p:q,distance:d};
    });
    return best;
  }
  function constrain(m,p,tolerance=0){
    const G=PoolGeometry;
    if(!Array.isArray(p)||p.length!==2||!p.every(Number.isFinite))throw Error('Введите координаты точки в метрах.');
    const limit=Math.max(.00005,tolerance);
    let vertex=null;
    m.edges.forEach((e,i)=>{const d=C.dist(e.a,p);if(d<=limit&&(!vertex||d<vertex.d))vertex={p:e.a,anchor:{edge:i,t:0},d}});
    if(vertex)return vertex;
    const w=wall(m.edges,p);
    if(w.distance<=Math.max(limit,.0003)||!G.inside(p,m.pool)){
      if(w.t<.000015)return {p:m.edges[w.edge].a,anchor:{edge:w.edge,t:0}};
      if(w.t>.999985){const next=(w.edge+1)%m.edges.length;return {p:m.edges[next].a,anchor:{edge:next,t:0}}}
      return {p:w.p,anchor:{edge:w.edge,t:w.t}};
    }
    return {p:[...p],anchor:null};
  }
  function shared(a,b,n){
    if(!a||!b)return null;
    const options=v=>v.t===0?[v,{edge:(v.edge+n-1)%n,t:1}]:[v];
    for(const x of options(a))for(const y of options(b))if(x.edge===y.edge)return {edge:x.edge,a:x.t,b:y.t};
    return null;
  }
  function segment(m,a,b){
    const match=shared(a.anchor,b.anchor,m.edges.length);
    if(!match)return [a.p,b.p];
    const e=m.edges[match.edge],steps=[];
    for(let i=1;i<e.n;i++){const t=i/e.n;if(t>Math.min(match.a,match.b)+1e-8&&t<Math.max(match.a,match.b)-1e-8)steps.push(e.at(t))}
    if(match.a>match.b)steps.reverse();
    return [a.p,...steps,b.p];
  }
  function zoneEdge(m,zone,i){
    const j=(i+1)%zone.points.length,a=zone.points[i],b=zone.points[j],link=shared(zone.anchors?.[i],zone.anchors?.[j],m.edges.length);
    if(!link)return C.edge(a,b);
    const wall=m.edges[link.edge],span=link.b-link.a;
    if(!wall.ell)return C.edge(a,b,Math.tan((wall.sweep||0)*span/4));
    const at=t=>wall.at(link.a+span*t),n=Math.max(2,Math.ceil(wall.n*Math.abs(span)));
    let len=0;for(let k=0;k<n;k++)len+=C.dist(at(k/n),at((k+1)/n));
    return {a,b,chord:C.dist(a,b),k:0,n,len,ell:true,at,dir:t=>wall.dir(link.a+span*t).map(v=>Math.sign(span)*v)};
  }
  function prepare(m,zone){
    const G=PoolGeometry;
    const handles=zone.points.map((p,i)=>{
      const a=zone.anchors?.[i];
      return a&&m.edges[a.edge]?constrain(m,m.edges[a.edge].at(a.t)):constrain(m,p);
    });
    const ring=handles.flatMap((h,i)=>segment(m,h,handles[(i+1)%handles.length]).slice(0,-1));
    G.validateRing(ring,12000);
    const r=G.intersect([G.positive(ring)],m.pool);
    if(r.length!==1||G.area(r)<.0001)throw Error('Зона «'+zone.name+'» должна образовывать один участок внутри чаши.');
    if(G.area([G.positive(ring)])-G.area(r)>Math.max(.00006,G.perimeter([ring])*.000035))throw Error('Граница зоны «'+zone.name+'» пересекает борт. Добавьте точку в углу чаши.');
    zone.points=handles.map(h=>h.p);zone.anchors=handles.map(h=>h.anchor);
    return r;
  }
  function migrate(m,zone){
    const G=PoolGeometry;
    G.validateRing(zone.points,2000);
    const original=[G.positive(zone.points)],clipped=G.intersect(original,m.pool);
    if(!clipped.length)throw Error('Зона прежнего проекта расположена вне чаши.');
    if(G.area(original)-G.area(clipped)<.00003)return [zone];
    return clipped.map((r,i)=>{
      const h=r.map(p=>constrain(m,p,.0004)),keep=h.filter((v,j)=>!shared(h[(j+h.length-1)%h.length].anchor,v.anchor,m.edges.length)||!shared(v.anchor,h[(j+1)%h.length].anchor,m.edges.length)||v.anchor?.t===0);
      const points=(keep.length>=3?keep:h).map(v=>v.p);
      return {...zone,name:zone.name+(i?' '+(i+1):''),points,anchors:[]};
    });
  }
  function reanchor(s,old){
    if(!old)return;
    const C=PoolContour,newEdges=C.of(s);
    if(newEdges.length===old.edges.length&&s.shape===old.s.shape)return;
    const frame={edges:newEdges,pool:[PoolGeometry.positive(C.sample(newEdges))]};
    if(s.roomSide==='edge'&&old.edges[old.s.roomEdge]&&s.roomEdge===old.s.roomEdge)
      s.roomEdge=wall(frame.edges,old.edges[old.s.roomEdge].at(.5)).edge;
    for(const z of s.zones)z.anchors=z.points.map((p,i)=>z.anchors?.[i]?constrain(frame,p).anchor:null);
    PoolFittings.remapWalls(s,old,frame);
  }
  return {wall,constrain,shared,segment,zoneEdge,prepare,migrate,reanchor};
})();
