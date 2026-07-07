/**
 * Avatar VRM de Mira — escena, carga del modelo, presets de rendimiento y
 * puente de eventos SSE. El movimiento lo genera MiraAnimator (procedural.js
 * + librería gestures.js); aquí solo se traducen los eventos del servidor.
 *
 * Rendimiento: si el WebGL es por software (SwiftShader/llvmpipe, caso del
 * navegador en la propia Jetson) se activa el preset "low": media resolución,
 * sin antialias, sin contornos MToon (la mitad de draw calls) y 30 fps.
 * Con GPU real (portátil/móvil) va en "hq". Forzar con ?q=low o ?q=hq.
 */
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils } from "@pixiv/three-vrm";
import { MiraAnimator, CONFIG } from "./procedural.js";
import { gestureFromText, GESTURES, MICRO } from "./gestures.js";

const canvas = document.getElementById("scene");
const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);

// ---- preset de calidad ---------------------------------------------------------
function glInfo() {
  try {
    const c = document.createElement("canvas");
    const gl = c.getContext("webgl2") || c.getContext("webgl");
    if (!gl) return { sw: true, name: "sin WebGL" };
    const ext = gl.getExtension("WEBGL_debug_renderer_info");
    const name = String(ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)
                            : gl.getParameter(gl.RENDERER));
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return { sw: /swiftshader|llvmpipe|software|softpipe|basic render/i.test(name), name };
  } catch { return { sw: true, name: "?" }; }
}
const info = glInfo();
const PRESET = params.get("q") || (info.sw ? "low" : "hq");
const LOW = PRESET === "low";
console.log(`[avatar] WebGL: ${info.name} → preset ${PRESET}`);

// ---- escena --------------------------------------------------------------------
let renderer;
try {
  // alpha:true + gradiente CSS de fondo: MEDIDO más barato que pintar el
  // fondo como quad de la escena (el quad cuesta ~1.7 Mpx/frame en llvmpipe;
  // el CSS estático lo cachea el compositor). stencil:false sí ahorra.
  renderer = new THREE.WebGLRenderer({
    canvas, antialias: !LOW, alpha: true, stencil: false,
    powerPreference: "high-performance",
  });
} catch (e) {
  $("load").firstElementChild.textContent =
    "este navegador no tiene WebGL — en la Jetson usa ~/mira/avatar/ver-avatar.sh";
  throw e;
}
renderer.outputColorSpace = THREE.SRGBColorSpace;

// tope GLOBAL de resolución de trabajo: el backing nunca pasa de 1920×1080
// (en la Jetson la pantalla es 1440p y el fill-rate de llvmpipe es el techo;
// en móviles con DPR alto también sobra). La escala adaptativa va encima.
function fitCap() {
  return Math.min(1, 1920 / window.innerWidth, 1080 / window.innerHeight);
}
let resScale = LOW ? 0.66 : Math.min(window.devicePixelRatio, 1.75);
function applyRes() {
  renderer.setPixelRatio(resScale * fitCap());
}

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 20);
camera.position.set(0, 1.35, 1.75);

scene.add(new THREE.HemisphereLight(0xbfd4ff, 0x3a3450, 1.1));
const key = new THREE.DirectionalLight(0xfff2e0, 1.35);
key.position.set(0.8, 1.8, 1.5);
scene.add(key);
if (!LOW) {
  const rim = new THREE.DirectionalLight(0x88aaff, 0.7);
  rim.position.set(-1.2, 1.2, -1.0);
  scene.add(rim);
}

const lookTarget = new THREE.Object3D();
scene.add(lookTarget);

if (location.hash === "#test") {
  const cube = new THREE.Mesh(
    new THREE.BoxGeometry(0.3, 0.3, 0.3),
    new THREE.MeshBasicMaterial({ color: 0xff3355 }));
  cube.position.set(0, 1.35, 0.4);
  scene.add(cube);
}

function resize() {
  const w = window.innerWidth, h = window.innerHeight;
  applyRes();
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
window.addEventListener("resize", resize);
resize();

// ---- carga del VRM ---------------------------------------------------------------
let vrm = null;
let animator = null;

const loader = new GLTFLoader();
loader.register((parser) => new VRMLoaderPlugin(parser));

// El shader MToon completo (shade shift, rim, matcap…) es lo más caro por
// píxel en render por software. En low se sustituye por MeshToonMaterial de
// three: CEL-SHADING real (banda de luz/sombra con la misma textura), mucho
// más barato y visualmente muy parecido. ?mat=basic fuerza unlit (aún más
// barato, plano) · ?mat=toon conserva el MToon original.
let gradTex = null;
function toonGradient() {
  if (!gradTex) {
    // 3 tonos: sombra 82%, medio 93%, luz 100% — cel-shading MUY suave
    // (la cara VRoid tiene normales duras; una sombra fuerte la faceta)
    gradTex = new THREE.DataTexture(
      new Uint8Array([210, 238, 255]), 3, 1, THREE.RedFormat);
    gradTex.minFilter = gradTex.magFilter = THREE.NearestFilter;
    gradTex.needsUpdate = true;
  }
  return gradTex;
}
function cheapMaterials(root, mode) {
  const conv = (m) => {
    const common = {
      map: m.map || null,
      color: m.color ? m.color.clone() : 0xffffff,
      transparent: m.transparent,
      opacity: m.opacity ?? 1,
      alphaTest: m.alphaTest || 0,
      side: m.side,
      depthWrite: m.depthWrite,
    };
    // el PELO alpha-blended es la mayor superficie de overdraw (capas que se
    // sombrean una sobre otra sin escribir depth): en low pasa a CUTOUT —
    // un sombreado por píxel, borde algo más duro (invisible al 66%)
    if (/hair/i.test(m.name ?? "") && m.transparent) {
      common.transparent = false;
      common.alphaTest = Math.max(0.4, common.alphaTest);
      common.depthWrite = true;
    }
    const b = mode === "basic"
      ? new THREE.MeshBasicMaterial(common)
      : new THREE.MeshToonMaterial({ ...common, gradientMap: toonGradient() });
    b.name = m.name;
    return b;
  };
  root.traverse((o) => {
    if (!(o.isMesh || o.isSkinnedMesh)) return;
    o.material = Array.isArray(o.material)
      ? o.material.map(conv) : conv(o.material);
  });
}

function stripOutlines(root) {
  // quita los sub-draws de contorno MToon: la mitad de draw calls en VRoid
  root.traverse((o) => {
    if (!(o.isMesh || o.isSkinnedMesh) || !Array.isArray(o.material)) return;
    const outIdx = new Set();
    o.material.forEach((m, i) => {
      if (/\(outline\)/i.test(m.name ?? "")) outIdx.add(i);
    });
    if (outIdx.size) {
      o.geometry.groups = o.geometry.groups.filter(
        (g) => !outIdx.has(g.materialIndex));
    }
  });
}

function loadVRM(url) {
  return new Promise((resolve, reject) => {
    loader.load(url, (gltf) => {
      const v = gltf.userData.vrm;
      if (!v) return reject(new Error("el archivo no es un VRM"));
      VRMUtils.removeUnnecessaryVertices(gltf.scene);
      VRMUtils.combineSkeletons?.(gltf.scene);
      VRMUtils.rotateVRM0(v);                     // VRM0 mira a -Z: lo giramos
      if (LOW) {
        VRMUtils.combineMorphs?.(v);              // menos draw calls
        stripOutlines(gltf.scene);
        const mat = params.get("mat") || "toon3";
        if (mat !== "toon") cheapMaterials(gltf.scene, mat);
      }
      v.scene.traverse((o) => { o.frustumCulled = false; });
      resolve(v);
    }, (ev) => {
      if (ev.total) $("bar").firstElementChild.style.width =
        `${Math.round(100 * ev.loaded / ev.total)}%`;
    }, reject);
  });
}

// para capturas de afinado: congela ruido, parpadeo y fidgets (y restaura)
const CONFIG0 = { ...CONFIG };
function still() {
  CONFIG.noiseAmp = 0;
  CONFIG.breathAmp = 0;
  CONFIG.microMin = 1e9;
  CONFIG.blinkMin = 1e9;
  CONFIG.saccadeCone = 0;
  if (animator) animator.blinkTimer = 1e9;
}
function unstill() {
  for (const k of ["noiseAmp", "breathAmp", "microMin", "blinkMin", "saccadeCone"]) {
    CONFIG[k] = CONFIG0[k];
  }
  if (animator) animator.blinkTimer = 1;
}

function mountVRM(v) {
  if (vrm) {
    scene.remove(vrm.scene);
    VRMUtils.deepDispose(vrm.scene);
  }
  vrm = v;
  scene.add(vrm.scene);
  if (vrm.lookAt) vrm.lookAt.target = lookTarget;
  const head = vrm.humanoid?.getNormalizedBoneNode("head");
  const y = head ? head.getWorldPosition(new THREE.Vector3()).y : 1.3;
  camera.position.set(0, y + 0.02, 1.55);
  camera.lookAt(0, y - 0.06, 0);
  animator = new MiraAnimator(vrm, lookTarget, camera);
  animator.setState(effectiveState());
  $("load").classList.add("gone");

  // modo afinado: ?gest=wave repite ese gesto cada 3.5 s para calibrarlo.
  // Con &p=0.5 lo CONGELA en ese progreso (captura limpia: sin ruido ni fidgets).
  const tune = params.get("gest");
  const def = tune && (GESTURES[tune] || MICRO[tune]);
  if (def) {
    if (params.has("p")) {
      animator.freezeGesture = { def, p: Math.min(1, Number(params.get("p")) || 0) };
      still();
    } else {
      animator.playGesture(tune);
      setInterval(() => animator.playGesture(tune), 3500);
    }
  }
  // ?emo=valence,arousal — fija la emoción (p.ej. ?emo=0.8,0.7)
  if (params.has("emo")) {
    const [v, a] = params.get("emo").split(",").map(Number);
    animator.setEmotion(v, a);
    still();
  }
  // ?vis=aa,0.8 — sostiene un visema para calibrar la boca
  if (params.has("vis")) {
    const [name, w] = params.get("vis").split(",");
    animator.freezeViseme = { name, w: w === undefined ? 1 : Number(w) };
    still();
  }
  // ?mouth=1 — bombea energía sintética al lip-sync (probar sin Mira hablando)
  if (params.has("mouth")) {
    animator.setState("speaking");
    setInterval(() => {
      const talk = Math.random() < 0.82;   // ~18% pausas entre "palabras"
      animator.setMouth(talk ? 0.25 + Math.random() * 0.75 : 0);
    }, 60);
  }
}

loadVRM("./model/mira.vrm").then(mountVRM).catch((e) => {
  $("load").firstElementChild.textContent =
    `no pude cargar el modelo (${e.message ?? e}) — suelta un .vrm aquí`;
});

// arrastrar y soltar otro .vrm (solo esta sesión)
window.addEventListener("dragover", (e) => {
  e.preventDefault();
  document.body.classList.add("dragging");
});
window.addEventListener("dragleave", () => document.body.classList.remove("dragging"));
window.addEventListener("drop", (e) => {
  e.preventDefault();
  document.body.classList.remove("dragging");
  const f = e.dataTransfer.files?.[0];
  if (!f || !f.name.toLowerCase().endsWith(".vrm")) return;
  loadVRM(URL.createObjectURL(f)).then(mountVRM).catch(console.error);
});

// ---- eventos de Mira por SSE --------------------------------------------------
const STATUS_TXT = {
  idle: "en reposo", listening: "escuchando", thinking: "pensando",
  speaking: "hablando", music: "escuchando música", warmup: "despertando",
};
let lastStatus = "idle";
let musicOn = false;
let saidTimer = 0, heardTimer = 0;
let lastTextGesture = 0;
let lastEventT = performance.now();       // para el fps de reposo profundo

function effectiveState() {
  return (lastStatus === "idle" && musicOn) ? "music" : lastStatus;
}
function applyState() {
  const s = effectiveState();
  animator?.setState(s);
  $("status").textContent = STATUS_TXT[s] ?? s;
  $("status").className = s;
}

function showBubble(el, text, keep) {
  el.textContent = text;
  el.classList.add("show");
  return setTimeout(() => el.classList.remove("show"), keep);
}

function onEvent(ev) {
  lastEventT = performance.now();
  switch (ev.t) {
    case "status":
      lastStatus = ev.v;
      applyState();
      if (ev.v === "thinking" && Math.random() < 0.45) {
        animator?.playGesture("think");
      }
      break;
    case "mouth":
      animator?.setMouth(ev.v);
      break;
    case "speak":
      if (ev.v === "start") {
        animator?.setState("speaking");
      } else {
        animator?.setMouth(0);
        applyState();
      }
      break;
    case "emotion":
      animator?.setEmotion(ev.valence, ev.arousal);
      break;
    case "gesture":
      animator?.playGesture(ev.v);
      break;
    case "heard":
      clearTimeout(heardTimer);
      heardTimer = showBubble($("heard"), `«${ev.text}»`, 6000);
      break;
    case "said": {
      clearTimeout(saidTimer);
      saidTimer = showBubble($("said"), ev.text, 9000);
      // el texto sugiere gestos (risa, cariño, negación, pregunta…)
      const now = performance.now();
      if (now - lastTextGesture > 4500) {
        const g = gestureFromText(ev.text);
        if (g) { animator?.playGesture(g); lastTextGesture = now; }
      }
      break;
    }
    case "song":
      musicOn = !!ev.name;
      $("song").textContent = ev.name ? `♪ ${ev.name}` : "";
      applyState();
      break;
    // afinado remoto sin recargar: congela gesto/emoción/visema para capturas
    // curl -d '{"t":"freeze","gest":"wave","p":0.55}' :8890/emit · {"t":"freeze","off":1}
    case "freeze": {
      if (!animator) break;
      if (ev.cam) {                        // distancia de cámara (1.55 = normal)
        const head = vrm?.humanoid?.getNormalizedBoneNode("head");
        const y = head ? head.getWorldPosition(new THREE.Vector3()).y : 1.3;
        const d = Number(ev.cam);
        camera.position.set(0, y + 0.02 - (d - 1.55) * 0.18, d);
        camera.lookAt(0, y - 0.06 - (d - 1.55) * 0.3, 0);
      }
      if (ev.off) {
        animator.freezeGesture = null;
        animator.freezeViseme = null;
        animator.freezePose = null;
        unstill();
        break;
      }
      if (ev.pose) { animator.freezePose = ev.pose; still(); }
      if (ev.gest) {
        const d = GESTURES[ev.gest] || MICRO[ev.gest];
        if (d) { animator.freezeGesture = { def: d, p: Number(ev.p) || 0 }; still(); }
      }
      if (ev.emo !== undefined) {
        const [v, a] = String(ev.emo).split(",").map(Number);
        animator.setEmotion(v, a);
        animator.moodV = v; animator.moodA = a;   // sin esperar la deriva del humor
        still();
      }
      if (ev.vis) {
        const [n, w] = String(ev.vis).split(",");
        animator.freezeViseme = { name: n, w: w === undefined ? 1 : Number(w) };
        still();
      }
      break;
    }
  }
}

function connect() {
  const es = new EventSource("/events");
  es.onmessage = (m) => { try { onEvent(JSON.parse(m.data)); } catch (e) {} };
  es.onopen = () => applyState();
  es.onerror = () => {
    es.close();
    $("status").textContent = "sin conexión…";
    $("status").className = "off";
    setTimeout(connect, 2000);
  };
}
connect();

// ---- bucle: fps por estado + resolución adaptativa (preset low) ------------------
// En la Jetson el render es por software y compite con el ASR/LLM de Mira:
// hablar/bailar merece fluidez; escuchar/pensar es cuando Mira más CPU usa
// (ahí cedemos); en reposo prolongado nadie mira fijo → mínimo.
const clock = new THREE.Clock();
const FPS_FIXED = params.get("fps") ? Number(params.get("fps")) : 0;

function targetFps() {
  if (FPS_FIXED) return FPS_FIXED;
  if (!LOW) return 0;                        // GPU real: que mande el vsync
  const s = effectiveState();
  if (s === "speaking" || s === "music") return 24;
  if (s === "listening" || s === "thinking") return 16;
  return performance.now() - lastEventT > 90000 ? 14 : 20;   // idle
}
// el objetivo cambia en rampa, no en seco (los saltos de cadencia se notan)
let tgtSmooth = 20;

// último recurso si no llegamos al objetivo: bajar la escala de render.
// Pasos pequeños y espaciados (cada 4 s) — los cambios bruscos de nitidez
// también se perciben como "trabas". Suelo 55 % (sobre el tope de 1080p).
const RES_MIN = 0.55, RES_MAX = 0.66;
let resTick = 0;
function adaptRes(avg, tgt) {
  if (!LOW || FPS_FIXED) return;
  resTick++;
  if (resTick % 2) return;                  // actúa cada 2 ventanas (4 s)
  if (avg < tgt - 4 && resScale > RES_MIN) {
    resScale = Math.max(RES_MIN, resScale * 0.92);
    applyRes();
  } else if (avg >= tgt - 1 && resScale < RES_MAX) {
    resScale = Math.min(RES_MAX, resScale * 1.05);
    applyRes();
  }
}

let acc = 0;
let fpsN = 0, fpsT = 0;

renderer.setAnimationLoop(() => {
  const dt = clock.getDelta();
  acc += dt;
  const tgtRaw = targetFps();
  tgtSmooth += (tgtRaw - tgtSmooth) * Math.min(1, dt * 1.5);
  const tgt = tgtRaw ? tgtSmooth : 0;
  if (tgt && acc < 1 / tgt) return;         // salta el frame (ahorra CPU)
  const step = acc;
  acc = 0;
  if (animator) animator.update(step);
  if (vrm) vrm.update(step);
  renderer.render(scene, camera);
  // medidor de fps + adaptación (cada 2 s)
  fpsN++; fpsT += step;
  if (fpsT >= 2) {
    const avg = fpsN / fpsT;
    adaptRes(avg, tgt || 30);
    $("fps").textContent = `${Math.round(avg)} fps · ${PRESET}` +
      (LOW ? ` · ${Math.round(resScale * 100)}%` : "");
    fpsN = 0; fpsT = 0;
  }
});
