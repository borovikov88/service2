const PoolLinerUI=(()=>{
  const fmt=(n,d=3)=>Number(n).toLocaleString('ru-RU',{maximumFractionDigits:d});
  const direction={horizontal:'горизонтально',vertical:'вертикально'};
  const titles=['Основная плёнка','Противоскользящие накладки'];
  const colors=['#86c7c0','#88adcf','#abc79f','#beadd0','#d3c59c','#9fc6d7'];
  const n=x=>Math.round(x*100)/100;
  const stockLine=s=>fmt(s.linear)+' пог. м · '+fmt(s.area)+' м²';
  function rows(m){
    const c=PoolLiner.of(m);if(!c)return [];
    return [['Основная плёнка по раскрою','пог. м',c.base.linear],['Основная плёнка по раскрою','м²',c.base.area],
      ...(c.grip.pieces.length?[['Противоскользящие накладки по раскрою','пог. м',c.grip.linear],['Противоскользящие накладки по раскрою','м²',c.grip.area]]:[]),
      ['Наружный уголок ПВХ','пог. м',c.angle.total],['Уголок · отрезки по 2 м','шт.',c.angle.sticks],
      ['Плоская крепёжная полоса ПВХ','пог. м',c.strip.total],['Профиль ПВХ всего','пог. м',c.profileLength]];
  }
  function select(key,label,s){
    return '<label class="field">'+label+'<select data-liner="'+key+'">'+Object.entries(PoolState.choices[key]).map(([v,t])=>'<option value="'+v+'"'+(v===s[key]?' selected':'')+'>'+t+'</option>').join('')+'</select></label>';
  }
  function size(key,s){
    return '<label class="field">'+(key==='linerGripLength'?'Длина рулона накладок':'Длина основного рулона')+'<span class="control"><input data-liner="'+key+'" inputmode="decimal" value="'+fmt(s[key])+'"><em>м</em></span></label>';
  }
  function interior(rings,box){
    let best=null,spread=box.y1-box.y0;
    for(const f of [.5,.3,.7,.15,.85,.05,.95]){
      const y=box.y0+spread*f,hits=PoolGeometry.splitPositions(rings,'x',y);
      for(let j=1;j<hits.length;j+=2){
        const width=hits[j]-hits[j-1];
        if(!best||width>best.width)best={x:(hits[j]+hits[j-1])/2,y,width};
      }
    }
    return best||{x:(box.x0+box.x1)/2,y:(box.y0+box.y1)/2,width:0};
  }
  function paint(p,grip){
    const swatches=grip?['#debd8b','#e6cb99','#d5aa86']:colors;
    return swatches[(Number(p.id.slice(1))-1)%swatches.length];
  }
  function diagram(roll,stock,isGrip,scope,viewBox){
    const W=Math.round(stock.width*1000),L=Math.round(stock.length*1000);
    const hatchId='liner-tail-'+scope+'-'+(isGrip?'grip':'base')+'-'+roll.number;
    const full=fmt(stock.length)+' × '+fmt(stock.width)+' м';
    const used=fmt(roll.used/1000)+' м';
    const tail=roll.remaining?fmt(roll.remaining/1000)+' × '+fmt(stock.width)+' м':'0 м';
    const elements=roll.parts.map(p=>{
      const x=p.x,y=p.y,dx=p.length,dy=p.width,b=p.box;
      const shape=p.rings.map(r=>'M'+r.map(([u,v])=>n(x+(u-b.x0)*1000)+','+n(y+(v-b.y0)*1000)).join('L')+'Z').join(' ');
      const center=interior(p.rings,b);
      const fs=Math.min(dy*.50,center.width*1000/(p.id.length+.6),L/77,190);
      const text=fs>Math.min(50,L/175)?'<text x="'+n(x+(center.x-b.x0)*1000)+'" y="'+n(y+(center.y-b.y0)*1000)+'" dominant-baseline="central" text-anchor="middle" font-size="'+n(fs)+'">'+p.id+'</text>':'';
      return '<g><title>'+p.id+' · '+p.surface.name+' · '+dx+' × '+dy+' мм</title>'+(p.nested?'':'<rect x="'+x+'" y="'+y+'" width="'+dx+'" height="'+dy+'" fill="#fff" stroke-dasharray="4 3"/>')+'<path d="'+shape+'" fill="'+paint(p,isGrip)+'" fill-rule="evenodd"/>'+text+'</g>';
    }).join('');
    const spacing=W/14;
    const hatch='<defs><pattern id="'+hatchId+'" width="'+spacing+'" height="'+spacing+'" patternUnits="userSpaceOnUse"><rect width="'+spacing+'" height="'+spacing+'" fill="#e1efdc" stroke="none"/><path d="M0 '+spacing+'L'+spacing+' 0" fill="none" stroke="#548063" stroke-width="1" vector-effect="non-scaling-stroke"/></pattern></defs>';
    const remainder=roll.remaining?'<g class="liner-tail"><title>Остаток полной ширины '+tail+'</title><rect x="'+roll.used+'" y="0" width="'+roll.remaining+'" height="'+W+'" fill="url(#'+hatchId+')"/></g>':'';
    return '<figure class="liner-roll"><figcaption><strong>Рулон '+roll.number+' · '+full+'</strong><span>Использовано '+used+'</span><span class="liner-tail-label">Остаток '+tail+'</span></figcaption><svg role="img" aria-label="Рулон '+roll.number+' · '+full+'. Использовано '+used+'. Остаток '+tail+'" viewBox="'+viewBox+'" preserveAspectRatio="xMinYMid meet">'+hatch+'<rect width="'+L+'" height="'+W+'" fill="#ebece5"/>'+elements+remainder+'</svg></figure>';
  }
  function surfaceMap(pieces,label,edges){
    if(!pieces.length)return '';
    const shapes=pieces.map(p=>p.rings.map(r=>r.map(([a,b])=>{
      const x=p.turned?b:a,y=p.turned?a:b;
      return [x/(p.surface.factor||1),y];
    })));
    const b=PoolGeometry.bounds(shapes.flat()),w=b.x1-b.x0,h=b.y1-b.y0;
    const project=p=>p.map((v,k)=>n((v-(k?b.y0:b.x0))*1000));
    const W=n(w*1000),H=n(h*1000),font=Math.min(190,H*.3,W/46);
    let shapesSvg='';
    for(let i=0;i<pieces.length;i++){
      const p=pieces[i],shape=shapes[i];
      const d=shape.map(r=>'M'+r.map(pt=>project(pt).join(',')).join('L')+'Z').join(' ');
      const pos=interior(shape,PoolGeometry.bounds(shape)),[x,y]=project([pos.x,pos.y]);
      const fs=Math.min(font,pos.width*1000/(p.id.length+.7));
      shapesSvg+='<g><title>'+p.id+' · '+p.surface.name+'</title><path d="'+d+'" fill="'+paint(p,false)+'" fill-opacity=".72" fill-rule="evenodd"/>'+
        (fs>font*.37?'<text x="'+x+'" y="'+y+'" font-size="'+fs+'" dominant-baseline="central" text-anchor="middle">'+p.id+'</text>':'')+'</g>';
    }
    let offsets='';
    if(edges){
      let x=0;
      edges.forEach((e,i)=>{
        offsets+='<path d="M'+n(x*1000)+' 0v'+H+'" stroke-dasharray="3 3"/>';
        if(e.len*1000>font*2.7)offsets+='<text x="'+n((x+e.len/2)*1000)+'" y="'+(-font*.35)+'" font-size="'+font+'" text-anchor="middle">Ст. '+(i+1)+'</text>';
        x+=e.len;
      });
    }
    const pad=edges?font*1.6:10;
    return '<figure class="liner-roll liner-map"><figcaption>'+label+'</figcaption><svg role="img" aria-label="'+label+'" viewBox="-12 '+(-pad)+' '+(W+24)+' '+(H+pad+12)+'">'+shapesSvg+offsets+'</svg></figure>';
  }
  function maps(m,c){
    const floor=c.base.pieces.filter(p=>p.surface.plan),walls=c.base.pieces.filter(p=>p.surface.name==='Стены по периметру');
    return surfaceMap(floor,'Дно и проступи · вид сверху')+surfaceMap(walls,'Стены · развёртка от начала стены 1',m.edges);
  }
  const header='<thead><tr><th>Деталь</th><th>Поверхность</th><th>Длина × ширина, мм</th><th>Рулон</th><th>От начала / от кромки, мм</th></tr></thead>';
  function pieceTable(pieces){
    return '<div class="liner-scroll"><table class="liner-cuts">'+header+'<tbody>'+pieces.map(p=>'<tr><td>'+p.id+'</td><td>'+p.surface.name+'</td><td>'+fmt(p.length)+' × '+fmt(p.width)+'</td><td>'+p.roll+'</td><td>'+fmt(Math.round(p.x))+' / '+fmt(Math.round(p.y))+'</td></tr>').join('')+'</tbody></table></div>';
  }
  function profiles(c){
    const a=c.angle,s=c.strip;
    const lengths=[['Внутренний периметр чаши',a.rim],['Рёбра римской лестницы',a.stair],['Наружные кромки уступов дна',a.levels],['Вертикальные выступающие рёбра',a.vertical]];
    const row=(label,length)=>'<div><dt>'+label+'</dt><dd>'+fmt(length)+' м</dd></div>';
    return '<div class="liner-angle"><h3>Профиль ПВХ</h3><dl>'+lengths.filter(([,v])=>v>.0001).map(([label,v])=>row(label,v)).join('')+
      '<div class="liner-total"><dt>Наружный уголок ПВХ</dt><dd>'+fmt(a.total)+' м · '+a.sticks+' шт. по 2 м</dd></div>'+
      row('Плоская крепёжная полоса ПВХ'+(s.hasSlope?' · верхняя кромка уклона':''),s.total)+
      '<div class="liner-total"><dt>Профиль ПВХ всего</dt><dd>'+fmt(c.profileLength)+' пог. м</dd></div></dl>'+
      (s.hasSlope&&s.total===0?'<p class="liner-method">На открытом участке уклона нет прямой верхней кромки поперёк уклона.</p>':'')+'</div>';
  }
  const materials=c=>[c.base,c.grip].filter(s=>s.pieces.length);
  function profileLegend(c){
    if(!c)return '';
    const item=(kind,label)=>'<span><i class="pvc-key-'+kind+'" aria-hidden="true"></i>'+label+'</span>';
    return item('angle','Наружный уголок · '+fmt(c.angle.total)+' м')+
      (c.strip.hasSlope?item('strip','Полоса по верхней кромке уклона · '+fmt(c.strip.total)+' м'):'')+
      (c.angle.vertical>0?item('vertical','Вертикальное ребро · метка показывает высоту'):'');
  }
  const allowances=m=>'Заход основной плёнки на борт 50 мм. Нахлёст полотен 100 мм. Припуск стыка со дном включён в стеновое полотно.'+(m.g?' Переливной жёлоб учитывается отдельно в ведомости.':'');
  const stairNote='На проступях учтены два слоя. Основная плёнка покрывает проступи, подступенки и боковины. Противоскользящие накладки повторяют открытый контур каждой проступи.';
  function rollViewBox(stocks){
    const length=Math.max(...stocks.map(s=>s.length));
    const width=Math.max(...stocks.map(s=>s.width));
    return '0 0 '+Math.round(length*1000)+' '+Math.round(width*1000);
  }
  function material(s,i,viewBox){
    return '<section class="liner-material"><div class="liner-heading"><h3>'+titles[i]+'</h3><strong>'+stockLine(s)+'</strong></div><p>Чистая поверхность '+fmt(s.net)+' м² · рулон '+fmt(s.width)+' × '+fmt(s.length)+' м · рулонов для раскроя '+s.rolls.length+' · остаток полной ширины '+fmt(s.remaining)+' пог. м</p>'+s.rolls.map(r=>diagram(r,s,i===1,'screen',viewBox)).join('')+'<details><summary>Детали и размеры заготовок · '+s.pieces.length+'</summary>'+pieceTable(s.pieces)+'</details></section>';
  }
  function render(el,m){
    if(el._model===m)return;
    const c=PoolLiner.of(m),s=m.s,stocks=materials(c),viewBox=rollViewBox(stocks);
    const options='<div class="liner-options">'+select('linerWidth','Ширина основной плёнки',s)+size('linerRollLength',s)+select('linerWallMode','Укладка на стенах',s)+'</div>';
    const grip=c.grip.pieces.length?'<div class="liner-options">'+select('linerGripWidth','Ширина накладок',s)+size('linerGripLength',s)+'</div>':'';
    el.innerHTML='<header class="liner-heading"><h2>Раскрой плёнки</h2><span>Чаша и лестница</span></header>'+options+grip+'<p id="liner-error" class="form-error" role="alert" hidden></p><p class="liner-method">Стены · '+direction[c.direction]+'. Высота полотна с припусками '+fmt(c.wallHeight)+' м. '+allowances(m)+'</p>'+(grip?'<p class="liner-method">'+stairNote+'</p>':'')+'<details class="liner-maps"><summary>Расположение полотен на чаше</summary>'+maps(m,c)+'</details>'+profiles(c)+stocks.map((stock,i)=>material(stock,i,viewBox)).join('');
    el._model=m;
  }
  function print(m,safe){
    const c=PoolLiner.of(m);if(!c)return '';
    const intro='<h1>'+safe+' · раскрой плёнки</h1>',sheets=[];
    sheets.push(intro+maps(m,c));
    const stocks=materials(c),viewBox=rollViewBox(stocks);
    for(const [i,s] of stocks.entries()){
      const heading='<h2>'+titles[i]+' · '+stockLine(s)+'</h2>';
      const summary=heading+'<p>Рулон '+fmt(s.width)+' × '+fmt(s.length)+' м. Чистая поверхность '+fmt(s.net)+' м². Стены · '+direction[c.direction]+'. Остаток полной ширины '+fmt(s.remaining)+' пог. м.</p>';
      const compact=s.rolls.length===1&&s.pieces.length<=8;
      for(let j=0;j<s.rolls.length;j+=4){
        sheets.push(intro+summary+s.rolls.slice(j,j+4).map(r=>diagram(r,s,i===1,'print',viewBox)).join('')+(j===0?'<p>'+allowances(m)+'</p>'+(i?'<p>'+stairNote+'</p>':''):'')+(compact?pieceTable(s.pieces):''));
      }
      for(let j=0;!compact&&j<s.pieces.length;j+=22)sheets.push(intro+heading+pieceTable(s.pieces.slice(j,j+22)));
    }
    sheets[sheets.length-1]+=profiles(c);
    return sheets.map(body=>'<div class="sheet liner-sheet">'+body+'</div>').join('');
  }
  return {render,print,rows,profileLegend};
})();
