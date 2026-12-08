function createPoolOrbit(canvas) {
  const homeYaw=-Math.PI/2+.24,homePitch=.83;
  let mesh=null,model=null,yaw=homeYaw,pitch=homePitch,zoom=1,water=false,roof=false,hatchOpen=false,buffer=null,program=null,gl=null,ctx=null;
  let faces=[],wire=[],surface=[],packed=null,drawCounts=[],queued=false;
  const palettes={mosaic:[[.42,.70,.74],[.60,.79,.80]],graphite:[[.43,.52,.53],[.58,.65,.65]],sand:[[.78,.70,.54],[.87,.80,.65]]};
  function colorFor(k){
    const [main,light]=palettes[model.s.finish]||palettes.mosaic;
    if(['floor','wall','riser','pit','pitSide'].includes(k))return main;
    if(['stair','stairSide'].includes(k))return light;
    if(k==='channel')return [.49,.65,.62];if(k==='cap')return [.80,.82,.75];
    if(k==='lamp')return [1,.90,.57];if(k==='jet')return [.14,.27,.29];if(k==='hatchLid')return [.40,.54,.56];if(k==='metal')return [.88,.95,.93];
    return [.59,.63,.59];
  }
  function shade(t){
    const [a,b,c]=t.p,ab=[b[0]-a[0],a[1]-b[1],a[2]-b[2]],ac=[c[0]-a[0],a[1]-c[1],a[2]-c[2]];
    let nx=ab[1]*ac[2]-ab[2]*ac[1],ny=ab[2]*ac[0]-ab[0]*ac[2],nz=ab[0]*ac[1]-ab[1]*ac[0];
    const l=Math.hypot(nx,ny,nz)||1;nx/=l;ny/=l;nz/=l;
    const n=Math.abs(nz)>.72?2:Math.abs(nx)>.7?0:1;
    const factor=.79+.17*Math.abs(nz)+.12*Math.abs(.8*nx+.35*ny+.4*nz);
    return {col:colorFor(t.k).map(x=>Math.min(1,x*factor)),n,tile:model.s.finish==='mosaic'&&['floor','wall','pit','stair','riser','pitSide','stairSide'].includes(t.k)};
  }
  function initGL(){
    try {gl=canvas.getContext('webgl',{antialias:true,alpha:true,preserveDrawingBuffer:true})}catch{}
    if(!gl){ctx=canvas.getContext('2d');return}
    const vs='attribute vec3 p;attribute vec3 c;attribute vec3 m;uniform vec3 center;uniform vec3 rightV;uniform vec3 upV;uniform vec3 frontV;uniform vec3 factor;uniform float bias;varying vec3 col;varying vec2 tile;varying float textured;void main(){vec3 v=(p-center)*vec3(1.,-1.,-1.);gl_Position=vec4(dot(v,rightV)*factor.x,dot(v,upV)*factor.y,-dot(v,frontV)*factor.z+bias,1.);col=c;tile=m.y>1.5?p.xy:(m.y>.5?p.xz:p.yz);textured=m.x;}';
    const fs='precision mediump float;varying vec3 col;varying vec2 tile;varying float textured;uniform float alpha;void main(){vec2 f=abs(fract(tile/.16+.5)-.5);float grout=(1.-smoothstep(.015,.07,min(f.x,f.y)))*textured*.24;gl_FragColor=vec4(mix(col,vec3(.88,.96,.96),grout),alpha);}';
    const shader=(type,src)=>{const s=gl.createShader(type);gl.shaderSource(s,src);gl.compileShader(s);if(!gl.getShaderParameter(s,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(s));return s};
    program=gl.createProgram();gl.attachShader(program,shader(gl.VERTEX_SHADER,vs));gl.attachShader(program,shader(gl.FRAGMENT_SHADER,fs));gl.linkProgram(program);
    if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error(gl.getProgramInfoLog(program));
    buffer=gl.createBuffer();gl.useProgram(program);gl.bindBuffer(gl.ARRAY_BUFFER,buffer);
    for(const [name,offset] of [['p',0],['c',12],['m',24]]){const loc=gl.getAttribLocation(program,name);gl.enableVertexAttribArray(loc);gl.vertexAttribPointer(loc,3,gl.FLOAT,false,36,offset)}
    gl.enable(gl.DEPTH_TEST);gl.depthFunc(gl.LEQUAL);gl.clearColor(0,0,0,0);
  }
  function place(m,object){
    model=m;mesh=object;faces=mesh.tris.concat(mesh.orbitFaces).filter(t=>t.k!=='joint'&&t.k!=='interface'&&(t.g==='lidOpen'?roof&&hatchOpen:t.g==='lidClosed'?roof&&!hatchOpen:roof||t.g!=='roof')).map(t=>({...t,...shade(t)}));wire=mesh.edges.filter(e=>roof||e.group!=='roof');
    surface=PoolMesh.triangulate(m.pool,()=>-.001);
    const data=[],put=(pt,c,t,n)=>data.push(pt[0],pt[1],pt[2],...c,t?1:0,n,0);
    for(const t of faces)for(const p of t.p)put(p,t.col,t.tile,t.n);
    for(const v of wire)for(const p of v)put(p,[.22,.34,.34],false,0);
    for(const t of surface)for(const p of t)put(p,[.27,.73,.77],false,0);
    packed=new Float32Array(data);drawCounts=[faces.length*3,wire.length*2,surface.length*3];
    if(gl&&program){gl.bindBuffer(gl.ARRAY_BUFFER,buffer);gl.bufferData(gl.ARRAY_BUFFER,packed,gl.STATIC_DRAW)}request();
  }
  function draw(){
    queued=false;if(!model||!canvas.clientWidth||!canvas.clientHeight)return;
    if(!gl&&!ctx){initGL();if(gl&&packed){gl.bindBuffer(gl.ARRAY_BUFFER,buffer);gl.bufferData(gl.ARRAY_BUFFER,packed,gl.STATIC_DRAW)}}
    const w=canvas.clientWidth,h=canvas.clientHeight,ratio=Math.min(window.devicePixelRatio||1,2);
    if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio)}
    const b=PoolGeometry.bounds([...(model.g?model.g.boundary:model.outer),...(model.ext?model.ext.op:[])]);
    const minD=Math.min(model.top,model.fittings.counts.ladder?-.4:0,roof&&hatchOpen&&model.ext?.hatch?model.ext.hatch.depth-model.ext.hatch.width:0),maxD=Math.max(...model.under.map(v=>Math.max(...v.r.flat().map(p=>PoolGeometry.z(v.v,p)))+model.tb),model.ext?model.ext.d+Math.max(model.ext.slab??model.tb,model.ext.sump?model.ext.sump.depth+model.ext.sump.base:0):0,model.g?model.g.depth:0);
    const center=[(b.x0+b.x1)/2,(b.y0+b.y1)/2,(minD+maxD)/2];
    const cy=Math.cos(yaw),sy=Math.sin(yaw),ce=Math.cos(pitch),se=Math.sin(pitch);
    const right=[-sy,cy,0],up=[-cy*se,-sy*se,ce],front=[cy*ce,sy*ce,se];
    const dx=b.x1-b.x0,dy=b.y1-b.y0,dz=maxD-minD;
    const spanX=Math.abs(sy)*dx+Math.abs(cy)*dy,spanY=Math.abs(cy*se)*dx+Math.abs(sy*se)*dy+ce*dz;
    const unit=Math.min((w-40)/spanX,(h-35)/spanY)*zoom,range=Math.hypot(dx,dy,dz)+.1;
    if(gl){
      gl.viewport(0,0,canvas.width,canvas.height);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
      const uniform=(s,v)=>gl.uniform3fv(gl.getUniformLocation(program,s),v);
      uniform('center',center);uniform('rightV',right);uniform('upV',up);uniform('frontV',front);uniform('factor',[2*unit/w,2*unit/h,1/range]);
      const bias=gl.getUniformLocation(program,'bias'),alpha=gl.getUniformLocation(program,'alpha');
      gl.uniform1f(alpha,1);gl.uniform1f(bias,0);gl.drawArrays(gl.TRIANGLES,0,drawCounts[0]);
      gl.uniform1f(bias,-.00015);gl.drawArrays(gl.LINES,drawCounts[0],drawCounts[1]);
      if(water){gl.enable(gl.BLEND);gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);gl.depthMask(false);gl.uniform1f(alpha,.26);gl.drawArrays(gl.TRIANGLES,drawCounts[0]+drawCounts[1],drawCounts[2]);gl.depthMask(true);gl.disable(gl.BLEND)}
    }else{
      ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
      const dot=(a,v)=>a[0]*v[0]+a[1]*v[1]+a[2]*v[2];
      const project=p=>{const v=[p[0]-center[0],center[1]-p[1],center[2]-p[2]];return [w/2+unit*dot(v,right),h/2-unit*dot(v,up),dot(v,front)]};
      const items=faces.map(t=>({p:t.p.map(project),c:'rgb('+t.col.map(x=>Math.round(x*255)).join(',')+')'}));
      if(water)for(const t of surface)items.push({p:t.map(project),c:'rgba(80,185,195,.24)'});
      items.sort((a,b)=>a.p.reduce((v,p)=>v+p[2],0)-b.p.reduce((v,p)=>v+p[2],0));
      for(const t of items){ctx.beginPath();t.p.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));ctx.closePath();ctx.fillStyle=t.c;ctx.fill();ctx.strokeStyle=t.c;ctx.lineWidth=.6;ctx.stroke()}
    }
  }
  function request(){if(!queued){queued=true;requestAnimationFrame(draw)}}
  function reset(){yaw=homeYaw;pitch=homePitch;zoom=1;request()}
  const tilt=p=>Math.max(-Math.PI/2,Math.min(Math.PI/2,p));
  let drag=null;
  canvas.addEventListener('pointerdown',e=>{drag=[e.clientX,e.clientY];canvas.setPointerCapture(e.pointerId)});
  canvas.addEventListener('pointermove',e=>{if(!drag)return;yaw-=(e.clientX-drag[0])*.009;pitch=tilt(pitch+(e.clientY-drag[1])*.007);drag=[e.clientX,e.clientY];request()});
  canvas.addEventListener('lostpointercapture',()=>{drag=null});
  canvas.addEventListener('wheel',e=>{e.preventDefault();zoom=Math.max(.55,Math.min(3,zoom*Math.exp(-e.deltaY*.0015)));request()},{passive:false});
  canvas.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','+','=','-','Home'].includes(e.key))return;e.preventDefault();
    if(e.key==='Home')reset();else if(e.key==='ArrowLeft')yaw-=.12;else if(e.key==='ArrowRight')yaw+=.12;else if(e.key==='ArrowUp')pitch=tilt(pitch+.1);else if(e.key==='ArrowDown')pitch=tilt(pitch-.1);else zoom=Math.max(.55,Math.min(3,zoom*(e.key==='-'?.87:1.15)));request()});
  return {place,request:draw,reset,top(){yaw=-Math.PI/2;pitch=Math.PI/2;zoom=1;request()},bottom(){yaw=-Math.PI/2;pitch=-Math.PI/2;zoom=1;request()},setWater:v=>{water=v;request()},setRoof:v=>{roof=v;if(model)place(model,mesh)},setHatch:v=>{hatchOpen=v;if(model)place(model,mesh)}};
}
