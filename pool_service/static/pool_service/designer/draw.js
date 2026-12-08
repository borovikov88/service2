const PoolDraw=(()=>{
  const G=PoolGeometry,fmt=(n,d=2)=>Number(n).toLocaleString('ru-RU',{maximumFractionDigits:d});
  const mm=n=>fmt(n*1000,0), f=n=>Math.round(n*100)/100;
  const colors={floor:'#a2c6cb',stair:'#b5d3d5',pit:'#75999f',wall:'#58868c',cap:'#d8dacf',concrete:'#c6cbc1',cut:'#b56740',ink:'#304c50',grid:'#dce4df',blue:'#1d747f'};
  const paths=(rings,p)=>rings.map(r=>r.map((v,i)=>(i?'L':'M')+p(v).map(f).join(' ')).join('')+'Z').join(' ');
  const path=(rings,p,fill,stroke,width=1,extra='')=>'<path d="'+paths(rings,p)+'" fill="'+fill+'" fill-rule="evenodd" stroke="'+stroke+'" stroke-width="'+width+'" stroke-linejoin="round" '+extra+'/>';
  const line=(p,q,stroke=colors.ink,width=1,dash='')=>'<line x1="'+f(p[0])+'" y1="'+f(p[1])+'" x2="'+f(q[0])+'" y2="'+f(q[1])+'" stroke="'+stroke+'" stroke-width="'+width+'" '+(dash?'stroke-dasharray="'+dash+'"':'')+'/>';
  const text=(x,y,s,anchor='middle',extra='')=>'<text x="'+f(x)+'" y="'+f(y)+'" text-anchor="'+anchor+'" '+extra+'>'+s+'</text>';
  const cutBounds=m=>m.ext?G.bounds([...m.pool,...m.ext.op]):m.b;
  const level=d=>'−'+d.toLocaleString('ru-RU',{minimumFractionDigits:3,maximumFractionDigits:3});
  function hdim(a,b,y,edge,label){
    let s=line([a,y],[b,y],'#597773',.8);
    for(const x of [a,b])s+=line([x,edge],[x,y-4],'#839691',.7)+line([x-3,y+3],[x+3,y-3],'#597773',1.15);
    return s+text((a+b)/2,y-6,label);
  }
  function vdim(x,a,b,edge,label){
    let s=line([x,a],[x,b],'#597773',.85);
    for(const y of [a,b])s+=line([edge,y],[x+4,y],'#839691',.7)+line([x-3,y+3],[x+3,y-3],'#597773',1.15);
    return s+text(x+13,(a+b)/2,label,'middle','transform="rotate(-90 '+f(x+13)+' '+f((a+b)/2)+')"');
  }
  function defs(id,s){
    return '<defs><pattern id="'+id+'h" width="7" height="7" patternUnits="userSpaceOnUse"><path d="M-1 1L1 -1M0 7L7 0M6 8L8 6" fill="none" stroke="#718378" opacity=".52" stroke-width=".75"/></pattern><pattern id="'+id+'m" width="'+s+'" height="'+s+'" patternUnits="userSpaceOnUse"><path d="M0 '+s+'V0H'+s+'" fill="none" stroke="#e9f9f8" stroke-opacity=".62" stroke-width=".65"/></pattern></defs>';
  }
  function drawPlan(svg,m,opts,w,h,id){
    const all=[...(m.g?m.g.boundary:m.outer),...(m.ext?m.ext.op:[])],e=G.bounds(all);
    const k=Math.min((w-103)/(e.x1-e.x0),(h-88)/(e.y1-e.y0));
    const lx=(w-(e.x1-e.x0)*k)/2-5-e.x0*k,ty=(h-(e.y1-e.y0)*k)/2+7-e.y0*k;
    const p=v=>[lx+v[0]*k,ty+v[1]*k],b=m.b;
    const cb=cutBounds(m),xCut=cb.x0+(cb.x1-cb.x0)*opts.xCut/100,yCut=cb.y0+(cb.y1-cb.y0)*opts.yCut/100;
    let s=defs(id,Math.max(3,Math.min(11,k*.12)));
    if(m.ext)s+=path(m.ext.op,p,colors.cap,colors.ink,1.2)+path(m.ext.ip,p,'#e1e2d4','#778078',1);
    if(m.g){
      const g=m.g,start=g.prof[0][0],end=g.prof.at(-1)[0];
      s+=path(g.boundary,p,colors.cap,'#75857a',1.3);
      s+=path(G.subtract(g.at(end).r,g.at(start).r),p,m.s.channel==='slot'?'#557473':'#9eafa3','#5b766e',.9);
    }
    if(!m.g)s+=path(m.outer,p,colors.cap,colors.ink,1.3);
    const film=m.s.finish==='graphite'?['#9aa9aa','#b2bfc0','#718789']:m.s.finish==='sand'?['#dac9ae','#e6dac1','#ad9f88']:[colors.floor,colors.stair,colors.pit];
    for(const t of m.inner){
      const fill=t.kind==='stair'?film[1]:t.kind==='pit'?film[2]:t.zone!==undefined?(t.tread?'#b4d0c4':['#bdd8c7','#91b9cd','#c0b9d1','#bfc9a2'][t.zone%4]):film[0];
      s+=path(t.r,p,fill,'#587474',.85);
      if(m.s.finish==='mosaic')s+=path(t.r,p,'url(#'+id+'m)','none');
    }
    s+=path(m.pool,p,'none',colors.ink,1.7);
    if(m.ext?.sump){
      const u=m.ext.sump,xy=p(u.center);
      s+=path(u.ro,p,'#c7cbbd','#5f6e5e',1)+path(u.r,p,'#adc6ba','#3d655f',1.4);
      const mark=Math.min(u.length,u.width)*k*.23;
      s+=line([xy[0]-mark,xy[1]-mark],[xy[0]+mark,xy[1]+mark],'#42685f',1)+line([xy[0]-mark,xy[1]+mark],[xy[0]+mark,xy[1]-mark],'#42685f',1);
    }
    if(m.ext?.hatch){
      const ht=m.ext.hatch,xy=p(ht.center);
      s+=path(ht.r,p,'#f5f9ef','#245d60',1.8,'stroke-dasharray="4 2"')+text(xy[0],xy[1]+3,'Люк');
    }
    const lo=p([e.x0,e.y0]),hi=p([e.x1,e.y1]),left=p([b.x0,b.y0]),right=p([b.x1,b.y1]);
    s+=hdim(left[0],right[0],lo[1]-19,lo[1]-2,mm(b.x1-b.x0));
    s+=vdim(hi[0]+22,left[1],right[1],hi[0]+3,mm(b.y1-b.y0));
    const py=p([0,yCut])[1],px=p([xCut,0])[0];
    s+=line([lo[0]-10,py],[hi[0]+7,py],colors.cut,1,'7 3 2 3')+text(lo[0]-17,py+4,'А')+text(hi[0]+12,py+4,'А');
    s+=line([px,lo[1]-8],[px,hi[1]+8],colors.cut,1,'7 3 2 3')+text(px+6,lo[1]-7,'Б','start')+text(px,hi[1]+22,'Б');
    if(m.s.floor!=='flat'&&w>440){
      const L=b.x1-b.x0,split=m.s.floor==='levels'?m.s.split:L/2;
      for(const x of [b.x0+split*.5,b.x0+split+(L-split)*.53]){
        for(const v of [.75,.31,.62,.43]){
          const pos=[x,b.y0+(b.y1-b.y0)*v],zone=m.inner.find(t=>t.kind==='floor'&&G.inside(pos,t.r));
          if(!zone||Math.abs(pos[1]-yCut)*k<12||m.jetPoints.some(j=>Math.hypot(j.p[0]-pos[0],j.p[1]-pos[1])*k<17))continue;
          const [sx,sy]=p(pos);s+=line([sx-3,sy],[sx+3,sy],colors.ink)+line([sx,sy-3],[sx,sy+3],colors.ink)+text(sx+5,sy-4,level(G.z(zone.v,pos)),'start');break;
        }
      }
    }
    svg.innerHTML=s;
    const map={project:p,k,w,h,unproject:(x,y)=>[(x-lx)/k,(y-ty)/k]};
    PoolPlan.overlay(svg,m,map,opts);PoolEquipmentPlan.draw(svg,m,map,opts);return map;
  }
  function drawSection(svg,m,mesh,axis,opts,w,h,id) {
    const along=axis==='x',b=cutBounds(m),coord=along?b.y0+(b.y1-b.y0)*opts.yCut/100:b.x0+(b.x1-b.x0)*opts.xCut/100;
    const seg=PoolMesh.slice(mesh,axis,coord+.00000007);
    if(!seg.length){svg.innerHTML=text(w/2,h/2,'Линия разреза проходит вне чаши');return}
    const xx=seg.flatMap(l=>[l.a[0],l.b[0]]),dd=seg.flatMap(l=>[l.a[1],l.b[1]]);
    const min=Math.min(...xx),max=Math.max(...xx),top=Math.min(0,...dd),deep=Math.max(...dd);
    const scale=Math.min((w-115)/Math.max(.05,max-min),(h-98)/Math.max(.1,deep-top));
    const ox=(w-(max-min)*scale)/2-min*scale-4,oy=(h-(deep-top)*scale)/2-top*scale+6,p=([x,d])=>[ox+x*scale,oy+d*scale];
    let s=defs(id,6);
    const concrete=PoolMesh.sectionConcrete(seg);
    for(const r of concrete)s+=path(r,p,'#d0d5c9','none')+path(r,p,'url(#'+id+'h)','none');
    const hits=G.splitPositions(m.pool,axis,coord);
    for(let i=0;i+1<hits.length;i+=2){
      const from=hits[i],to=hits[i+1];
      const inner=seg.filter(v=>v.g==='shell'&&['floor','pit','stair'].includes(v.k));
      for(const v of inner){const a=Math.min(v.a[0],v.b[0]),b=Math.max(v.a[0],v.b[0]);if(a<from-1e-4||b>to+1e-4||b-a<1e-8)continue;
        s+=path([[v.a,v.b,[v.b[0],0],[v.a[0],0]]],p,'#d7e9e9','none')}
      s+=line(p([from,0]),p([to,0]),colors.blue,1.25,'6 4');
    }
    for(const r of concrete)s+=path(r,p,'none',colors.ink,1.05,'class="concrete-outline"');
    for(const v of seg)if(['hardware','lidClosed'].includes(v.g)||v.k==='metal')s+=line(p(v.a),p(v.b),colors.ink,1.05);
    for(const zone of m.zones.filter(z=>z.construction==='fill')){
      for(const support of m.structure){
        const xs=G.splitPositions(G.intersect(support.r,zone.r),axis,coord+.00000007);
        for(let i=0;i+1<xs.length;i+=2){
          const pt=u=>[u,G.z(support.v,along?[u,coord]:[coord,u])];
          s+=line(p(pt(xs[i])),p(pt(xs[i+1])),'#987456',1,'4 3');
        }
      }
    }
    const sump=m.ext?.sump;
    if(sump){
      const cut=G.splitPositions(sump.r,axis,coord+.00000007);
      if(cut.length>=2){
        const left=p([cut[0],m.ext.d]),bottom=p([cut[0],m.ext.d+sump.depth]),right=p([cut[1],m.ext.d]);
        if(bottom[1]-left[1]>18)s+=vdim(left[0]-17,left[1],bottom[1],left[0]-1,mm(sump.depth));
        if(right[0]-left[0]>28)s+=hdim(left[0],right[0],left[1]-13,left[1],mm(cut[1]-cut[0]));
      }
    }
    if(hits.length>1)s+=hdim(p([hits[0],0])[0],p([hits.at(-1),0])[0],p([0,top])[1]-22,p([0,top])[1]-3,mm(hits.at(-1)-hits[0]));
    const right=p([max,0])[0];s+=vdim(right+15,p([0,top])[1],p([0,deep])[1],right+2,mm(deep-top));
    s+=text(p([min,0])[0],p([0,0])[1]-5,'0,000','end');
    if(hits.length>1){
      const positions=[],placed=[];
      for(const patch of m.inner.filter(t=>t.kind==='floor')){
        const xs=G.splitPositions(patch.r,axis,coord+.00000007);
        for(let i=0;i<xs.length-1;i+=2){
          const a=xs[i],b=xs[i+1],width=(b-a)*scale;
          if(width<14)continue;
          const spots=along&&Math.abs(patch.v.b)>.00001&&width>125?[.18,.82]:[.5];
          for(const f of spots){
            const u=a+(b-a)*f,d=G.z(patch.v,along?[u,coord]:[coord,u]);
            positions.push({at:p([u,d]),d,width,plateau:!patch.tread});
          }
        }
      }
      positions.sort((a,b)=>Number(b.plateau)-Number(a.plateau)||b.width-a.width);
      for(const pos of positions){
        const a=pos.at;if(placed.some(b=>Math.abs(a[0]-b[0])<50&&Math.abs(a[1]-b[1])<17))continue;
        placed.push(a);s+=line([a[0]-4,a[1]-4],a,'#507775')+text(a[0],a[1]-7,level(pos.d));
      }
    }
    svg.innerHTML=s;
  }
  function render(svg,m,mesh,view,opts,{w,h}={}){
    w=w||Math.max(285,Math.round(svg.getBoundingClientRect().width));h=h||Math.max(265,Math.min(505,Math.round(w*.59)));
    svg.setAttribute('viewBox','0 0 '+w+' '+h);svg.style.height=h+'px';
    const id=svg.id.replace(/[^a-z0-9]/gi,'')+'-';
    return view==='plan'?drawPlan(svg,m,opts,w,h,id):drawSection(svg,m,mesh,view,opts,w,h,id);
  }
  function profile(svg,g) {
    if(!g){svg.replaceChildren();return}
    const w=260,h=100,k=Math.min(170/(g.extent+g.wall),62/(g.depth+.045)),left=(w-(g.extent+g.wall)*k)/2+g.wall*k,top=21;
    const p=([u,d])=>[left+u*k,top+d*k];
    const r=g.profileOutline;
    svg.setAttribute('viewBox','0 0 260 100');
    svg.innerHTML=path([r],p,'#d4d8c9','#415d58',1.2)+line(p([g.near,0]),p([g.near+g.w,0]),colors.blue,1,'4 3')+hdim(left+g.near*k,left+(g.near+g.w)*k,top-5,top,mm(g.w))+vdim(left+g.extent*k+8,top,top+g.h*k,left+g.extent*k,mm(g.h));
  }
  return {render,profile,fmt,mm,cutBounds};
})();
