const PoolPlan=(()=>{
  const C=PoolContour,G=PoolGeometry,ns='http://www.w3.org/2000/svg';
  function node(parent,tag,attrs,content){
    const e=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);
    if(content!==undefined)e.textContent=content;parent.append(e);return e;
  }
  const vector=(grp,points,attrs={})=>node(grp,'polyline',{points:points.map(p=>p.join(',')).join(' '),fill:'none',...attrs});
  function innerPoint(rings){
    const b=G.bounds(rings);let best=null,score=-1;
    for(let i=1;i<12;i++)for(let j=1;j<12;j++){
      const p=[b.x0+(b.x1-b.x0)*i/12,b.y0+(b.y1-b.y0)*j/12];if(!G.inside(p,rings))continue;
      let nearest=Infinity;
      for(const r of rings)for(let k=0;k<r.length;k++){const a=r[k],q=r[(k+1)%r.length],dx=q[0]-a[0],dy=q[1]-a[1],t=Math.max(0,Math.min(1,((p[0]-a[0])*dx+(p[1]-a[1])*dy)/(dx*dx+dy*dy||1)));nearest=Math.min(nearest,Math.hypot(p[0]-a[0]-dx*t,p[1]-a[1]-dy*t))}
      if(nearest>score){best=p;score=nearest}
    }
    return best||rings[0][0];
  }
  function overlay(svg,m,map,ui){
    const live=svg.id==='drawing',layer=node(svg,'g',{'class':'plan-overlay'}),p=map.project,obstacles=[];
    for(const f of m.fittings.items){const [x,y]=p(f.p);obstacles.push({x,y,w:14,h:14})}
    if(m.ext?.hatch){const [x,y]=p(m.ext.hatch.center),box=G.bounds(m.ext.hatch.r);obstacles.push({x,y,w:(box.x1-box.x0)*map.k,h:(box.y1-box.y0)*map.k})}
    function badge(pos,normal,label,attrs,style){
      const w=label.length*6.8+13,h=18,tangent=[-normal[1],normal[0]];
      let best,penalty=Infinity;
      const clearance=Math.abs(normal[0])*(w/2+5)+Math.abs(normal[1])*(h/2+5);
      const offsets=style==='zone-badge'||style==='room-badge'?[0,14,-14,29,-29]:[clearance,-clearance-1,clearance+13,-clearance-15,clearance+28,-clearance-28];
      for(const off of offsets)for(const side of [0,19,-19,42,-42]){
        const x=Math.min(map.w-w/2-3,Math.max(w/2+3,pos[0]+normal[0]*off+tangent[0]*side)),y=Math.min(map.h-h/2-3,Math.max(h/2+3,pos[1]+normal[1]*off+tangent[1]*side));
        const overlaps=obstacles.reduce((v,r)=>v+(Math.abs(x-r.x)<(w+r.w)/2+2&&Math.abs(y-r.y)<(h+r.h)/2+1?1:0),0),cost=overlaps*1000+Math.abs(off)*.8+Math.abs(side);
        if(cost<penalty){best={x,y,w,h};penalty=cost}
      }
      const {x,y}=best;obstacles.push(best);
      if(Math.hypot(x-pos[0],y-pos[1])>20)vector(layer,[pos,[x,y]],{stroke:'#667e7b','stroke-width':.8,'pointer-events':'none'});
      const g=node(layer,'g',{'class':style,...attrs});
      node(g,'rect',{x:x-w/2,y:y-h/2,width:w,height:h,rx:4});
      node(g,'text',{x,y:y+4,'text-anchor':'middle'},label);
    }
    const profiles=ui.showProfiles&&PoolLiner.of(m);
    if(profiles){
      const routes=node(layer,'g',{'class':'pvc-routes','pointer-events':'none','aria-hidden':'true'});
      for(const edge of profiles.profileEdges){
        if(edge.kind==='vertical')continue;
        const points=edge.points.map(p);
        if(edge.kind==='strip')vector(routes,points,{'class':'pvc-strip-halo'});
        vector(routes,points,{'class':edge.kind==='strip'?'pvc-strip':'pvc-angle','data-pvc-edge':edge.kind,'data-metres':edge.length});
      }
    }
    if(m.ext?.sump){
      const u=m.ext.sump,center=p(u.center),b=G.bounds(u.r);
      obstacles.push({x:center[0],y:center[1],w:(b.x1-b.x0)*map.k,h:(b.y1-b.y0)*map.k});
      badge(center,[0,1],'Приямок',live?{'data-sump':'',role:'button',tabindex:'0','aria-label':'Настроить дренажный приямок'}:{},'room-badge');
    }
    for(const z of m.zones){
      const loc=p(innerPoint(z.r)),label=z.name+' · '+PoolDraw.fmt(z.depth)+' м';
      badge(loc,[0,1],label,live?{'data-zone-click':z.index,role:'button',tabindex:'0','aria-label':'Настроить зону '+z.name}:{},'zone-badge');
    }
    if(m.ext?.attached){
      const loc=p(m.ext.center);
      if(G.inside(m.ext.center,m.ext.ip))badge(loc,[0,1],'Техпомещение',live?{'data-room':'',role:'button',tabindex:'0','aria-label':'Настроить техническое помещение'}:{},'room-badge');
    }
    const round=m.s.shape==='circle'||m.s.shape==='ell';
    const edges=ui.zoneEdit>=0&&m.zones[ui.zoneEdit]&&live?m.zones[ui.zoneEdit].points.map((a,i)=>PoolAnchors.zoneEdge(m,m.zones[ui.zoneEdit],i)):m.edges;
    const zone=live&&ui.zoneEdit>=0&&m.zones[ui.zoneEdit];const winding=Math.sign(G.signed(C.sample(edges)));
    edges.forEach((e,i)=>{
      const pts=Array.from({length:e.n+1},(_,j)=>p(e.at(j/e.n)));
      if(live)vector(layer,pts,{'data-edge':i,'class':'edge-hit',stroke:'transparent','stroke-width':13});
      if(zone)vector(layer,pts,{stroke:'#775d93','stroke-width':1.7,'stroke-dasharray':'5 3','pointer-events':'none'});
      if(round&&!zone&&i!==0)return;
      const mid=e.at(.5),d=e.dir(.5),n=[d[1]*winding,-d[0]*winding],circ=round&&!zone;
      const label=(circ?'P ':e.k?'⌒ ':'')+PoolDraw.mm(circ?m.edges.reduce((a,v)=>a+v.len,0):e.len);
      badge(p(mid),n,label,live?{'data-length':i,role:'button',tabindex:'0','aria-label':(circ?'Периметр':'Длина стороны '+(i+1))+' '+label+' мм. Изменить'}:{},live?'length-badge':'length-print');
    });
    if(live&&(!round||zone)&&ui.mode!=='zoneDraw'){
      edges.forEach((e,i)=>{
        const [x,y]=p(e.a);node(layer,'circle',{cx:x,cy:y,r:ui.mode==='delete'?6.5:4.7,'data-vertex':i,'class':'edit-vertex',tabindex:'0',role:'button','aria-label':'Точка '+(i+1)});
      });
      if(!zone&&m.s.shape==='custom')edges.forEach((e,i)=>{if(!e.k)return;const [x,y]=p(e.at(.5));node(layer,'rect',{x:x-3.5,y:y-3.5,width:7,height:7,transform:'rotate(45 '+x+' '+y+')','data-arc':i,'class':'arc-grip',role:'button',tabindex:'0','aria-label':'Кривизна стены '+(i+1)})});
    }
    if(live){
      const clip=node(layer,'clipPath',{id:'zone-pool-clip'});node(clip,'polygon',{points:m.pool[0].map(p).map(v=>v.join(',')).join(' ')});
    }
    if(live&&ui.draft?.length){
      const group=node(layer,'g',{'clip-path':'url(#zone-pool-clip)'}),hs=ui.draft.map(q=>PoolAnchors.constrain(m,q));
      const outline=hs.flatMap((h,i)=>i+1<hs.length?PoolAnchors.segment(m,h,hs[i+1]).slice(0,-1):[h.p]);
      if(hs.length>2){const closed=[...outline,...PoolAnchors.segment(m,hs.at(-1),hs[0]).slice(1)];node(group,'polygon',{points:closed.map(p).map(v=>v.join(',')).join(' '),fill:'#966bb738','pointer-events':'none'})}
      vector(group,outline.map(p),{stroke:'#785392','stroke-width':2,'pointer-events':'none'});
      hs.forEach((v,i)=>{const [x,y]=p(v.p);node(layer,'circle',{cx:x,cy:y,r:i?4:6,fill:'#fff',stroke:'#785392','stroke-width':2,'data-draft':i})});
    }
    if(profiles)for(const edge of profiles.profileEdges.filter(e=>e.kind==='vertical')){
      const xy=p(edge.points[0]),[x,y]=xy;
      node(layer,'circle',{cx:x,cy:y,r:6.5,'class':'pvc-vertical','pointer-events':'none','data-pvc-edge':'vertical','data-metres':edge.length});
      badge(xy,[0,-1],'↕ '+PoolDraw.fmt(edge.length,3)+' м',{'pointer-events':'none'},'pvc-height');
    }
  }
  return {overlay,node,vector,innerPoint};
})();

function createPoolEditor(api){
  const {ui}=api,C=PoolContour,G=PoolGeometry,P=PoolState,D=PoolDraw;
  const el=id=>document.getElementById(id),svg=el('drawing'),pop=el('edge-pop'),dialog=el('gutter-dialog'),zd=el('zone-dialog'),esc=api.escape;
  const clone=P.duplicate,raw=v=>String(Math.round(v*1e7)/1e7).replace('.',',');
  let drag=null,edgeDraft=null,profileDraft=null,lastRun=null,zoneDraft=null,suppress=false;
  ui.mode='select';ui.zoneEdit=-1;ui.draft=[];
  const formStarts=new Map();
  const formValues=form=>JSON.stringify([...form.querySelectorAll('input,select,textarea')].map(n=>['radio','checkbox'].includes(n.type)?n.checked:n.value));
  function watchForm(form){formStarts.set(form,formValues(form))}
  function pending(){return (ui.mode==='zoneDraw'&&ui.draft.length>0)||[...formStarts].some(([form,start])=>(form===pop?!pop.hidden:form.open)&&formValues(form)!==start)}
  for(const form of [pop,dialog,zd]){
    for(const event of ['input','change'])form.addEventListener(event,()=>api.status());
    form.addEventListener('close',()=>{if(!form.open){formStarts.delete(form);api.status()}});
  }
  function message(t){el('alert').hidden=false;el('alert').textContent=t}
  function closeEdge(){edgeDraft=null;pop.hidden=true;if(formStarts.delete(pop))api.status()}
  function change(s){
    try{api.commit(s);return true}
    catch(e){message(e.message);return false}
  }
  function mode(name,zone=-1){
    closeEdge();ui.mode=name;ui.zoneEdit=zone;ui.draft=[];drag=null;api.plan();tools();
  }
  function tools(){
    const drawing=ui.mode==='zoneDraw',edit=ui.zoneEdit>=0;
    document.querySelectorAll('[data-tool]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tool===ui.mode)));
    el('start-zone').setAttribute('aria-pressed',String(drawing));el('edit-strip').hidden=!drawing&&!edit&&ui.mode==='select';
    el('finish-zone').hidden=!drawing;el('finish-zone').disabled=ui.draft.length<3;el('end-edit').textContent=drawing?'Отмена':'Завершить';
    const prefix=edit&&api.model()?.zones[ui.zoneEdit]?'Зона «'+api.model().zones[ui.zoneEdit].name+'». ':'';
    el('edit-hint').textContent=drawing?'Обведите зону точками на плане. Точек: '+ui.draft.length+'.':prefix+(ui.mode==='add'?'Нажмите в нужном месте стороны.':ui.mode==='delete'?'Выберите точку для удаления.':'Перетащите вершину или выберите её длину.');
    api.status();
  }
  const design=()=>clone(api.model().s);
  function editable(s){
    if(ui.zoneEdit>=0){const z=s.zones[ui.zoneEdit];return {points:z.points,bulges:z.points.map(()=>0)}}
    if(s.shape!=='custom'){Object.assign(s,C.materialize(s));s.shape='custom'}
    return s;
  }
  function local(ev){const pt=svg.createSVGPoint();pt.x=ev.clientX;pt.y=ev.clientY;const a=pt.matrixTransform(svg.getScreenCTM().inverse());return [a.x,a.y]}
  function metres(ev){const [x,y]=local(ev);return api.map().unproject(x,y)}
  function decimalPair(p){return p.map(v=>Math.round(v*1e6)/1e6)}
  function snapZone(pt){
    const m=api.model(),tol=el('snap').checked?10/api.map().k:0,wall=PoolAnchors.constrain(m,pt,tol);
    if(wall.anchor||!tol)return wall.p;
    const vs=[...ui.draft,...m.s.zones.flatMap(z=>z.points)],aligned=vs.find(v=>C.dist(pt,v)<tol)||C.snap(pt,vs,-1,ui.draft.at(-1),tol,true).p;
    return PoolAnchors.constrain(m,aligned,tol).p;
  }
  function split(i,t){
    const s=design(),r=editable(s);if(r.points.length>=100){message('На контуре уже 100 точек.');return}
    const u=Math.max(.001,Math.min(.999,t));C.insert(r.points,r.bulges,i,u);
    if(ui.zoneEdit>=0){
      const zone=s.zones[ui.zoneEdit],m=api.model(),old=m.zones[ui.zoneEdit],j=(i+1)%old.points.length;
      const link=PoolAnchors.shared(old.anchors[i],old.anchors[j],m.edges.length);
      const q=link?m.edges[link.edge].at(link.a+(link.b-link.a)*u):r.points[i+1],v=PoolAnchors.constrain(m,q);
      r.points[i+1]=v.p;zone.anchors.splice(i+1,0,v.anchor);
    }
    if(ui.zoneEdit<0&&s.roomSide==='edge'&&s.roomEdge>i)s.roomEdge++;
    if(change(s))closeEdge();
  }
  function drop(i){
    const s=design(),r=editable(s);
    try{C.remove(r.points,r.bulges,i);if(ui.zoneEdit>=0)s.zones[ui.zoneEdit].anchors.splice(i,1);if(ui.zoneEdit<0&&s.roomSide==='edge'&&s.roomEdge>=i)s.roomEdge=Math.max(0,s.roomEdge-1);change(s)}catch(e){message(e.message)}
  }
  function edgeTarget(ev){
    const target=ev.target.closest('[data-length],[data-edge],[data-arc]');
    if(target)return Number(target.dataset.length??target.dataset.edge??target.dataset.arc);
    return null;
  }
  function handleClick(ev){
    if(!api.isPlan()||ui.mode==='fixtureAdd'||ev.target.closest('[data-fitting]'))return;
    if(suppress){suppress=false;return}
    if(!api.model())return;
    const m=api.model(),pt=metres(ev),i=edgeTarget(ev),vertex=ev.target.closest('[data-vertex]');
    if(ui.mode==='zoneDraw'){
      if(ui.draft.length>2&&C.dist(pt,ui.draft[0])*api.map().k<11){finishZone();return}
      const q=decimalPair(snapZone(pt));if(!ui.draft.length||C.dist(q,ui.draft.at(-1))>.002)ui.draft.push(q);tools();api.redraw();return;
    }
    if(ui.mode==='delete'){if(vertex)drop(+vertex.dataset.vertex);return}
    if(ui.mode==='add'){
      const s=design(),r=editable(s),edges=r.points.map((a,i)=>ui.zoneEdit>=0?PoolAnchors.zoneEdge(m,s.zones[ui.zoneEdit],i):C.edge(a,r.points[(i+1)%r.points.length],r.bulges[i]));
      let index=0,dist=Infinity,t=.5;
      for(let j=0;j<edges.length;j++){const v=C.nearest(edges[j],pt),d=C.dist(pt,edges[j].at(v));if(d<dist){dist=d;index=j;t=v}}
      if(dist*api.map().k<22)split(index,t);return;
    }
    if(ev.target.closest('[data-zone-click]')){openZone(+ev.target.closest('[data-zone-click]').dataset.zoneClick);return}
    if(ev.target.closest('[data-sump]')){roomSettings('sumpL');return}
    if(ev.target.closest('[data-room]')){roomSettings();return}
    if(i!==null&&!vertex)openEdge(i);else if(!vertex)closeEdge();
  }
  svg.addEventListener('click',handleClick);
  svg.addEventListener('keydown',e=>{
    if(!['Enter',' ','Delete','Backspace'].includes(e.key))return;
    const v=e.target.dataset.vertex,l=e.target.dataset.length,z=e.target.dataset.zoneClick;
    if(v!==undefined&&(e.key==='Delete'||e.key==='Backspace'||ui.mode==='delete')){e.preventDefault();drop(+v)}
    else if(l!==undefined){e.preventDefault();ui.mode==='add'?split(+l,.5):openEdge(+l)}
    else if(z!==undefined){e.preventDefault();openZone(+z)}
    else if(e.target.hasAttribute('data-sump')){e.preventDefault();roomSettings('sumpL')}
    else if(e.target.hasAttribute('data-room')){e.preventDefault();roomSettings()}
  });
  function roomSettings(field='roomSide'){el('group-pit').open=true;el('group-pit').querySelector('[data-key="'+field+'"]').focus()}
  svg.addEventListener('pointerdown',e=>{
    suppress=false;if(!api.isPlan()||ui.mode!=='select'||!api.model())return;
    const v=e.target.dataset.vertex,a=e.target.dataset.arc;if(v===undefined&&a===undefined)return;
    closeEdge();const s=design(),r=editable(s),i=Number(v??a);drag={s,r,i,arc:a!==undefined,original:[...r.points[i]],start:local(e),moved:false};svg.setPointerCapture(e.pointerId);e.preventDefault();
  });
  svg.addEventListener('pointermove',e=>{
    if(!drag)return;
    const pos=local(e);if(!drag.moved&&C.dist(pos,drag.start)<2)return;drag.moved=true;
    const {r,i}=drag,pt=metres(e),project=api.map().project;
    svg.querySelector('#plan-ghost')?.remove();const ghost=PoolPlan.node(svg,'g',{id:'plan-ghost','pointer-events':'none'});
    if(drag.arc){
      const a=r.points[i],b=r.points[(i+1)%r.points.length],c=C.dist(a,b),mid=C.mix(a,b,.5);
      r.bulges[i]=Math.max(-24,Math.min(24,2*((pt[0]-mid[0])*(b[1]-a[1])-(pt[1]-mid[1])*(b[0]-a[0]))/(c*c)));
    }else{
      const snapped=C.snap(pt,r.points,i,drag.original,9/api.map().k,el('snap').checked&&!e.altKey,e.shiftKey);
      if(ui.zoneEdit>=0){
        const m=api.model(),tol=el('snap').checked&&!e.altKey?10/api.map().k:0,wall=PoolAnchors.constrain(m,pt,tol);
        const here=wall.anchor?wall:PoolAnchors.constrain(m,snapped.p,tol);
        r.points[i]=here.p;drag.s.zones[ui.zoneEdit].anchors[i]=here.anchor;
        ghost.setAttribute('clip-path','url(#zone-pool-clip)');
      }else r.points[i]=decimalPair(snapped.p);
      for(const [q,why] of [[drag.original,'Исходная'],...snapped.guides]){
        const [x,y]=project(q);PoolPlan.vector(ghost,[project(q),project(snapped.p)],{stroke:'#9d593c','stroke-dasharray':'4 3'});
        PoolPlan.node(ghost,'circle',{cx:x,cy:y,r:4,fill:'none',stroke:'#9d593c'});
        if(why!=='Исходная')PoolPlan.node(ghost,'text',{x:x+7,y:y-6},why);
      }
    }
    try{
      const edges=r.points.map((a,j)=>ui.zoneEdit>=0?PoolAnchors.zoneEdge(api.model(),drag.s.zones[ui.zoneEdit],j):C.edge(a,r.points[(j+1)%r.points.length],r.bulges[j]||0)),pts=C.sample(edges);
      PoolPlan.vector(ghost,[...pts,pts[0]].map(project),{stroke:'#075d68','stroke-width':2});
    }catch{}
  });
  svg.addEventListener('pointerup',()=>{if(!drag)return;const d=drag;drag=null;if(d.moved){suppress=true;change(d.s);api.redraw()}});
  svg.addEventListener('pointercancel',()=>{drag=null;api.redraw()});
  function openEdge(i){
    if(!api.model())return;
    const s=design(),zone=ui.zoneEdit>=0,round=!zone&&['circle','ell'].includes(s.shape);
    const e=zone?PoolAnchors.zoneEdge(api.model(),s.zones[ui.zoneEdit],i):api.model().edges[i];
    const sign=Math.sign(G.signed(zone?s.zones[ui.zoneEdit].points:C.sample(api.model().edges)));
    const perimeter=round?api.model().edges.reduce((v,e)=>v+e.len,0):0;
    edgeDraft={i,s,e,c:e.chord||C.dist(e.a,e.b),k:e.k||0,sign,zone,round,perimeter};
    pop.innerHTML='<div class="pop-head"><strong>'+(round?'Периметр '+(s.shape==='circle'?'круга':'овала'):(zone?'Граница зоны ':'Стена ')+(i+1))+'</strong><button type="button" class="dialog-x" id="close-edge" aria-label="Закрыть">×</button></div>'+
      '<label class="field">'+(round?'Периметр, м':'Длина по стене, м')+'<input id="edge-length" inputmode="decimal"></label>'+
      (!round&&!zone?'<label class="field">Линия<select id="edge-type"><option value="line">Прямая</option><option value="arc">Дуга окружности</option></select></label><div id="arc-params"><div class="fields"><label class="field">Стрела, м<input id="edge-sag" inputmode="decimal"></label><label class="field">Радиус, м<input id="edge-radius" inputmode="decimal"></label></div><div class="fields"><label class="field">Изгиб<select id="edge-dir"><option value="1">Наружу</option><option value="-1">Внутрь</option></select></label><label class="field">Дуга<select id="edge-span"><option value="minor">До 180°</option><option value="major">Больше 180°</option></select></label></div></div>':'')+
      '<p id="edge-error" class="form-error" hidden></p><div class="pop-buttons"><button type="submit" class="primary">Применить</button>'+(!round?'<button type="button" class="light" id="split-edge">Разделить пополам</button>':'<button type="button" class="light" id="free-round">Править дуги</button>')+'</div>'+(!zone&&!round?'<button type="button" class="text-btn" id="room-here">Примкнуть техпомещением</button>':'');
    pop.hidden=false;syncEdge();watchForm(pop);el('close-edge').onclick=closeEdge;
    if(el('split-edge'))el('split-edge').onclick=()=>split(i,.5);
    if(el('free-round'))el('free-round').onclick=()=>{const v=design();Object.assign(v,C.materialize(v));v.shape='custom';if(change(v))closeEdge()};
    if(el('room-here'))el('room-here').onclick=()=>{const v=design();if(v.pit==='outside'){el('edge-error').textContent='Уберите прежний отдельный короб в параметрах техпомещения.';el('edge-error').hidden=false;return}v.room='attached';v.roomSide='edge';v.roomEdge=i;if(api.model().s.room==='none')v.roomL=Math.min(v.roomL,e.len*.8);if(change(v)){closeEdge();el('group-pit').open=true}};
    positionEdge();el('edge-length').focus();el('edge-length').select();
  }
  function positionEdge(){
    if(pop.hidden||!edgeDraft||!api.map())return;
    const view=svg.getBoundingClientRect(),paper=el('paper').getBoundingClientRect(),box=svg.viewBox.baseVal,anchor=api.map().project(edgeDraft.e.at(.5));
    const x=view.left-paper.left+anchor[0]*view.width/box.width,y=view.top-paper.top+anchor[1]*view.height/box.height;
    pop.style.left=Math.max(4,Math.min(paper.width-pop.offsetWidth-5,x+12))+'px';pop.style.top=Math.max(3,Math.min(paper.height-pop.offsetHeight-3,y-65))+'px';
  }
  function syncEdge(skip=''){
    const d=edgeDraft;if(!d)return;
    const abs=Math.abs(d.k),ratio=abs?(1+abs*abs)*Math.atan(abs)/abs:1;
    const set=(id,value)=>{const a=el(id);if(a&&id!==skip)a.value=value};
    set('edge-length',raw(d.round?d.perimeter:d.zone?d.zoneLength??d.e.len:d.c*ratio));if(!el('edge-type'))return;
    set('edge-type',abs?'arc':'line');el('arc-params').hidden=!abs;
    if(abs){set('edge-sag',raw(abs*d.c/2));set('edge-radius',raw(d.c*(1+abs*abs)/(4*abs)));set('edge-dir',String(Math.sign(d.k)*d.sign));set('edge-span',abs>1?'major':'minor')}
  }
  function inputEdge(e){
    const id=e.target.id,d=edgeDraft;if(!d)return;const val=P.parse(e.target.value);
    const error=el('edge-error');error.hidden=true;pop.querySelector('[type=submit]').disabled=false;
    try{
      if(id==='edge-length'){if(!(val>.001))throw Error('Введите положительную длину.');if(d.round)d.perimeter=val;else if(d.zone){d.zoneLength=val;d.c=val}else{const k=Math.abs(d.k);d.c=val/(k?(1+k*k)*Math.atan(k)/k:1)}}
      if(id==='edge-type')d.k=e.target.value==='arc'?(d.k||.24*d.sign):0;
      if(id==='edge-dir')d.k=Math.abs(d.k)*d.sign*Number(e.target.value);
      if(id==='edge-sag'){if(!(val>0))throw Error('Стрела должна быть больше нуля.');d.k=Math.sign(d.k)*2*val/d.c}
      if(id==='edge-radius'||id==='edge-span'){
        const r=P.parse(el('edge-radius').value);if(!(r>=d.c/2-.000001))throw Error('Минимальный радиус — половина хорды, '+D.fmt(d.c/2,3)+' м.');
        const k=d.c/(2*(r+Math.sqrt(Math.max(0,r*r-d.c*d.c/4))));d.k=Math.sign(d.k)*(el('edge-span').value==='major'?1/k:k);
      }
      if(Math.abs(d.k)>25)throw Error('Для замкнутой окружности выберите форму «Круг».');
      syncEdge(id);
    }catch(err){error.textContent=err.message;error.hidden=false;pop.querySelector('[type=submit]').disabled=true}
    positionEdge();
  }
  pop.addEventListener('input',inputEdge);
  pop.addEventListener('submit',e=>{
    e.preventDefault();const d=edgeDraft;if(!d||!el('edge-error').hidden)return;const s=design(),i=d.i;
    if(d.round){const f=d.perimeter/api.model().edges.reduce((a,e)=>a+e.len,0);s.L*=f;if(s.shape==='ell')s.W*=f}
    else if(!d.zone&&!d.k&&s.shape==='rect'){s[i%2?'W':'L']=d.c}
    else if(!d.zone&&!d.k&&s.shape==='notch'){
      if(i===0)s.L=d.c;if(i===1)s.W=d.c+s.notchW;if(i===2)s.notchL=d.c;if(i===3)s.notchW=d.c;if(i===4)s.L=d.c+s.notchL;if(i===5)s.W=d.c;
    }else{
      const r=editable(s),j=(i+1)%r.points.length,a=r.points[i],b=r.points[j],c=C.dist(a,b);r.points[j]=C.mix(a,b,d.c/c);r.bulges[i]=d.k;
      if(d.zone){
        const m=api.model(),zone=s.zones[ui.zoneEdit],link=PoolAnchors.shared(zone.anchors[i],zone.anchors[j],m.edges.length);
        if(link&&d.zoneLength){
          const wall=m.edges[link.edge],direction=Math.sign(link.b-link.a),limit=direction>0?1:0;
          const partLength=t=>PoolAnchors.zoneEdge(m,{points:[wall.at(link.a),wall.at(t)],anchors:[{edge:link.edge,t:link.a},{edge:link.edge,t}]},0).len;
          if(d.zoneLength>partLength(limit)+.0001){el('edge-error').textContent='Заданная длина выходит за пределы привязанной стены.';el('edge-error').hidden=false;return}
          let lo=link.a,hi=limit;
          for(let k=0;k<26;k++){const mid=(lo+hi)/2;if(C.dist(wall.at(mid),wall.at(link.a))<.001||partLength(mid)<d.zoneLength)lo=mid;else hi=mid}
          r.points[j]=wall.at(hi);
        }else if(!d.zoneLength)r.points[j]=m.s.zones[ui.zoneEdit].points[j];
        const v=PoolAnchors.constrain(m,r.points[j]);s.zones[ui.zoneEdit].anchors[j]=v.anchor;r.points[j]=v.p}
    }
    if(change(s))closeEdge();else{el('edge-error').textContent=el('alert').textContent;el('edge-error').hidden=false}
  });
  function targetMode(tool){mode(tool,ui.zoneEdit)}
  document.querySelectorAll('[data-tool]').forEach(b=>b.onclick=()=>targetMode(b.dataset.tool));
  el('end-edit').onclick=()=>mode('select');el('start-zone').onclick=()=>mode('zoneDraw');el('finish-zone').onclick=()=>finishZone();
  function finishZone(){if(ui.draft.length>=3)openZone(-1,clone(ui.draft))}
  function openZone(i,points){
    const m=api.model();if(!m)return;
    zoneDraft={i,value:i>=0?clone(m.s.zones[i]):{name:m.s.zones.length?'Зона '+(m.s.zones.length+1):'Детская',depth:.65,points:points||[],transition:'drop',construction:'profile',n:2,run:280}};
    const z=zoneDraft.value;el('zone-title').textContent=i>=0?'Параметры зоны':'Новая зона дна';
    el('zone-fields').innerHTML='<div class="fields"><label class="field">Название<input id="z-name" maxlength="50" value="'+esc(z.name)+'"></label><label class="field">Глубина от воды, м<input id="z-depth" inputmode="decimal" value="'+raw(z.depth)+'"></label></div><label class="field">Конструкция зоны<select id="z-construction"><option value="profile">Перепад несущей плиты дна</option><option value="fill">Монолитная надбетонка по плите</option></select></label><p class="help" id="z-build-note"></p><label class="field">Граница уровней<select id="z-transition"><option value="drop">Вертикальный уступ</option><option value="steps">Переход ступенями внутрь зоны</option></select></label><div class="fields" id="z-treads"><label class="field">Промежуточных ступеней<input id="z-n" inputmode="numeric" value="'+z.n+'"></label><label class="field">Проступь, мм<input id="z-run" inputmode="decimal" value="'+raw(z.run)+'"></label></div><details><summary>Координаты границы</summary><label class="field">X и Y в метрах, по одной вершине на строку<textarea id="z-points" rows="5">'+esc(z.points.map(p=>p.map(raw).join('   ')).join('\n'))+'</textarea></label></details>';
    const construction=el('z-construction');construction.value=z.construction||'profile';
    const describe=()=>el('z-build-note').textContent=construction.value==='fill'?'Плита проходит под зоной на основной отметке. Дополнительный бетон поднимает чистое дно.':'Несущая плита повторяет уровни дна. Ведомость учитывает плиту и вертикальные уступы.';
    construction.onchange=describe;describe();el('z-transition').value=z.transition;const update=()=>{el('z-treads').hidden=el('z-transition').value!=='steps'};el('z-transition').onchange=update;update();
    el('zone-error').hidden=true;zd.showModal();watchForm(zd);
  }
  el('zone-form').onsubmit=e=>{
    e.preventDefault();const s=design(),i=zoneDraft.i;
    const value={construction:el('z-construction').value,name:el('z-name').value,depth:P.parse(el('z-depth').value),transition:el('z-transition').value,n:P.parse(el('z-n').value),run:P.parse(el('z-run').value),points:el('z-points').value.trim().split(/\n+/).map(v=>v.trim().split(/[\s;]+/).map(P.parse))};
    if(i>=0)value.anchors=value.points.map((p,j)=>zoneDraft.value.points[j]&&C.dist(p,zoneDraft.value.points[j])<.000001?zoneDraft.value.anchors?.[j]:null);
    if(i<0)s.zones.push(value);else s.zones[i]=value;
    if(change(s)){zd.close();mode('select');el('group-zones').open=true}else{el('zone-error').textContent=el('alert').textContent;el('zone-error').hidden=false}
  };
  function zonesList(m){
    const list=el('zone-list');list.innerHTML='';
    m.zones.forEach(z=>{
      const div=document.createElement('div');div.className='zone-row';
      div.innerHTML='<strong>'+esc(z.name)+'</strong><small>'+D.fmt(z.depth)+' м · '+D.fmt(z.area)+' м² · '+(z.construction==='fill'?'надбетонка':'перепад плиты')+'</small><div><button type="button" class="light" data-action="props">Глубина</button><button type="button" class="light" data-action="edit">Граница</button><button type="button" class="text-btn" data-action="remove">Удалить</button></div>';
      div.onclick=e=>{const a=e.target.dataset.action;if(a==='props')openZone(z.index);if(a==='edit')mode('select',z.index);if(a==='remove'){const s=design();s.zones.splice(z.index,1);if(change(s))mode('select')}};list.append(div);
    });
  }
  function profilePicture(svg,s,g){
    const node=PoolPlan.node,line=PoolPlan.vector;
    svg.replaceChildren();svg.setAttribute('viewBox','0 0 530 350');
    const wall=s.wall/1000,k=Math.min(355/(wall+g.extent),195/g.depth),x=(515-(wall+g.extent)*k)/2+wall*k,y=66;
    const p=([u,d])=>[x+u*k,y+d*k];
    function polygon(points,fill,stroke){node(svg,'polygon',{points:points.map(p).map(v=>v.join(',')).join(' '),fill,stroke,'stroke-width':1.4,'stroke-linejoin':'round'})}
    const hatch=svg.id+'-hatch',defs=node(svg,'defs',{}),pattern=node(defs,'pattern',{id:hatch,width:8,height:8,patternUnits:'userSpaceOnUse'});
    node(pattern,'path',{d:'M-1 1L1 -1M0 8L8 0M7 9L9 7',stroke:'#9ba99b','stroke-width':.85});
    polygon(g.profileOutline,'#d4dbcd','#435c52');polygon(g.profileOutline,'url(#'+hatch+')','none');
    polygon(g.prof,'#d3e6e5','#357b83');line(svg,[p(g.prof[0]),p(g.prof.at(-1))],{stroke:'#308b98','stroke-dasharray':'5 3'});
    node(svg,'text',{x:p([-wall,0])[0],y:y-25,'text-anchor':'middle',class:'profile-note'},'Чаша');
    function dim(a,b,offset,key,value,vert=false){
      const A=p(a),B=p(b),g=node(svg,'g',{'class':'profile-marks',tabindex:'0',role:'button','data-gfocus':key,'aria-label':(P.labels[key]||'Смещение дна')+' '+value+' мм'});
      const U=vert?[offset,A[1]]:[A[0],offset],V=vert?[offset,B[1]]:[B[0],offset];
      for(const [from,to] of [[A,U],[B,V]])line(g,[from,to],{stroke:'#9aa9a2','stroke-width':.8});
      line(g,[U,V],{stroke:'#637e76','stroke-width':1});
      for(const q of [U,V])line(g,[[q[0]-3,q[1]+3],[q[0]+3,q[1]-3]],{stroke:'#58796f','stroke-width':1.3});
      const tx=(U[0]+V[0])/2,ty=(U[1]+V[1])/2;
      const label=node(g,'text',{x:tx,y:ty-5,'text-anchor':'middle'},String(value));
      if(vert)label.setAttribute('transform','rotate(-90 '+tx+' '+ty+')');
    }
    const w=g.w,h=g.h,n=g.near,base=g.baseDepth,outer=g.body;
    dim([n,0],[n+w,0],y-26,'gW',s.gW);dim([n+w,0],[n+w,h],Math.min(506,p([g.extent,0])[0]+27),'gD',s.gD,true);
    dim([n,h],[n,base],Math.max(39,p([-wall,0])[0]-8),'gBaseT',s.gBaseT,true);
    dim([n+w,h],[outer,h],p([0,base])[1]+21,'gT',s.gT);
    if(g.drop){
      dim([0,g.depth],[g.run,base],p([0,g.depth])[1]+23,'gHaunchRun',Math.round(g.run*1000));
      dim([0,base],[0,g.depth],Math.max(24,p([-wall,0])[0]-21),'gHaunchDrop',s.gHaunchDrop,true);
    }
    if(n>0)dim([0,0],[n,0],y-8,'gNear',s.gNear);
    if(s.channel==='trap'){
      dim(g.prof[1],g.prof[2],p([0,base])[1]+13,'gBottom',s.gBottom);
      const shift=(s.gW-s.gBottom)*s.gBottomPos/100;
      if(shift>5)dim([n,h],g.prof[1],p([0,h])[1]-7,'gBottomShift',raw(shift));
    }
    if(s.channel==='slot'){dim(g.prof[0],g.prof.at(-1),y-6,'slot',s.slot);dim(g.prof[0],g.prof[1],p([n,0])[0]+6,'cover',s.cover,true)}
    if(s.gSeat==='on'){
      const d=s.gSeatDrop/1000,h2=s.gSeatH/1000,edge=outer;
      dim([edge,d],[edge+s.gSeatW/1000,d],p([0,d])[1]-9,'gSeatW',s.gSeatW);
      dim([edge+s.gSeatW/1000,d],[outer+s.gSeatW/1000,d+h2],Math.min(485,p([g.extent,0])[0]+7),'gSeatH',s.gSeatH,true);
      if(d>.005)dim([outer,0],[edge,d],p([outer,0])[0]+11,'gSeatDrop',s.gSeatDrop,true);
    }
    node(svg,'text',{x:265,y:327,'text-anchor':'middle','class':'profile-note'},'Примыкание '+P.choices.gIncline[s.gIncline].toLowerCase());
  }
  function openProfile(){
    if(!api.model()?.g)return;
    profileDraft=design();profileDraft.gBottomShift=(profileDraft.gW-profileDraft.gBottom)*profileDraft.gBottomPos/100;
    lastRun=profileDraft.gHaunchRun||null;
    const f=(key,label,unit='мм')=>'<label class="field">'+label+'<span class="control"><input inputmode="decimal" data-gkey="'+key+'" value="'+raw(profileDraft[key])+'"><em>'+unit+'</em></span></label>';
    const sel=(key,label)=>'<label class="field">'+label+'<select data-gkey="'+key+'">'+Object.entries(P.choices[key]).map(([v,n])=>'<option value="'+v+'"'+(profileDraft[key]===v?' selected':'')+'>'+n+'</option>').join('')+'</select></label>';
    const pair=(a,b)=>'<div class="fields">'+a+b+'</div>';
    const junctions=Object.entries(P.choices.gIncline).map(([v,label])=>{
      const underside=v==='sloped'?'L19 28':'H19';
      return '<label class="junction-choice"><input type="radio" name="junction" data-gkey="gIncline" value="'+v+'"'+(profileDraft.gIncline===v?' checked':'')+'><svg viewBox="0 0 42 34" aria-hidden="true"><path d="M7 3H20V12H29V3H37V9H40V15H36V17'+underside+'V31H7Z" fill="#c6d3c7" stroke="#435e52" stroke-linejoin="round"/><path d="M20 5H29V12H20Z" fill="#85bac0"/></svg><span>'+label+'</span></label>';
    }).join('');
    el('profile-fields').innerHTML=sel('channel','Форма камеры')+pair(f('gW','Ширина сверху'),f('gD','Глубина'))+
      pair(f('gT','Наружная стенка'),f('gBaseT','Дно оболочки'))+f('gNear','Полка от стены чаши до камеры')+
      '<div class="dialog-fields subset" data-gwhen="trap">'+pair(f('gBottom','Ширина снизу'),f('gBottomShift','Смещение дна'))+'<p class="help">Смещение задаётся от ближней стенки. Ноль оставляет эту сторону прямой при вертикальной камере.</p></div><div class="dialog-fields subset" data-gwhen="slot">'+pair(f('slot','Ширина щели'),f('cover','Толщина крышки'))+f('gSlotPos','Положение щели от чаши','%')+'</div>'+
      '<fieldset class="junctions"><legend>Примыкание снизу к стене чаши</legend><div>'+junctions+'</div></fieldset><div class="dialog-fields subset" data-gwhen="sloped"><label class="check"><input type="checkbox" id="full-haunch"> Скос на всю ширину под жёлобом</label>'+pair(f('gHaunchRun','Вылет скоса от стены'),f('gHaunchDrop','Понижение у стены'))+'<p class="help">Понижение отсчитывается от низа лотка до примыкания к стене.</p></div>'+
      sel('gSeat','Опора внешней плиты или террасы')+'<div class="dialog-fields subset" data-gwhen="on">'+pair(f('gSeatW','Ширина опорной полки'),f('gSeatH','Высота торца под полкой'))+f('gSeatDrop','Полка ниже борта')+'<p class="help">Высота торца и отметка полки связаны общей высотой лотка.</p></div>';
    validateProfile();dialog.showModal();watchForm(dialog);
  }
  function validateProfile(){
    const m=api.model(),err=el('profile-error'),submit=el('gutter-form').querySelector('[type=submit]');
    for(const n of el('profile-fields').querySelectorAll('[data-gwhen]'))n.hidden=![profileDraft.channel,profileDraft.gIncline,profileDraft.gSeat].includes(n.dataset.gwhen);
    const full=P.parse(profileDraft.gHaunchRun)===0,run=el('profile-fields').querySelector('[data-gkey="gHaunchRun"]');
    el('full-haunch').checked=full;
    if(full){const width=P.parse(profileDraft.gNear)+P.parse(profileDraft.gW)+P.parse(profileDraft.gT)+(profileDraft.gSeat==='on'?P.parse(profileDraft.gSeatW):0);run.value=Number.isFinite(width)?raw(width):''}
    try{
      const s=P.normalize(profileDraft),g=G.gutter(s,m.outer);profilePicture(el('large-profile'),s,g);err.hidden=true;submit.disabled=false;return s;
    }catch(e){err.textContent=e.message;err.hidden=false;submit.disabled=true;return null}
  }
  function changeProfile(e){
    const input=e.target,key=input.dataset.gkey;
    if(input.id==='full-haunch'){
      if(e.type==='input')return;
      const field=el('profile-fields').querySelector('[data-gkey="gHaunchRun"]');
      if(input.checked){lastRun=P.parse(field.value);profileDraft.gHaunchRun=0}
      else {profileDraft.gHaunchRun=lastRun||P.parse(field.value);field.value=raw(profileDraft.gHaunchRun)}
      validateProfile();return;
    }
    if(!key)return;
    if(key==='gHaunchRun'&&e.type==='change'&&el('full-haunch').checked)return;
    const d=profileDraft;d[key]=input.value;
    if(key==='gHaunchRun'&&P.parse(input.value)>0)lastRun=P.parse(input.value);
    if(d.gSeat==='on'&&['gSeat','gSeatDrop','gSeatH','gD','gBaseT'].includes(key)){
      const byHeight=key==='gSeatH',related=byHeight?'gSeatDrop':'gSeatH';
      const result=P.parse(d.gD)+P.parse(d.gBaseT)-P.parse(d[byHeight?'gSeatH':'gSeatDrop']);
      d[related]=Number.isFinite(result)?raw(result):'';
      el('profile-fields').querySelector('[data-gkey="'+related+'"]').value=d[related];
    }
    if(['gW','gBottom','gBottomShift'].includes(key)){
      const range=P.parse(d.gW)-P.parse(d.gBottom),shift=el('profile-fields').querySelector('[data-gkey="gBottomShift"]');
      if(key==='gBottomShift')d.gBottomPos=range>0?P.parse(input.value)*100/range:P.parse(input.value)===0?0:NaN;
      else if(Number.isFinite(range)){shift.value=raw(Math.max(0,range)*d.gBottomPos/100);d.gBottomShift=shift.value}
    }
    validateProfile();
  }
  el('profile-fields').oninput=changeProfile;el('profile-fields').onchange=changeProfile;
  function focusDim(e){const key=e.target.closest('[data-gfocus]')?.dataset.gfocus;if(!key)return;const input=el('profile-fields').querySelector('[data-gkey="'+key+'"]');input.focus();input.select()}
  el('large-profile').onclick=focusDim;el('large-profile').onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();focusDim(e)}};
  el('gutter-form').onsubmit=e=>{e.preventDefault();const s=validateProfile();if(!s)return;if(change(s))dialog.close();else{el('profile-error').textContent=el('alert').textContent;el('profile-error').hidden=false}};
  document.querySelectorAll('dialog [data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!document.querySelector('dialog[open]')){if(!pop.hidden)closeEdge();else if(ui.mode!=='select'||ui.zoneEdit>=0)mode('select')}});
  return {mode,change,pending,positionEdge,drawProfile:profilePicture,openProfile,openZone,closeEdge,startZone:()=>mode('zoneDraw'),sync(m){zonesList(m);tools()},tools,reset(){closeEdge();ui.mode='select';ui.zoneEdit=-1;ui.draft=[];drag=null},asCustom(){const s=design();if(s.shape!=='custom'){Object.assign(s,C.materialize(s));s.shape='custom';if(!change(s))return}mode('select')}};
}
