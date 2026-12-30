"use strict";
(() => {
/**
 * IU-Wall · motor de fondos animados (un triángulo, un shader, cero librerías).
 * El fondo se escribe aparte, en un .frag que define:
 *     vec3 wall(vec2 uv, vec2 m, float s, float t)
 *   uv  centro 0,0 · alto de -.5 a .5 · ancho según la pantalla
 *   m   ratón suavizado, ya pequeño (±.03)
 *   s   pantallas de alto bajadas (para que cada capa se mueva a su ritmo)
 *   t   segundos
 *   uFocus centro (x,y) y radio (z) de lo importante de la página, en unidades de uv; lo da opts.focus()
 *   uSize cuarto dato opcional de opts.focus(): tamaño de la pieza, si no basta con el radio
 *   uMood 0..1, estado del producto (por ejemplo, en directo); lo da opts.mood() y entra poco a poco
 *   fx(x) posición horizontal que se encoge en pantallas estrechas: sin ella, la luz se sale del móvil
 * El motor pone los colores (uBase, uAcc, uLit, uTint), el ruido, la viñeta y el tramado contra las bandas.
 *
 * Uso:  const wall = startWall(canvas, FRAG, { fps: 30, colors: {...} });  wall.stop();
 */
const VERT = 'attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}';

const HEAD = `#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 uRes;uniform float uTime;uniform vec2 uMouse;uniform float uScroll;uniform vec3 uFocus;uniform float uSize;uniform float uMood;
uniform vec3 uBase;uniform vec3 uAcc;uniform vec3 uLit;uniform vec3 uTint;
float hash(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float noise(vec2 p){vec2 i=floor(p),f=fract(p);vec2 u=f*f*(3.-2.*f);
  return mix(mix(hash(i),hash(i+vec2(1.,0.)),u.x),mix(hash(i+vec2(0.,1.)),hash(i+vec2(1.,1.)),u.x),u.y);}
float fbm(vec2 p){float v=0.,a=.5;for(int i=0;i<5;i++){v+=a*noise(p);p*=2.02;a*=.5;}return v;}
float fx(float x){return x*min(1.,uRes.x/uRes.y/1.5);}
mat2 rot(float a){float c=cos(a),s=sin(a);return mat2(c,-s,s,c);}
`;

const TAIL = `
void main(){
  vec2 uv=(gl_FragCoord.xy-.5*uRes)/uRes.y;
  vec3 col=wall(uv,(uMouse-.5)*.06,uScroll,uTime);
  col*=1.-.32*dot(uv*.85,uv*.85);
  col+=(hash(gl_FragCoord.xy*.37+fract(uTime)*7.)-.5)/255.*1.5;
  gl_FragColor=vec4(max(col,0.),1.);
}`;

/** Paleta de la casa. Cada producto cambia uTint (y, si su marca es rosa, uAcc). */
const COLORS = { base: '#08070d', acc: '#6236ff', lit: '#dcd6f8', tint: '#6236ff' };

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

function startWall(canvas, frag, { fps = 30, scale = 0.6, colors = {}, time = null, focus = null, mood = null, scroller = null } = {}) {
  const none = { stop() {}, pause() {}, kick() {} };
  const gl = canvas.getContext('webgl', { antialias: false, alpha: false, powerPreference: 'low-power' });
  const fail = (why) => {
    canvas.dataset.fallback = 'true'; // el CSS enseña el degradado fijo
    if (why) console.error('[iu-wall]', why);
    return none;
  };
  if (!gl || gl.isContextLost()) return fail();
  delete canvas.dataset.fallback;

  const prog = gl.createProgram();
  for (const [type, src] of [
    [gl.VERTEX_SHADER, VERT],
    [gl.FRAGMENT_SHADER, HEAD + frag + TAIL],
  ]) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) return fail(gl.getShaderInfoLog(sh));
    gl.attachShader(prog, sh);
  }
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return fail(gl.getProgramInfoLog(prog));
  gl.useProgram(prog);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, 'p');
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  const u = (n) => gl.getUniformLocation(prog, n);
  const [uRes, uTime, uMouse, uScroll, uFocus, uSize, uMood] = ['uRes', 'uTime', 'uMouse', 'uScroll', 'uFocus', 'uSize', 'uMood'].map(u);
  const pal = { ...COLORS, ...colors };
  gl.uniform3fv(u('uBase'), rgb(pal.base));
  gl.uniform3fv(u('uAcc'), rgb(pal.acc));
  gl.uniform3fv(u('uLit'), rgb(pal.lit));
  gl.uniform3fv(u('uTint'), rgb(pal.tint));

  const still = time !== null || matchMedia('(prefers-reduced-motion: reduce)').matches;
  const density = Math.min(devicePixelRatio || 1, 1.5) * scale;
  // En las apps de escritorio baja un panel, no la ventana: opts.scroller() lo devuelve.
  const scrolled = () => (scroller ? (scroller()?.scrollTop ?? 0) : scrollY) / Math.max(1, innerHeight);
  const mouse = { x: 0.5, y: 0.5, tx: 0.5, ty: 0.5 };
  let scroll = scrolled();
  let feel = mood?.() ?? 0;
  let raf = 0;
  let last = 0;
  let visible = true;
  let paused = false;
  const t0 = performance.now() - 40_000 - 40_000 * Math.random();

  const paint = (seconds) => {
    const w = Math.max(1, Math.floor(canvas.clientWidth * density));
    const h = Math.max(1, Math.floor(canvas.clientHeight * density));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
      gl.viewport(0, 0, w, h);
    }
    gl.uniform2f(uRes, w, h);
    gl.uniform1f(uTime, seconds);
    gl.uniform2f(uMouse, mouse.x, mouse.y);
    gl.uniform1f(uScroll, scroll);
    gl.uniform1f(uMood, feel);
    // Sin elemento que seguir, un sitio razonable: a la derecha y encogido en el móvil.
    const [fx, fy, reach, size = reach * 0.36] = focus?.() ?? [0.32 * Math.min(1, w / h / 1.5), 0.08, 0.34];
    gl.uniform3f(uFocus, fx, fy, reach);
    gl.uniform1f(uSize, size);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  const frame = (now) => {
    raf = 0;
    if (!visible || paused || document.hidden || gl.isContextLost()) return;
    const target = scrolled();
    // Mientras se baja va a 60: a 30 el fondo daría tirones junto al contenido.
    const moving = Math.abs(target - scroll) > 0.002;
    if (still || now - last >= 1000 / (moving ? Math.max(fps, 60) : fps) - 1) {
      last = now;
      mouse.x += (mouse.tx - mouse.x) * 0.04;
      feel += ((mood?.() ?? 0) - feel) * (still ? 1 : 0.03);
      mouse.y += (mouse.ty - mouse.y) * 0.04;
      scroll = moving && !still ? scroll + (target - scroll) * 0.14 : target;
      paint(time ?? (now - t0) / 1000);
      canvas.dataset.ready = 'true';
    }
    if (!still) raf = requestAnimationFrame(frame);
  };
  const kick = () => {
    if (!raf) raf = requestAnimationFrame(frame);
  };
  const io = new IntersectionObserver(([e]) => {
    visible = !!e?.isIntersecting;
    if (visible) kick();
  });
  io.observe(canvas);
  const off = new AbortController();
  const on = (target, name, fn) => target.addEventListener(name, fn, { passive: true, signal: off.signal });
  on(document, 'visibilitychange', () => !document.hidden && kick());
  on(window, 'resize', kick);
  if (!still) {
    on(window, 'pointermove', (e) => {
      mouse.tx = e.clientX / innerWidth;
      mouse.ty = 1 - e.clientY / innerHeight;
    });
  }
  // Si la GPU se reinicia, queda el fondo fijo en vez de un lienzo negro.
  canvas.addEventListener('webglcontextlost', () => fail(), { signal: off.signal });
  kick();

  return {
    /** Congela el fondo (ventana sin foco, juego delante). El último fotograma se queda puesto. */
    pause(on) {
      paused = on;
      if (!on) kick();
    },
    /** Un fotograma suelto: para un fondo quieto cuando cambia el estado. */
    kick,
    stop() {
      cancelAnimationFrame(raf);
      io.disconnect();
      off.abort();
      // No se destruye el contexto: React (StrictMode) monta dos veces sobre el mismo lienzo.
    },
  };
}

// Fondo «Medusa»: la IA es una criatura de luz; lo que oye sube azul por sus hilos y lo que dice baja dorado.
const MEDUSA = `// Conversa: la IA es una medusa de luz que nada entre estrellas. Lo que oye sube azul por sus hilos y lo que dice baja dorado hasta tu cuenta. uMood la despierta.
// uFocus.xy es la campana, uFocus.z su radio y uSize el ángulo (radianes) hacia el que nada.
vec3 astros(vec2 p,float corte,float t){
  vec2 i=floor(p),f=fract(p)-.5;float h=hash(i);
  vec2 c=.62*(vec2(hash(i+3.1),hash(i+7.7))-.5);float d=length(f-c);
  return mix(uAcc+.2,uLit,hash(i+5.))*step(corte,h)*(.78+.22*sin(t*(.5+h*1.4)+h*40.))*(exp(-d*d*900.)+.10*exp(-d*22.));
}
// Latido: contrae deprisa y se abre despacio, como una medusa de verdad.
float latido(float t){float f=fract(t);return smoothstep(0.,.28,f)*(1.-smoothstep(.28,1.,f));}
// Medio ancho de la campana a la altura y (0 es el ecuador, h la punta).
float ancho(float y,float w,float h,float k){
  return y>0.?w*pow(max(1.-pow(y/h,2.3),0.),.5):w*(1.+.10*y-(.35+1.2*k)*y*y)*(1.-.55*smoothstep(-.17,-.50,y)*smoothstep(-.17,-.50,y));
}
// Hermana lejana: solo silueta y cuatro hilos.
vec3 lejana(vec2 p,float t){
  float k=latido(t*.20),w=1.-.16*k,h=.80+.12*k,e=abs(p.x)/max(ancho(p.y,w,h,k),.02);
  float in1=smoothstep(1.06,.90,e)*smoothstep(-.34,-.26,p.y)*step(p.y,h);
  vec3 c=uAcc*in1*(.22+.65*pow(min(e,1.),5.)+.35*smoothstep(.2,.8,p.y));
  float v=-.28-p.y;
  if(v>0.)for(int i=0;i<4;i++){float n=float(i),x=(n-1.5)*.42*w+.16*sin(v*1.8-t*1.1+n)*v;float d=(p.x-x)/.05;c+=uAcc*.35*exp(-d*d)*exp(-v*.9);}
  return c;
}
vec3 wall(vec2 uv,vec2 m,float s,float t){
  float viva=mix(.38,1.,uMood),R=uFocus.z;
  float ritmo=t*mix(.17,.30,uMood),k=latido(ritmo);
  // El agua: abismo turquesa con corrientes; más claro alrededor de ella.
  vec2 g=uv-vec2(0.,s*.12)-m*.1;
  vec2 w1=vec2(fbm(g*1.8+vec2(t*.020,0.)),fbm(g*1.8+vec2(5.2,-t*.016)));
  float agua=smoothstep(.34,.84,fbm(g*vec2(1.4,2.2)+w1*2.4+vec2(-t*.022,t*.01)));
  vec3 col=uBase+vec3(.004,.105,.165)*agua*(.75+.75*viva)+vec3(.075,.035,.24)*smoothstep(.46,.78,w1.x)*(.5+.6*agua);
  col+=vec3(.0,.24,.21)*agua*agua*smoothstep(.48,.76,w1.y)*.85;
  float limpio=1.-.55*agua;vec2 se=g+vec2(-t*.004,t*.003);
  col+=astros(se*25.-m*8.,.87,t)*.70*limpio+astros(rot(.7)*se*50.-m*14.,.90,t+9.)*.42*limpio;
  // Sistema de la medusa: +y hacia donde nada.
  vec2 eje=vec2(cos(uSize+.06*sin(t*.31)),sin(uSize+.06*sin(t*.31)));
  float avance=.10*latido(ritmo-.10)+.05*sin(t*.23);
  vec2 d=(uv-uFocus.xy-vec2(0.,s*.9)+m*.35)/R-eje*avance;
  vec2 p=vec2(dot(d,vec2(eje.y,-eje.x)),dot(d,eje));
  // Hermanas al fondo, desenfocadas.
  vec2 l1=(uv-uFocus.xy-vec2(-2.9,1.05)*R-vec2(.10*sin(t*.07),.05*sin(t*.11)))/(R*.30),l2=(uv-uFocus.xy-vec2(-4.6,.35)*R-vec2(.12*sin(t*.05+2.),.06*sin(t*.09)))/(R*.20);
  if(dot(l1,l1)<16.)col+=lejana(rot(-.5)*l1,t+2.)*.62*viva;
  if(dot(l2,l2)<16.)col+=lejana(rot(-.8)*l2,t+5.)*.46*viva;
  float lr=length(p);
  col+=uAcc*(.20*exp(-lr*1.15)+.05*exp(-lr*.4))*viva*(.8+.5*k);
  float w=1.02-.20*k,h=.92+.16*k,labio=-.36+.045*cos(p.x*17.)*(1.-k*.5)+.10*p.x*p.x;
  float v=labio-p.y;                           // cuánto cuelga por debajo del borde
  // Brazos: cintas rizadas que salen del centro.
  float hondo=max(-.10-p.y,0.);
  if(hondo>0.&&hondo<4.6&&abs(p.x)<2.2){
    for(int i=0;i<4;i++){
      float n=float(i),fz=n-1.5;
      float onda=sin(hondo*1.9-t*1.25+n*1.7)*.15+sin(hondo*4.1-t*1.9+n*2.9)*.05;
      float x=fz*(.15+.05*hondo)+onda*min(hondo,2.2);
      float riza=noise(vec2(hondo*5.5-t*.75,n*7.+p.x*2.)),an=(.050+.20*riza)*(1.-hondo/5.2)*smoothstep(0.,.5,hondo+.15);
      float q=abs(p.x-x)/max(an,.004);
      float cinta=smoothstep(1.15,.75,q),canto=exp(-pow((q-.92)*4.5,2.));
      float cae=exp(-hondo*.50);
      col=mix(col,col*.55,cinta*.5*cae);
      col+=mix(vec3(1.,.40,.30),vec3(.42,.34,1.),smoothstep(.3,3.2,hondo))*(cinta*(.16+.44*riza)+canto*.50)*cae*viva;
    }
  }
  // Hilos largos: por ellos viajan los mensajes.
  if(v>-.12&&v<7.&&abs(p.x)<3.){
    float vv=max(v,0.);
    for(int i=0;i<9;i++){
      float n=float(i),fz=(n-4.)/4.,hh=hash(vec2(n,4.));
      float lar=4.2+2.6*hh;
      if(vv>lar)continue;
      float fuera=1.-.30*k*exp(-vv*.8);
      float x=fz*.90*w*fuera*(1.+.10*vv)+min(vv,3.)*(.11*sin(vv*1.35-t*(.95+.3*hh)+n*2.1)+.045*sin(vv*3.1-t*1.7+n));
      float a=abs(p.x-x),fin=1.-vv/lar;
      float hilo=exp(-a*a/(.00022+.0002*fin))*.62+exp(-a*16.)*.085;
      col+=mix(uAcc,vec3(.16,.42,1.),smoothstep(.0,3.6,vv))*hilo*fin*smoothstep(-.12,.02,v)*viva*(.7+.5*hh);
      // Oye (azul, sube) y contesta (dorado, baja).
      float baja=step(.5,fract(n*.5+.25)),f=fract(t*mix(.05,.13,uMood)+hh*3.7);
      float pos=(baja>.5?f:1.-f)*lar*1.05,dv=vv-pos;
      float cola=baja>.5?-dv:dv;
      float luz=exp(-dv*dv*90.)*exp(-a*a*320.)*1.5+exp(-max(cola,0.)*2.6)*step(0.,cola)*exp(-a*a*1500.)*.85;
      vec3 tono=baja>.5?uTint:vec3(.30,.66,1.);
      col+=mix(tono,uLit,.30*exp(-dv*dv*200.))*luz*smoothstep(0.,.10,f)*smoothstep(1.,.88,f)*mix(.15,1.,uMood);
    }
  }
  // Campana.
  if(p.y>-.62&&p.y<1.25&&abs(p.x)<1.25){
    float W=max(ancho(p.y,w,h,k),.001),e=abs(p.x)/W,px=.014;
    float cuerpo=smoothstep(1.+px/max(W,.12),1.-px/max(W,.12),e)*smoothstep(-.02,.012,p.y-labio)*step(p.y,h);
    float th=asin(clamp(p.x/W,-1.,1.)),alto=clamp((p.y+.36)/(h+.36),0.,1.);
    float grosor=pow(min(e,1.),4.);
    // Costillas que nacen en la punta y puntos de luz sobre ellas.
    float co=abs(sin(th*7.)),cost=exp(-co*co*16.)*smoothstep(.98,.55,alto)*(1.-.5*grosor);
    float ptos=exp(-pow(abs(fract(alto*9.-t*.22)-.5)*5.,2.))*cost;
    float piel=noise(vec2(th*5.,alto*7.-t*.12))*.6+.4*noise(vec2(th*15.,alto*19.+t*.1));
    vec3 cu=mix(vec3(.03,.24,.62),uAcc,.35+.65*alto)*(.15+.18*piel+.72*grosor+.26*cost);
    cu+=mix(uAcc,uLit,.55)*(.46*ptos+.55*pow(grosor,2.6)+.26*smoothstep(.72,1.,alto));
    cu+=vec3(.30,.20,.85)*smoothstep(.5,.0,alto)*.30*(.5+piel);
    // Borde de encaje.
    float bo=p.y-labio;cu+=mix(uAcc,uLit,.6)*(exp(-bo*26.)*.75+exp(-pow((bo-.10)*22.,2.))*.22);
    // El cerebro: pliegues dorados que se encienden al pensar.
    vec2 b=vec2(p.x/(.50*w),(p.y-.24-.05*k)/(.36+.04*k));float rb=length(b)+.10*(noise(b*3.+3.)-.5);
    float pl=noise(b*2.2+vec2(t*.05,1.));
    vec2 bm=vec2(abs(b.x)*1.05+.06*b.x,b.y);float n1=noise(b*2.1+vec2(3.,t*.04));
    float an1=atan(bm.y+.15,bm.x+.10),su=sin(length(bm+vec2(.10,.15))*15.+2.4*sin(an1*4.+n1*5.)+pl*3.);
    float surco=smoothstep(-.95,.35,su);
    float masa=smoothstep(1.02,.86,rb);
    float raya=exp(-b.x*b.x*170.)*.75;         // los dos hemisferios
    float piensa=.62+.38*noise(b*1.7+vec2(-t*.55,t*.35))+.45*k;
    vec3 ce=mix(vec3(.86,.34,.20),uTint,surco)*(.50+.52*surco)*(1.-raya)*piensa*(1.-.55*rb*rb);
    ce+=uLit*.16*surco*exp(-dot(b-vec2(-.25,.45),b-vec2(-.25,.45))*5.);
    cu=mix(cu,ce*mix(.35,1.05,uMood)+cu*.28,masa);
    cu+=uTint*.34*exp(-max(rb-.9,0.)*4.2)*(1.-masa)*mix(.2,1.,uMood)*(.7+.6*k);
    // Brillo húmedo arriba, del lado de la luz.
    vec2 br=rot(.5)*(p-vec2(-.42,.52));cu+=uLit*.20*exp(-br.x*br.x*18.-br.y*br.y*150.);
    col=mix(col,col*.14+cu*viva,cuerpo);
  }
  // Plancton que pasa por delante.
  col+=astros((g+vec2(t*.016,-t*.022))*9.-m*30.,.90,t)*.34*vec3(.5,1.,.95)*viva;
  return col/(1.+.70*dot(col,vec3(.3,.5,.2)));
}`;

// Nada en el hueco que le deja la portada que se esté viendo, con los hilos hacia la cuenta.
function bell() {
  const w = innerWidth, h = innerHeight, narrow = w < 760;
  const r = document.querySelector(".view:not(.hidden) .bell")?.getBoundingClientRect();
  if (!r?.width) return [w / h / 2 - (narrow ? 0.12 : 0.34), 0.1, narrow ? 0.13 : 0.24, 0.8];  // sin portada, detrás de los paneles
  return [(r.left + r.width / 2 - w / 2) / h, (h / 2 - r.top - r.height / 2) / h, r.width / 2 / h, narrow ? 0.85 : 0.42];
}

const wall = startWall(document.getElementById("fondo"), MEDUSA, {
  fps: 30, scale: 0.8, focus: bell,
  colors: { base: "#020a10", acc: "#18b9c4", tint: "#ffae4d", lit: "#dcfff6" },
  mood: () => (document.documentElement.dataset.activa === "1" ? 1 : 0),
});
// En el tema claro el fondo es liso: no gasta nada.
const theme = () => wall.pause(document.documentElement.dataset.theme === "light");
new MutationObserver(theme).observe(document.documentElement, { attributeFilter: ["data-theme"] });
theme();
})();
