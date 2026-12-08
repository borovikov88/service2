/* A bulge preserves the actual circular arc between two editable vertices. */
const PoolContour=(()=>{
  const tau=Math.PI*2,dist=(a,b)=>Math.hypot(b[0]-a[0],b[1]-a[1]);
  const safe=t=>Math.max(0,Math.min(1,t));
  const mix=(a,b,t)=>[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t];
  const slices=(r,angle)=>Math.max(4,Math.min(2048,Math.ceil(Math.abs(angle)/(2*Math.acos(Math.max(-1,1-.00022/Math.max(.001,r)))))));
  function edge(a,b,k=0){
    const chord=dist(a,b);if(chord<.001)throw Error('Соседние вершины должны быть разными.');
    const ux=(b[0]-a[0])/chord,uy=(b[1]-a[1])/chord;
    if(Math.abs(k)<1e-8)return {a,b,k:0,chord,len:chord,n:1,at:t=>mix(a,b,t),dir:()=>[ux,uy]};
    const sweep=4*Math.atan(k),radius=chord*(1+k*k)/(4*Math.abs(k)),off=chord*(1-k*k)/(4*k);
    const cx=(a[0]+b[0])/2-uy*off,cy=(a[1]+b[1])/2+ux*off,t0=Math.atan2(a[1]-cy,a[0]-cx);
    const dir=t=>[-Math.sin(t0+t*sweep)*Math.sign(k),Math.cos(t0+t*sweep)*Math.sign(k)];
    return {a,b,k,chord,len:radius*Math.abs(sweep),n:slices(radius,sweep),radius,sweep,center:[cx,cy],dir,
      at:t=>t===0?a:t===1?b:[cx+radius*Math.cos(t0+t*sweep),cy+radius*Math.sin(t0+t*sweep)]};
  }
  function ellipse(s){
    const rx=s.L/2,ry=(s.shape==='circle'?s.L:s.W)/2;
    if(s.shape==='circle'){
      const points=[[2*rx,ry],[rx,2*ry],[0,ry],[rx,0]];
      return points.map((a,i)=>edge(a,points[(i+1)%4],Math.tan(Math.PI/8)));
    }
    return Array.from({length:4},(_,i)=>{
      const start=i*Math.PI/2,angle=Math.PI/2,n=slices(Math.max(rx,ry),angle);
      const at=t=>[rx*(1+Math.cos(start+t*angle)),ry*(1+Math.sin(start+t*angle))];
      const dir=t=>{const x=-rx*Math.sin(start+t*angle),y=ry*Math.cos(start+t*angle),l=Math.hypot(x,y);return [x/l,y/l]};
      const speeds=t=>angle*Math.hypot(rx*Math.sin(start+t*angle),ry*Math.cos(start+t*angle));
      const integrate=(a,b)=>(b-a)*(speeds(a)+4*speeds((a+b)/2)+speeds(b))/6;
      const arc=[0];
      for(let j=0;j<96;j++)arc.push(arc[j]+integrate(j/96,(j+1)/96));
      const distanceAt=t=>{const j=Math.min(95,Math.floor(t*96));return arc[j]+integrate(j/96,t)};
      return {a:at(0),b:at(1),k:0,n,ell:true,len:arc[96],at,dir,distanceAt};
    });
  }
  function of(s){
    if(s.shape==='circle'||s.shape==='ell')return ellipse(s);
    const L=s.L,W=s.W;
    const points=s.shape==='custom'?s.points:s.shape==='notch'?[[0,0],[L,0],[L,W-s.notchW],[L-s.notchL,W-s.notchW],[L-s.notchL,W],[0,W]]:[[0,0],[L,0],[L,W],[0,W]];
    if(s.shape==='notch'&&(s.notchL>=L||s.notchW>=W))throw Error('Вырез должен быть меньше габаритов чаши.');
    return points.map((a,i)=>edge(a,points[(i+1)%points.length],s.shape==='custom'?(s.bulges?.[i]||0):0));
  }
  const sample=edges=>edges.flatMap(e=>Array.from({length:e.n},(_,i)=>e.at(i/e.n)));
  function materialize(s){
    const edges=of(s),points=[],bulges=[];
    for(const e of edges){
      if(!e.ell){points.push([...e.a]);bulges.push(e.k);continue}
      const parts=8;
      for(let j=0;j<parts;j++){
        const a=e.at(j/parts),b=e.at((j+1)/parts),m=e.at((j+.5)/parts);
        const v=[m[0]-a[0],m[1]-a[1]],w=[b[0]-m[0],b[1]-m[1]];
        const angle=Math.atan2(v[0]*w[1]-v[1]*w[0],v[0]*w[0]+v[1]*w[1]);
        points.push(a);bulges.push(Math.tan(angle/2));
      }
    }
    return {points,bulges};
  }
  function nearest(e,p){
    if(e.n===1){const dx=e.b[0]-e.a[0],dy=e.b[1]-e.a[1];return safe(((p[0]-e.a[0])*dx+(p[1]-e.a[1])*dy)/(e.chord*e.chord))}
    let best=0,d=Infinity;const count=Math.min(100,e.n);
    for(let i=0;i<=count;i++){const x=dist(e.at(i/count),p);if(x<d){best=i/count;d=x}}
    let lo=Math.max(0,best-1/count),hi=Math.min(1,best+1/count);
    for(let i=0;i<24;i++){const x=(2*lo+hi)/3,y=(lo+2*hi)/3;if(dist(e.at(x),p)<dist(e.at(y),p))hi=y;else lo=x}
    return (lo+hi)/2;
  }
  function insert(points,bulges,i,t){
    const e=edge(points[i],points[(i+1)%points.length],bulges[i]||0),theta=e.sweep||0;
    points.splice(i+1,0,e.at(t));bulges.splice(i,1,Math.tan(theta*t/4),Math.tan(theta*(1-t)/4));
  }
  function remove(points,bulges,i){
    if(points.length<=3)throw Error('В замкнутом контуре остаются минимум три точки.');
    const j=(i+points.length-1)%points.length,a=edge(points[j],points[i],bulges[j]),b=edge(points[i],points[(i+1)%points.length],bulges[i]);
    bulges[j]=a.center&&b.center&&dist(a.center,b.center)<.0001&&Math.sign(a.k)===Math.sign(b.k)&&Math.abs(a.sweep+b.sweep)<tau-.001?Math.tan((a.sweep+b.sweep)/4):0;
    points.splice(i,1);bulges.splice(i,1);
  }
  function snap(raw,points,index,origin,tol,enabled,force=false){
    if(!enabled)return {p:raw,guides:[]};
    const near=points.filter((_,i)=>i!==index),p=raw.slice(),guides=[];
    if(origin)near.unshift(origin);
    if(origin&&dist(raw,origin)<tol*.75&&!force)return {p:origin.slice(),guides:[[origin,'Исходная точка']]};
    for(const axis of [0,1]){
      const target=near.reduce((best,q)=>!best||Math.abs(q[axis]-raw[axis])<Math.abs(best[axis]-raw[axis])?q:best,null);
      if(target&&Math.abs(target[axis]-raw[axis])<tol){p[axis]=target[axis];guides.push([target,axis===0?'X':'Y'])}
    }
    if(origin&&force){const axis=Math.abs(raw[0]-origin[0])<Math.abs(raw[1]-origin[1])?0:1;p[axis]=origin[axis];guides.push([origin,axis===0?'X':'Y'])}
    if(index>=0&&points.length>=3&&!force&&guides.length<2){
      const n=points.length,prev=points[(index+n-1)%n],next=points[(index+1)%n];
      const center=mix(prev,next,.5),r=dist(prev,next)/2,l=dist(raw,center);
      if(l>tol&&Math.abs(l-r)<tol*.7&&Math.min(dist(raw,prev),dist(raw,next))>tol){
        const right=mix(center,raw,r/l);
        if(!guides.length||dist(p,right)<tol*.15)return {p:right,guides:[[prev,'90°'],[next,'90°']]};
      }
      for(const [a,b] of [[prev,points[(index+n-2)%n]],[next,points[(index+2)%n]]]){
        const l=dist(a,b);if(l<tol)continue;
        const u=[(b[0]-a[0])/l,(b[1]-a[1])/l],v=(raw[0]-a[0])*u[0]+(raw[1]-a[1])*u[1];
        if(Math.abs(v)<tol*.65&&!guides.length)return {p:[raw[0]-v*u[0],raw[1]-v*u[1]],guides:[[a,'90°']]};
      }
    }
    return {p,guides};
  }
  const distanceAt=(e,t)=>e.distanceAt?e.distanceAt(safe(t)):e.len*safe(t);
  function atDistance(e,metres){
    if(!e.distanceAt||metres<=0||metres>=e.len)return safe(metres/e.len);
    let lo=0,hi=1;
    for(let i=0;i<32;i++){const mid=(lo+hi)/2;if(e.distanceAt(mid)<metres)lo=mid;else hi=mid}
    return (lo+hi)/2;
  }
  return {of,sample,materialize,edge,nearest,insert,remove,snap,dist,mix,distanceAt,atDistance};
})();
