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

// Fondo «Binaria»: la estrella azul es el chat y la dorada, la IA.
const BINARIA = `// Conversa: dos estrellas que se hablan. La azul es el chat y la dorada es la IA; la materia va de una a otra y cada mensaje cruza el puente (uMood).
// uFocus.xy es el punto medio, uFocus.z la mitad de la distancia entre las dos y uSize su radio.
vec3 astros(vec2 p,float corte,float t){
  vec2 i=floor(p),f=fract(p)-.5;float h=hash(i);
  vec2 c=.62*(vec2(hash(i+3.1),hash(i+7.7))-.5);float d=length(f-c);
  return mix(uAcc+.3,uLit,hash(i+5.))*step(corte,h)*(.78+.22*sin(t*(.5+h*1.4)+h*40.))*(exp(-d*d*900.)+.10*exp(-d*22.));
}
// Espiral de materia que cae girando hacia la estrella. l: distancia; an: ángulo sin costura.
float giro(vec2 d,float l,float R,float v,float t){
  vec2 e=rot(-2.6*log(l/R+.25)+t*v)*(d/max(l,1e-4));
  float lr=log(l/R+.2);
  float a=noise(e*2.6+vec2(lr*1.6+t*.10,3.)),b=noise(e*6.5+vec2(5.,lr*3.2+t*.20)),c=noise(e*15.+vec2(lr*4.+t*.3,1.));
  return .48*a+.33*b+.19*c;
}
vec3 estrella(vec2 d,float R,vec3 tono,float brillo,float t){
  float l=length(d),q=l/R;
  float dentro=smoothstep(1.02,.98,q);
  float x=max(q-1.,0.);
  vec3 halo=mix(tono,uLit,.5)*exp(-x*9.)*.70+tono*(.36*exp(-x*2.6)+.10*exp(-x*.8));
  if(q>1.02)return halo*brillo;                // fuera del disco no hace falta calcular la superficie
  // Superficie: granos de plasma que hierven, más oscura en el centro para que el logo se lea.
  float z=sqrt(max(1.-q*q,0.));vec2 s=d/R/(1.+.55*z);
  float pl=fbm(s*3.4+vec2(t*.06,-t*.04)+.7*vec2(noise(s*5.+t*.09),noise(s*5.+8.-t*.07)));
  float gr=smoothstep(.34,.72,pl);
  vec3 sup=tono*(.10+.42*gr)*(1.-.55*z)+mix(tono,uLit,.6)*pow(gr,3.)*.42*(1.-.7*z);
  sup+=mix(tono,uLit,.45)*pow(1.-z,3.)*.75;
  return (sup*dentro+halo*(1.-dentro))*brillo;
}
vec3 wall(vec2 uv,vec2 m,float s,float t){
  vec2 o=uv;                                   // las estrellas siguen a la interfaz: su sitio lo da uFocus
  vec2 c=uFocus.xy-m*.2;float H=uFocus.z,R=uSize;
  vec2 A=c-vec2(H,0.),B=c+vec2(H,0.);
  vec2 da=o-A,db=o-B;float la=length(da),lb=length(db);
  vec3 oro=uTint,azul=uAcc;
  float viva=mix(.30,1.,uMood);
  // Fondo: dos nubes de galaxia, fría a un lado y cálida al otro, que se mezclan en medio.
  float lado=smoothstep(-1.6,1.6,(o.x-c.x)/H);
  vec2 g=rot(.35)*(uv-vec2(0.,s*.15)-m*.1);
  vec2 w=vec2(fbm(g*2.+vec2(t*.014,0.)),fbm(g*2.+vec2(4.2,-t*.012)));
  float polvo=smoothstep(.36,.86,fbm(rot(.8)*g*vec2(1.5,2.3)+w*2.6+vec2(-t*.018,0.)));
  vec3 frio=vec3(.015,.075,.26),calido=vec3(.19,.055,.09);
  vec3 col=uBase+mix(frio,calido,lado*.75)*polvo*(.75+.65*viva);
  col+=mix(vec3(.02,.20,.36),vec3(.30,.12,.05),lado)*polvo*smoothstep(.52,.80,w.x)*.55;
  vec2 se=uv-vec2(t*.0022,s*.08);float limpio=1.-.65*polvo;
  col+=astros(se*26.-m*8.,.87,t)*.75*limpio+astros(rot(.7)*se*52.-m*14.,.90,t+9.)*.46*limpio;
  // Discos de materia: giran en sentido contrario y caen hacia cada estrella.
  float xa=max(la/R-1.,0.),xb=max(lb/R-1.,0.);
  float ga=0.,gb=0.;                           // solo donde el disco se ve
  if(xa>0.&&xa<6.)ga=giro(da,la,R,.22,t);
  if(xb>0.&&xb<6.)gb=giro(db,lb,R,-.19,t+30.);
  float ha=smoothstep(.36,.80,ga),hb=smoothstep(.36,.80,gb);
  float da1=exp(-xa*.95)*smoothstep(.0,.25,xa),db1=exp(-xb*.95)*smoothstep(.0,.25,xb);
  col+=mix(azul,vec3(.10,.75,.95),ga)*ha*ha*da1*1.25*viva;
  col+=mix(vec3(.95,.24,.20),oro,gb)*hb*hb*db1*1.15*viva;
  // Puente: dos cauces en ese, uno de ida y otro de vuelta. u va de 0 (azul) a 1 (dorada).
  float u=(o.x-A.x)/(2.*H),uu=clamp(u,0.,1.),arco=sin(3.14159*uu);
  float en=smoothstep(-.02,.10,u)*smoothstep(1.02,.90,u);
  float ciclo=t/mix(11.,5.2,uMood),n=floor(ciclo),f=fract(ciclo);
  for(int i=0;i<2;i++){
    float k=float(i),sg=1.-2.*k;               // 0: el chat habla, 1: la IA contesta
    float av=k<.5?uu:1.-uu;                    // avance en el sentido del cauce
    float eje=sg*R*(.86*arco+.26*sin(uu*6.2832+t*.25)*arco)+R*.16*(noise(vec2(uu*4.-sg*t*.35,k*9.))-.5);
    float y=o.y-c.y-eje,an=R*(.14+.26*arco);
    if(en<=0.||abs(y)>3.*an)continue;
    float hb1=noise(vec2(av*H/R*2.5-t*.9,y/R*6.+k*20.)),hb2=noise(vec2(av*H/R*6.8-t*1.7,y/R*15.+k*7.));
    float hilo=smoothstep(.30,.85,.62*hb1+.38*hb2);
    float cauce=exp(-y*y/(an*an));
    // Del azul al dorado pasando por magenta, para que el cruce no se ensucie.
    vec3 tono=mix(vec3(.08,.50,1.),vec3(.88,.22,.80),smoothstep(.05,.55,uu));tono=mix(tono,vec3(1.,.56,.16),smoothstep(.50,.95,uu));
    col+=tono*cauce*(.14+1.05*hilo)*en*mix(.28,1.,uMood);
    // El mensaje: un pulso que sale, cruza y deja estela. Primero uno, luego el otro contesta.
    float pa=clamp((f-k*.5)*2.35,0.,1.3),dx=av-pa*1.05+.02,on=step(k*.5,f)*step(pa,1.25);
    float cab=exp(-dx*dx*(dx>0.?340.:120.)*H*H/(R*R)),est=exp(min(dx,0.)*9.)*step(dx,0.);
    float fino=exp(-y*y/(an*an*.10));
    float ap=smoothstep(0.,.08,pa)*smoothstep(1.2,.95,pa);
    col+=(mix(tono,uLit,.75)*cab*exp(-y*y/(an*an*.35))*1.7+tono*est*(.55*fino+.45*cauce*hilo))*on*ap*en*mix(.35,1.,uMood);
  }
  // Cada estrella se aviva al recibir el mensaje de la otra.
  float ra=exp(-pow((f-.0)*6.,2.))+exp(-pow((f-.96)*7.,2.)),rb=exp(-pow((f-.46)*6.,2.));
  float ondA=la/R-1.-fract(f+.04)*4.5,ondB=lb/R-1.-fract(f-.44+1.)*4.5;
  col+=azul*exp(-ondA*ondA*14.)*exp(-xa*.8)*.30*uMood*(1.-smoothstep(.6,1.,fract(f+.04)));
  col+=oro*exp(-ondB*ondB*14.)*exp(-xb*.8)*.26*uMood*(1.-smoothstep(.6,1.,fract(f-.44+1.)));
  float ma=smoothstep(1.02,.98,la/R),mb=smoothstep(1.02,.98,lb/R);
  col*=(1.-.96*ma)*(1.-.96*mb);
  col+=estrella(da,R,vec3(.16,.50,1.),viva*(.80+.32*ra*uMood),t);
  col+=estrella(db,R,vec3(1.,.50,.17),viva*(.76+.32*rb*uMood),t+20.);
  return col/(1.+.78*dot(col,vec3(.3,.5,.2)));
}`;

// Las dos estrellas salen detrás de los huecos de la portada que se esté viendo.
function stars() {
  const [a, b] = [...document.querySelectorAll(".view:not(.hidden) .star")].map((el) => el.getBoundingClientRect());
  if (!b?.width) return [0.1, 0.02, 0.52, 0.12];  // sin portada, grandes y detrás de los paneles
  const h = innerHeight, at = (r) => [r.left + r.width / 2, r.top + r.height / 2];
  const [ax, ay] = at(a), [bx] = at(b);
  return [((ax + bx) / 2 - innerWidth / 2) / h, (h / 2 - ay) / h, (bx - ax) / 2 / h, a.width / 2 / h];
}

const wall = startWall(document.getElementById("fondo"), BINARIA, {
  fps: 24, scale: 0.75, focus: stars,
  colors: { base: "#03060f", acc: "#2f6bff", tint: "#ffb14a", lit: "#e2f3ff" },
  mood: () => (document.documentElement.dataset.activa === "1" ? 1 : 0),
});
// En el tema claro el fondo es liso: no gasta nada.
const theme = () => wall.pause(document.documentElement.dataset.theme === "light");
new MutationObserver(theme).observe(document.documentElement, { attributeFilter: ["data-theme"] });
theme();
})();
