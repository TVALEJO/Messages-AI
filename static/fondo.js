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

// Fondo «Damasco»: dos voces que se entrelazan sin mezclarse. Corre cuando alguna cuenta está activa.
const DAMASCO = `float fold(vec2 q,float T){
  vec2 a=vec2(noise(q*1.3+vec2(0.,T*.05)),noise(q*1.3+vec2(5.2,1.3)-T*.04));
  vec2 b=vec2(noise(q*2.1+a*1.9+vec2(T*.03,7.)),noise(q*2.1+a*1.9+vec2(2.8,-T*.035)));
  return noise(q*1.1+b*1.5+3.)+.38*noise(q*2.6+b*1.2+9.)+.045*noise(q*14.+b*3.);
}
vec3 wall(vec2 uv,vec2 m,float s,float t){
  float T=t*(.35+.9*uMood);
  vec2 p=rot(-.42)*(uv-m*.4-vec2(0.,s*.14)),q=p*vec2(1.1,2.2)+vec2(T*.02,0.);
  float e=.006,h=fold(q,T);
  vec2 g=vec2(fold(q+vec2(e,0.),T)-h,fold(q+vec2(0.,e),T)-h)/e;     // pendiente: da grosor parejo y relieve
  float k=h*11.+T*.06,n=floor(k),f=fract(k),aw=11.*length(g*vec2(1.1,2.2))*2.4/uRes.y;
  float id=hash(vec2(n,2.)),wide=.30+.45*id;                        // cada veta, su ancho
  float band=smoothstep(0.,aw+.02,f)*smoothstep(wide+aw+.02,wide,f);
  float edge=exp(-f*f/(aw*aw*2.+.0012));                            // canto pulido
  float voice=mod(n,2.);                                            // las dos voces se turnan
  vec3 c=mix(mix(uAcc,vec3(.42,.20,.95),id*.8),mix(uTint,uAcc,id*.45),voice);
  float lit=dot(normalize(g+1e-4),normalize(vec2(.6,.8)));          // reflejo rasante, como metal
  float sweep=.35+.65*smoothstep(.25,.8,noise(p*1.5+vec2(-T*.06,T*.02)));
  float side=.30+.70*smoothstep(-.8,.5,uv.x+uv.y*.5);
  vec3 col=uBase*.8+c*band*(.16+.62*(.5+.5*lit)*sweep)*(1.-.55*f/wide)*side;
  col+=mix(c,uLit,.28)*edge*(.16+.95*max(lit,0.))*sweep*side*.75;
  return col/(1.+.7*dot(col,vec3(.3,.5,.2)));
}`;

const wall = startWall(document.getElementById("fondo"), DAMASCO, {
  fps: 24, scale: 0.75, colors: { base: "#05070d", acc: "#3a5cff", tint: "#17b8c9" },
  mood: () => (document.documentElement.dataset.activa === "1" ? 1 : 0),
});
// En el tema claro el fondo es liso: no gasta nada.
const theme = () => wall.pause(document.documentElement.dataset.theme === "light");
new MutationObserver(theme).observe(document.documentElement, { attributeFilter: ["data-theme"] });
theme();
})();
