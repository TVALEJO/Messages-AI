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
uniform vec2 uRes;uniform float uTime;uniform vec2 uMouse;uniform float uScroll;uniform vec3 uFocus;uniform float uMood;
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
  const [uRes, uTime, uMouse, uScroll, uFocus, uMood] = ['uRes', 'uTime', 'uMouse', 'uScroll', 'uFocus', 'uMood'].map(u);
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
    gl.uniform3f(uFocus, ...(focus?.() ?? [0.32 * Math.min(1, w / h / 1.5), 0.08, 0.34]));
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

// Fondo «Damasco»: dos voces que se entrelazan sin mezclarse. Cada pocos segundos una voz recorre
// el metal y lo enciende; más a menudo cuando alguna cuenta está activa.
const DAMASCO = `float fold(vec2 q,vec2 b){return noise(q*1.1+b*1.5+3.)+.40*noise(q*2.4+b*1.3+9.);}
vec3 wall(vec2 uv,vec2 m,float s,float t){
  float T=t*(.4+.8*uMood);
  vec2 o=uv-m*.5-vec2(0.,s*.14),p=rot(-.42)*o,q=p*vec2(1.,1.75)+vec2(T*.022,0.);
  // La voz: una onda que nace arriba a la derecha y cruza todo.
  float c=t/mix(13.,7.5,uMood),n=floor(c),a=fract(c)*2.6;
  vec2 S=vec2(fx(.62+.25*(hash(vec2(n,1.))-.5)),.30-.5*hash(vec2(n,4.)));
  float D=length(o-S)+.10*(noise(o*3.+n)-.5),x=D-a;
  float wave=exp(-x*x*(x>0.?260.:9.))*exp(-a*.75)*smoothstep(0.,.12,a);
  vec2 f1=vec2(noise(q*1.2+vec2(0.,T*.05)),noise(q*1.2+vec2(5.2,1.3)-T*.04));
  vec2 b=vec2(noise(q*1.9+f1*1.9+vec2(T*.03,7.)),noise(q*1.9+f1*1.9+vec2(2.8,-T*.035)));
  float e=.012,h=fold(q,b);
  vec2 g=vec2(fold(q+vec2(e,0.),b)-h,fold(q+vec2(0.,e),b)-h)/e;
  g+=(b-.5)*.9;                                               // los nudos también inclinan el metal
  float k=h*10.5+b.x*2.2+T*.07,id=floor(k),f=fract(k),r=hash(vec2(id,2.)),voice=mod(id,2.);
  float w=.52+.30*r,y=f/w,aw=.035;
  float band=smoothstep(0.,aw,f)*smoothstep(w+aw,w-.02,f);
  // Cada veta es un cordón redondo: canto claro, lomo y sombra.
  float dome=sqrt(max(1.-(2.*y-1.)*(2.*y-1.),0.));
  vec3 N=normalize(vec3(normalize(g+1e-4)*(2.*y-1.)*.95,.35+dome));
  vec3 L=normalize(vec3(.55+.25*sin(t*.11),.75,.62));
  float dif=max(dot(N,L),0.),sp=pow(max(dot(N,normalize(L+vec3(0.,0.,1.))),0.),26.);
  // Tornasol: el color gira con la inclinación, del azul al turquesa y al violeta.
  float hue=voice*.42+.55*b.y+.35*N.x+.10*sin(T*.1);
  vec3 vio=vec3(.50,.16,.95),mag=vec3(.92,.20,.62);
  vec3 col=mix(uAcc,uTint,smoothstep(.25,.62,hue));col=mix(col,vio,smoothstep(.62,.86,hue));col=mix(col,mag,smoothstep(.90,1.15,hue)*.8);
  float side=.34+.66*smoothstep(-.85,.45,uv.x+uv.y*.5);
  float sweep=.45+.55*smoothstep(.3,.75,noise(p*1.4+vec2(-T*.07,T*.03)));
  vec3 out_=uBase+col*band*(.05+.55*dif*dif)*sweep*side;
  out_+=mix(col,vec3(1.),.45)*sp*band*.55*sweep*side;
  // Al pasar la voz se enciende el surco entre vetas y el metal devuelve la luz.
  float groove=(1.-band)*smoothstep(.0,.35,1.-abs((f-w)/(1.-w)*2.-1.));
  vec3 hot=mix(uTint,mag,smoothstep(.35,.75,b.x));
  out_+=hot*groove*(.05*sweep+1.25*wave)+col*band*wave*(.30+.9*dif);
  return out_/(1.+.85*dot(out_,vec3(.3,.5,.2)));
}`;

const wall = startWall(document.getElementById("fondo"), DAMASCO, {
  fps: 24, scale: 0.75, colors: { base: "#04050c", acc: "#3a5cff", tint: "#14c4d6" },
  mood: () => (document.documentElement.dataset.activa === "1" ? 1 : 0),
});
// En el tema claro el fondo es liso: no gasta nada.
const theme = () => wall.pause(document.documentElement.dataset.theme === "light");
new MutationObserver(theme).observe(document.documentElement, { attributeFilter: ["data-theme"] });
theme();
})();
