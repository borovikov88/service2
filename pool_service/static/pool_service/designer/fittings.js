const PoolFittings=(()=>{
  const C=PoolContour,A=PoolAnchors;
  const catalog={
    floorReturn:{name:'Форсунка возврата донная',mount:'floor',symbol:'Фд'},
    wallReturn:{name:'Форсунка возврата стеновая',mount:'wall',symbol:'Фс'},
    skimmer:{name:'Скиммер',mount:'wall',symbol:'Ск'},
    suction:{name:'Сакшн (стеновой водозабор)',mount:'wall',symbol:'Вс'},
    drain:{name:'Донный слив',mount:'floor',symbol:'Сл'},
    light:{name:'Подводный светильник',mount:'wall',symbol:'Св'},
    ladder:{name:'Навесная лестница',mount:'wall',symbol:'Л'}
  };
  const limits={returns:1000,skimmers:500,lights:1500,drain:1000,suction:1000,ladder:1000};
  const sequence=n=>Array.from({length:n},(_,i)=>i+1);
  function normalize(value){
    const out={extra:[]};
    function entry(v){
      if(!v||typeof v!=='object')throw Error('Проверьте данные закладной.');
      const item={};
      if(v.p!==undefined){if(!Array.isArray(v.p)||v.p.length!==2||!v.p.every(x=>Number.isFinite(x)&&Math.abs(x)<=2000))throw Error('Проверьте координаты закладной.');item.p=v.p.slice()}
      if(v.edge!==undefined){
        if(!Number.isInteger(v.edge)||v.edge<0)throw Error('Проверьте стену закладной.');
        item.edge=v.edge;
        if(Number.isFinite(v.along)&&v.along>=0)item.along=v.along;
        else if(Number.isFinite(v.t)&&v.t>=0&&v.t<=1)item.t=v.t;
        else throw Error('Проверьте расстояние от начала стены.');
      }
      if(v.depth!==undefined){if(!Number.isFinite(v.depth)||v.depth<0||v.depth>100)throw Error('Проверьте глубину закладной.');item.depth=v.depth}
      if(v.steps!==undefined){if(!Number.isInteger(v.steps)||v.steps<1||v.steps>12)throw Error('У навесной лестницы может быть от 1 до 12 ступеней.');item.steps=v.steps}
      if(v.mount!==undefined){if(!['floor','wall'].includes(v.mount))throw Error('Проверьте расположение форсунки.');item.mount=v.mount}
      return item;
    }
    function ids(list,max){
      if(list==null)return null;
      if(!Array.isArray(list)||list.length>max||new Set(list).size!==list.length||list.some(n=>!Number.isSafeInteger(n)||n<1||n>1e8))throw Error('Проверьте количество и номера закладных.');
      return [...list];
    }
    function moves(v,pattern){
      return Object.fromEntries(Object.entries(v||{}).map(([id,f])=>{if(!pattern.test(id))throw Error('Проверьте номер закладной.');return [id,entry(f)]}));
    }
    for(const type of ['overflow','skimmer']){
      const v=value?.[type]||{},old=ids(v.groups,500),mount=v.mount||'auto';
      if(!['auto','floor','wall'].includes(mount))throw Error('Проверьте расположение форсунок.');
      out[type]={returns:ids(v.returns??old?.flatMap(n=>[2*n-1,2*n]),1000),skimmers:ids(v.skimmers??old,500),mount,moves:moves(v.moves,/^[os]-\d+-(a|b|s)$/)};
    }
    const l=value?.lighting||{ids:[]};
    if(l.edge!=null&&(!Number.isInteger(l.edge)||l.edge<0))throw Error('Проверьте стену освещения.');
    out.lighting={ids:ids(l.ids,limits.lights),edge:l.edge??null,moves:moves(l.moves,/^l-\d+$/)};
    const seen=new Set();
    if(!Array.isArray(value?.extra??[])||(value?.extra?.length||0)>1000)throw Error('Проверьте дополнительные закладные.');
    for(const v of value?.extra||[]){
      if(!['suction','drain','ladder'].includes(v.kind)||!/^m-[a-zA-Z0-9-]{1,60}$/.test(v.id)||seen.has(v.id))throw Error('Проверьте тип или номер закладной.');
      seen.add(v.id);out.extra.push({...entry(v),kind:v.kind,id:v.id});
    }
    return out;
  }
  function wallItem(m,edge,t){
    const e=m.edges[edge],p=e.at(t),v=e.dir(t);
    const sign=m.winding;
    return {p,edge,t,along:C.distanceAt(e,t),inward:[-v[1]*sign,v[0]*sign],tangent:v};
  }
  function nearestWall(m,pt){const w=A.wall(m.edges,pt);return wallItem(m,w.edge,w.t)}
  function cast(m,source){
    const normal=source.inward,mag=Math.hypot(...normal),v=[normal[0]/mag,normal[1]/mag];let hit=Infinity;
    for(const ring of m.pool)for(let i=0;i<ring.length;i++){
      const a=ring[i],b=ring[(i+1)%ring.length],dx=b[0]-a[0],dy=b[1]-a[1],den=v[0]*dy-v[1]*dx;
      if(Math.abs(den)<1e-10)continue;
      const rx=a[0]-source.p[0],ry=a[1]-source.p[1],dist=(rx*dy-ry*dx)/den,u=(rx*v[1]-ry*v[0])/den;
      if(dist>.001&&u>=-1e-9&&u<=1+1e-9&&dist<hit)hit=dist;
    }
    if(!Number.isFinite(hit))throw Error('Не удалось подобрать противоположную стену. Выберите другую стену скиммеров.');
    return nearestWall(m,[source.p[0]+v[0]*hit,source.p[1]+v[1]*hit]);
  }
  function bank(m,f,other){
    const s=m.s,b=m.b,G=PoolGeometry;
    if(s.skimSide==='edge'){
      if(!m.edges[s.skimEdge])throw Error('Выберите существующую стену для скиммеров.');
      const src=wallItem(m,s.skimEdge,C.atDistance(m.edges[s.skimEdge],m.edges[s.skimEdge].len*f));
      return other?cast(m,src):src;
    }
    const horizontal=['left','right'].includes(s.skimSide),reverse=['right','bottom'].includes(s.skimSide);
    const at=horizontal?b.y0+(b.y1-b.y0)*f:b.x0+(b.x1-b.x0)*f,axis=horizontal?'x':'y';
    const hits=G.splitPositions(m.pool,axis,at);
    if(hits.length<2)throw Error('В створе отсутствует борт. Выберите стену скиммеров по номеру.');
    // In a concave pool the first continuous water interval stops at the facing bank.
    const n=reverse?hits.length-1:0,ix=other?n+(reverse?-1:1):n;
    return nearestWall(m,horizontal?[hits[ix],at]:[at,hits[ix]]);
  }
  function floorPoint(m,p){
    const G=PoolGeometry,floors=m.inner.filter(v=>v.kind==='floor');
    const locate=q=>floors.find(v=>G.inside(q,v.r));
    let patch=locate(p);if(patch)return {p:p.slice(),d:G.z(patch.v,p)};
    let best=null,dist=Infinity;
    for(const zone of floors)for(const ring of zone.r)for(let i=0;i<ring.length;i++){
      const a=ring[i],b=ring[(i+1)%ring.length],dx=b[0]-a[0],dy=b[1]-a[1],ll=dx*dx+dy*dy;if(ll<1e-12)continue;
      const u=Math.max(.0002,Math.min(.9998,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/ll)),l=Math.sqrt(ll),q=[a[0]+dx*u-dy/l*.0005,a[1]+dy*u+dx/l*.0005];
      const d=C.dist(q,p);if(d<dist&&G.inside(q,zone.r)){dist=d;best={p:q,d:G.z(zone.v,q)}}
    }
    return best;
  }
  function lightingPath(m,selected){
    const edges=m.edges,n=edges.length;
    const joins=(a,b)=>a.center&&b.center?C.dist(a.center,b.center)<.00003&&Math.sign(a.k)===Math.sign(b.k):
      !a.k&&!b.k&&!a.ell&&!b.ell&&C.dist(a.dir(1),b.dir(0))<.00001;
    let runs=[];
    if(edges[selected])runs=[[selected]];
    else if(m.s.shape==='ell')runs=[m.s.L>=m.s.W?[2,3]:[1,2]];
    else{
      let first=edges.findIndex((e,i)=>!joins(edges[(i+n-1)%n],e));
      if(first<0)first=0;
      for(let j=0;j<n;j++){
        const i=(first+j)%n;
        if(!j||!joins(edges[(i+n-1)%n],edges[i]))runs.push([]);
        runs.at(-1).push(i);
      }
    }
    const size=r=>r.reduce((a,i)=>a+edges[i].len,0),indices=runs.reduce((a,r)=>size(r)>size(a)+1e-8?r:a);
    const length=size(indices);
    const at=distance=>{
      for(const i of indices){const e=edges[i];if(distance<=e.len||i===indices.at(-1))return wallItem(m,i,C.atDistance(e,distance));distance-=e.len}
    };
    return {indices,length,at,closed:indices.length===n};
  }
  function depthAtWall(m,at){
    const sample=at.p.map((x,i)=>x+at.inward[i]*.004),floor=m.inner.find(v=>PoolGeometry.inside(sample,v.r));
    return floor?PoolGeometry.z(floor.v,sample):m.s.d1;
  }
  function placed(m,item,fallback){
    if(catalog[item.kind].mount==='floor'){
      const point=floorPoint(m,item.p||fallback?.p||[(m.b.x0+m.b.x1)/2,(m.b.y0+m.b.y1)/2]);
      if(!point)throw Error('Для донной закладной требуется свободный участок дна.');
      return {...item,...point};
    }
    const e=m.edges[item.edge],at=e?wallItem(m,item.edge,C.atDistance(e,item.along??C.distanceAt(e,item.t))):item.p?nearestWall(m,item.p):fallback||wallItem(m,0,.5);
    const local=depthAtWall(m,at),design=item.depth??({suction:.45,wallReturn:.3,light:.6}[item.kind]||0);
    return {...item,...at,d:item.kind==='light'?design:Math.min(design,Math.max(0,local-.025)),shallow:item.kind==='light'&&design>=local-.01,steps:item.kind==='ladder'?(item.steps||3):undefined};
  }
  function key(type,series,n){
    const prefix=type==='overflow'?'o':'s';
    return series==='lights'?'l-'+n:series==='skimmers'?prefix+'-'+n+'-s':prefix+'-'+Math.ceil(n/2)+(n%2?'-a':'-b');
  }
  function defaultMount(s){return s.equipment[s.type].mount==='auto'?(s.type==='overflow'?'floor':'wall'):s.equipment[s.type].mount}
  function calculate(m){
    const s=m.s,eq=s.equipment,fam=eq[s.type],lights=eq.lighting,of=s.type==='overflow';
    const flow=s.flowMode==='specified'?s.flowValue:m.q.water/s.turnover;
    const ceil=x=>Math.ceil(x-1e-10*Math.min(1,x)),recommended=Math.max(1,ceil(flow/(of?2*s.jetFlow:s.skimFlow)));
    const mainSide=lightingPath(m,null),path=lights.edge===null?mainSide:lightingPath(m,lights.edge),lightCount=Math.max(1,ceil(path.length/3));
    const autoReturns=of?recommended*2:2*(fam.skimmers?.length??recommended);
    if((fam.returns===null&&autoReturns>limits.returns)||(!of&&fam.skimmers===null&&recommended>limits.skimmers)||(lights.ids===null&&lightCount>limits.lights))throw Error('Расчётное количество превышает возможности пилота. Проверьте габариты и расход.');
    const ids={returns:fam.returns??sequence(autoReturns),skimmers:of?[]:fam.skimmers??sequence(recommended),lights:lights.ids??sequence(lightCount)};
    const items=[],counts=Object.fromEntries(Object.keys(catalog).map(k=>[k,0])),notes=[];
    const put=(item,fallback)=>{const f=placed(m,item,fallback);items.push(f);counts[f.kind]++;return f};
    const returns=ids.returns.map(n=>{const id=key(s.type,'returns',n),move=fam.moves[id]||{};return {...move,id,n,series:'returns',kind:(move.mount||defaultMount(s))==='floor'?'floorReturn':'wallReturn'}});
    const floors=returns.filter(f=>f.kind==='floorReturn'),walls=returns.filter(f=>f.kind==='wallReturn');
    const drains=eq.extra.filter(f=>f.kind==='drain'),grid=PoolGeometry.jets(floors.length,m.b,m.inner),drainGrid=PoolGeometry.jets(drains.length,m.b,m.inner);
    if(grid.length<floors.length)throw Error('Для форсунок недостаточно свободного дна.');
    for(const [i,n] of ids.skimmers.entries()){const id=key(s.type,'skimmers',n);put({...fam.moves[id],kind:'skimmer',series:'skimmers',id,n},bank(m,(i+.5)/ids.skimmers.length,false))}
    for(const [i,f] of floors.entries())put(f,grid[i]);
    for(const [i,f] of walls.entries())put(f,of?mainSide.at((i+.5)*mainSide.length/walls.length):bank(m,(i+.5)/walls.length,true));
    const lightOffsets=[];
    for(const [i,n] of ids.lights.entries()){
      const id=key(s.type,'lights',n),move=lights.moves[id]||{},step=path.length/ids.lights.length,mid=(i+.5)*step;
      let at=path.at(mid);
      if(move.edge===undefined&&depthAtWall(m,at)<=(move.depth??.6)+.01){
        const margin=Math.max(0,Math.min(step/2,(3-step)/2));
        for(let j=1;j<=16;j++){const v=path.at(mid+(j%2?1:-1)*Math.ceil(j/2)*margin/8);if(depthAtWall(m,v)>(move.depth??.6)+.01){at=v;break}}
      }
      const f=put({...move,kind:'light',series:'lights',id,n},at),idx=path.indices.indexOf(f.edge);
      if(idx>=0)lightOffsets.push(path.indices.slice(0,idx).reduce((a,k)=>a+m.edges[k].len,0)+f.along);
    }
    if(items.some(f=>f.shallow))notes.push('У светильника не хватает глубины до местного дна. Перенесите его вдоль стены или измените заглубление.');
    lightOffsets.sort((a,b)=>a-b);
    if(lightOffsets.length&&(lightOffsets.some((v,i)=>i&&v-lightOffsets[i-1]>3.001)||(path.closed&&path.length-lightOffsets.at(-1)+lightOffsets[0]>3.001)))notes.push('Расстояние между светильниками на выбранной стороне превышает 3 м.');
    for(const item of eq.extra){
      const peers=eq.extra.filter(f=>f.kind===item.kind),i=peers.indexOf(item);
      let at;
      if(item.kind==='drain'){
        at=drainGrid[i];if(!item.p&&at&&items.some(v=>catalog[v.kind].mount==='floor'&&C.dist(v.p,at.p)<.15)){
          const d=Math.min(.32,(m.b.y1-m.b.y0)/6,(m.b.x1-m.b.x0)/6);
          for(const [dx,dy] of [[0,d],[0,-d],[d,0],[-d,0]]){const q=floorPoint(m,[at.p[0]+dx,at.p[1]+dy]);if(q&&items.every(v=>C.dist(q.p,v.p)>.14)){at=q;break}}
        }
      }else at=mainSide.at((i+(item.kind==='suction'?.28:.72))*mainSide.length/peers.length);
      put({...item,series:item.kind},at);
    }
    return {flow,hours:m.q.water/flow,recommended,autoReturns,lightCount,path,notes,items,counts,ids};
  }
  function move(m,item,p){
    if(catalog[item.kind].mount==='floor'){const q=floorPoint(m,p);if(!q)throw Error('Нет свободного дна.');return {p:q.p}}
    const q=nearestWall(m,p);return {p:q.p,edge:q.edge,along:q.along};
  }
  function store(s,item,data){
    const fam=s.equipment[s.type],moves=item.series==='lights'?s.equipment.lighting.moves:fam.moves;
    if(['returns','skimmers','lights'].includes(item.series))moves[item.id]={...moves[item.id],...data};
    else Object.assign(s.equipment.extra.find(q=>q.id===item.id),data);
  }
  function changeMount(s,m,item,mount){
    const moves=s.equipment[s.type].moves,kind=mount==='wall'?'wallReturn':'floorReturn';
    const inset=Math.min(.25,(m.b.x1-m.b.x0)/6,(m.b.y1-m.b.y0)/6);
    const target=mount==='floor'&&item.inward?item.p.map((x,i)=>x+item.inward[i]*inset):item.p;
    moves[item.id]={mount,...move(m,{kind},target),...(kind==='wallReturn'&&item.depth!=null?{depth:item.depth}:{})};
  }
  function setQuantity(s,m,series,count,removeId){
    if(!Number.isInteger(count)||count<0||count>limits[series])throw Error('Введите целое количество от 0 до '+limits[series]+'.');
    const eq=s.equipment,fam=eq[s.type],list=m.fittings.ids[series];let last='';
    if(!list){
      const current=eq.extra.filter(f=>f.kind===series);
      if(removeId)eq.extra=eq.extra.filter(f=>f.id!==removeId);
      else if(count<current.length){const gone=new Set(current.slice(count).map(v=>v.id));eq.extra=eq.extra.filter(v=>!gone.has(v.id))}
      else for(let i=current.length;i<count;i++){
        last='m-'+crypto.randomUUID();eq.extra.push({id:last,kind:series,...(series==='ladder'?{steps:3}:{})});
      }
    }else{
      const data=series==='lights'?eq.lighting:fam,field=series==='lights'?'ids':series;
      const kept=removeId?list.filter(n=>key(s.type,series,n)!==removeId):list.slice(0,count);
      for(const n of list)if(!kept.includes(n))delete data.moves[key(s.type,series,n)];
      let next=Math.max(0,...list);
      while(kept.length<count){kept.push(++next);last=key(s.type,series,next)}
      if(removeId&&series==='skimmers'&&fam.returns===null)fam.returns=m.fittings.ids.returns.slice();
      data[field]=kept;
    }
    return last;
  }
  function migrateWallDistances(s,edges){
    for(const item of [...Object.values(s.equipment.overflow.moves),...Object.values(s.equipment.skimmer.moves),...Object.values(s.equipment.lighting.moves),...s.equipment.extra]){
      if(item.t!==undefined&&edges[item.edge]){item.along=C.distanceAt(edges[item.edge],item.t);delete item.t}
    }
  }
  function remapWalls(s,old,frame){
    migrateWallDistances(s,old.edges);
    const eq=s.equipment;
    const remap=location=>{
      const e=old.edges[location.edge];if(!e)return;
      const w=A.wall(frame.edges,e.at(C.atDistance(e,location.along)));
      Object.assign(location,{p:w.p,edge:w.edge,along:C.distanceAt(frame.edges[w.edge],w.t)});
    };
    for(const v of [eq.overflow,eq.skimmer,eq.lighting])Object.values(v.moves).forEach(remap);
    eq.extra.forEach(remap);
    if(old.edges[eq.lighting.edge])eq.lighting.edge=A.wall(frame.edges,old.edges[eq.lighting.edge].at(.5)).edge;
    if(s.skimSide==='edge'&&old.edges[s.skimEdge])s.skimEdge=A.wall(frame.edges,old.edges[s.skimEdge].at(.5)).edge;
  }
  function rows(m){
    const map=new Map();
    for(const f of m.fittings.items){
      const code=f.kind==='ladder'?'ladder-'+f.steps:f.kind;
      if(!map.has(code))map.set(code,{code,kind:f.kind,steps:f.steps,label:catalog[f.kind].name+(f.kind==='ladder'?' · ступеней '+f.steps:''),quantity:0});
      map.get(code).quantity++;
    }
    return [...map.values()];
  }
  return {catalog,limits,normalize,calculate,defaultMount,wallItem,nearestWall,floorPoint,move,store,changeMount,setQuantity,migrateWallDistances,remapWalls,rows};
})();
