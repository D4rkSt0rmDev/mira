/**
 * Motor de animación procedural para el avatar VRM de Mira.
 *
 * Sin clips grabados: el movimiento se sintetiza por capas cada frame sobre
 * los huesos humanoides NORMALIZADOS de three-vrm (espacio VRM1, T-pose):
 *
 *   1. pose base       — brazos abajo, codos suaves, dedos relajados
 *   2. respiración     — pecho/hombros, ritmo modulado por activación
 *   3. parpadeo        — estocástico (dobles, y tras sacadas grandes)
 *   4. micro-ruido     — pseudo-Perlin en cabeza/columna (nunca 100% quieta)
 *   5. mirada          — sacadas rápidas; la CABEZA sigue con retardo humano
 *   6. lip-sync        — visemas desde la energía real del TTS + beats al hablar
 *   7. emoción         — (valencia, activación) → expresiones + postura
 *   8. gestos          — librería en gestures.js, multi-pista (head/arms/body/full)
 *   9. micro-gestos    — fidgets programados solos según el estado
 *  10. groove          — baile con 2 estilos que se alternan
 *  11. estados         — idle/listening/thinking/speaking/music/warmup, crossfade
 *
 * Las capas ESCRIBEN la pose desde cero cada frame (sin drift). Tras
 * animator.update(dt) hay que llamar vrm.update(dt).
 *
 * OJO: la posición de la cadera normalizada lleva la ALTURA del modelo;
 * solo animarla en relativo a hipsRest (escribir 0 entierra el avatar).
 */
import { Vector3 } from "three";
import { GESTURES, MICRO, pickMicro, bell, env } from "./gestures.js";

// ---- parámetros afinables ------------------------------------------------------
export const CONFIG = {
  armDown: 1.12,        // rad: cuánto bajan los brazos desde la T-pose
  elbowBend: 0.18,      // rad: flexión suave de codos
  fingerCurl: 0.28,     // rad: curvatura de reposo de los dedos
  breathBase: 0.20,     // Hz respiración en calma
  breathArousal: 0.26,  // Hz extra con activación máxima
  breathAmp: 0.02,      // rad de cabeceo del pecho al respirar
  noiseAmp: 1.0,        // multiplicador global del micro-ruido
  blinkMin: 2.4,        // s intervalo mínimo entre parpadeos
  blinkRand: 3.8,       // s componente aleatoria del intervalo
  doubleBlinkP: 0.14,   // probabilidad de parpadeo doble
  saccadeCone: 0.15,    // amplitud de las sacadas
  gazeSpeed: 12,        // 1/s ojos hacia el objetivo (rápidos)
  headFollow: 3.2,      // 1/s la cabeza sigue a los ojos (lenta: retardo humano)
  mouthAttack: 28,      // 1/s apertura de boca (rápida: sincronía percibida)
  mouthRelease: 10,     // 1/s cierre de boca
  exprSpeed: 3.5,       // 1/s suavizado de expresiones
  stateSpeed: 2.5,      // 1/s crossfade entre posturas de estado
  grooveBPM: 112,       // pulso del baile
  grooveAmp: 1.0,       // intensidad global del baile
  microMin: 6.5,        // s mínimo entre micro-gestos
  microRand: 9,         // s componente aleatoria
  beatChance: 0.5,      // prob. de gesto de énfasis en cada pico de voz
};

const EXPR_KEYS = ["aa", "ih", "ou", "ee", "oh", "happy", "sad", "angry",
                   "relaxed", "surprised", "blink", "blinkLeft", "blinkRight"];

// visemas: frecuencia aproximada de las vocales en español (a-e-o dominan)
// y apertura máxima por visema (las cerradas abren menos la boca).
const VISEME_KEYS = ["aa", "ee", "ih", "oh", "ou"];
const VISEME_FREQ = { aa: 4.0, ee: 2.6, ih: 1.4, oh: 2.6, ou: 1.0 };
const VISEME_AMP  = { aa: 1.0, ee: 0.62, ih: 0.55, oh: 0.85, ou: 0.7 };
function pickWeighted(table) {
  let total = 0;
  for (const k in table) total += table[k];
  let r = Math.random() * total;
  for (const k in table) { r -= table[k]; if (r <= 0) return k; }
  return "aa";
}

// pseudo-Perlin barato: tres senos con frecuencias inconmensurables
function wnoise(t, seed) {
  return (Math.sin(t * 0.97 + seed * 12.9) +
          Math.sin(t * 1.61 + seed * 78.2) +
          Math.sin(t * 2.53 + seed * 37.7)) / 3;
}
const clamp01 = (v) => Math.min(1, Math.max(0, v));
const lerp = (a, b, k) => a + (b - a) * k;
const damp = (cur, target, speed, dt) => lerp(cur, target, 1 - Math.exp(-speed * dt));

// postura por estado: [inclinación, cabeceo, ladeo, mirada-a-cámara, sacadas, groove]
const STATES = {
  idle:      { lean: 0.00, pitch: 0.00, tilt: 0.00, gazeCam: 0.8, sacc: 1.0, groove: 0.0 },
  listening: { lean: 0.05, pitch: -0.02, tilt: 0.09, gazeCam: 1.0, sacc: 0.25, groove: 0.0 },
  thinking:  { lean: -0.02, pitch: -0.05, tilt: 0.14, gazeCam: 0.0, sacc: 0.4, groove: 0.0 },
  speaking:  { lean: 0.03, pitch: 0.00, tilt: 0.03, gazeCam: 0.95, sacc: 0.6, groove: 0.0 },
  music:     { lean: 0.00, pitch: 0.00, tilt: 0.00, gazeCam: 0.6, sacc: 0.8, groove: 1.0 },
  warmup:    { lean: 0.02, pitch: 0.14, tilt: 0.02, gazeCam: 0.2, sacc: 0.1, groove: 0.0 },
};

const CORE_BONES = [
  "hips", "spine", "chest", "upperChest", "neck", "head",
  "leftShoulder", "rightShoulder",
  "leftUpperArm", "rightUpperArm", "leftLowerArm", "rightLowerArm",
  "leftHand", "rightHand",
];
// dedos: para la pose de reposo (manos vivas, no tiesas de T-pose)
const FINGER_BONES = [];
for (const side of ["left", "right"]) {
  for (const f of ["Thumb", "Index", "Middle", "Ring", "Little"]) {
    const segs = f === "Thumb" ? ["Metacarpal", "Proximal", "Distal"]
                               : ["Proximal", "Intermediate", "Distal"];
    for (const s of segs) FINGER_BONES.push(side + f + s);
  }
}
const BONES = [...CORE_BONES, ...FINGER_BONES];

// la cabeza fidgetea más a menudo que las manos, y éstas más que el torso
const MICRO_TRACK_SCALE = { head: 1.0, arms: 1.5, body: 1.9 };

// follow-through: estos huesos no saltan a su objetivo, lo persiguen (1/s).
// Las manos van último (inercia visible), los brazos casi directos — solo
// liman discontinuidades. El resto de huesos escribe directo.
const LAG_SPEED = {
  head: 16, neck: 18,
  leftHand: 12, rightHand: 12,
  leftLowerArm: 20, rightLowerArm: 20,
  leftUpperArm: 24, rightUpperArm: 24,
};

export class MiraAnimator {
  constructor(vrm, lookTarget, camera) {
    this.vrm = vrm;
    this.lookTarget = lookTarget;
    this.camera = camera;
    this.nodes = {};
    for (const b of BONES) {
      this.nodes[b] = vrm.humanoid?.getNormalizedBoneNode(b) || null;
    }
    this.expr = vrm.expressionManager || null;
    // qué expresiones EXISTEN en este modelo (evita try/catch cada frame)
    this.exprOk = [];
    if (this.expr) {
      for (const name of ["aa", "ih", "ou", "ee", "oh", "happy", "sad",
                          "angry", "relaxed", "surprised", "blink",
                          "blinkLeft", "blinkRight"]) {
        try {
          if (this.expr.getExpression ? this.expr.getExpression(name)
                                      : this.expr.getValue(name) !== null) {
            this.exprOk.push(name);
          }
        } catch (e) { /* no existe */ }
      }
    }
    this.lag = {};                     // estado del follow-through por hueso
    // la posición de la cadera normalizada lleva la ALTURA del modelo:
    // animarla siempre en relativo a este reposo.
    this.hipsRest = this.nodes.hips ? this.nodes.hips.position.clone() : null;

    this.t = 0;
    this.seed = Math.random() * 100;
    this.state = "warmup";
    this.pose = { ...STATES.warmup };
    this.valence = 0.2;
    this.arousal = 0.3;
    this.moodV = 0.2;                  // humor: sigue a (valence,arousal) despacio
    this.moodA = 0.3;
    this.emo = { happy: 0, sad: 0, angry: 0, relaxed: 0, surprised: 0 };
    this.emoPulse = null;              // pico fugaz de expresión {k, w, t}
    this.exprTimer = 5 + Math.random() * 8;

    this.breathPhase = 0;
    this.blinkTimer = 1.5;
    this.blinkAnim = -1;
    this.blinkQueue = 0;
    this.eyelid = 0;

    this.mouth = 0;
    this.mouthT = 0;
    this.mouthHold = 0;
    this.beatCooldown = 0;
    this.mouthPrev = 0;
    this.visCur = "aa";
    this.visTimer = 0;
    this.visW = { aa: 0, ee: 0, ih: 0, oh: 0, ou: 0 };
    this.freezeGesture = null;
    this.freezeViseme = null;
    this.freezePose = null;

    this.gazeOff = { x: 0, y: 0 };     // ojos (rápidos)
    this.headOff = { x: 0, y: 0 };     // cabeza (sigue con retardo)
    this.gazeGoal = { x: 0, y: 0 };
    this.saccadeTimer = 0.5;

    this.active = [];                  // gestos en curso: {name, def, t, fade}
    // un reloj por pista: los fidgets de cabeza/manos/cuerpo van desacoplados
    // (a la vez y en fase se ven mecánicos)
    this.microT = { head: 4 + Math.random() * 5,
                    arms: 7 + Math.random() * 7,
                    body: 9 + Math.random() * 8 };
    this.groove = 0;
    this.grooveStyle = 0;              // 0..1: mezcla entre estilo A y B
    this.grooveStyleGoal = 0;
    this.grooveStyleTimer = 10;

    this.shift = 0;
    this.shiftGoal = 0;
    this.shiftTimer = 5;
    this._v3 = new Vector3();
  }

  // ---- API (eventos de Mira) ----------------------------------------------------
  setState(s) { if (STATES[s]) this.state = s; }
  setEmotion(valence, arousal) {
    const v = Math.max(-1, Math.min(1, valence ?? 0));
    // un salto brusco de valencia produce un pico inmediato en la cara
    // (la deriva lenta la pone el humor en _emotion)
    if (v - this.valence > 0.45) this.emoPulse = { k: "happy", w: 0.5, t: 0 };
    else if (v - this.valence < -0.45) this.emoPulse = { k: "sad", w: 0.4, t: 0 };
    this.valence = v;
    this.arousal = clamp01(arousal ?? 0.3);
  }
  setMouth(v) { this.mouthT = clamp01(v); this.mouthHold = 0; }

  /** Dispara un gesto de la librería (gestures.js). Multi-pista: un gesto de
   *  cabeza y uno de brazos pueden convivir; "full" desplaza a los demás.
   *  El desplazado se FUNDE en ~0.22 s (no se corta: cortar = salto de pose).
   *  soft=true (fidgets): si la pista está ocupada, no interrumpe — se salta. */
  playGesture(name, soft = false) {
    const def = GESTURES[name] || MICRO[name];
    if (!def) return;
    const clash = (g) => g.fade < 0 &&
      (def.track === "full" || g.def.track === def.track || g.def.track === "full");
    if (soft && this.active.some(clash)) return;
    for (const g of this.active) if (clash(g)) g.fade = 0;
    if (this.active.length < 4) this.active.push({ name, def, t: 0, fade: -1 });
    // al iniciar un movimiento grande de cabeza/cuerpo solemos parpadear
    if ((def.track === "full" || def.track === "head") && def.dur > 1.2 &&
        !soft && this.blinkAnim < 0 && Math.random() < 0.45) {
      this.blinkAnim = 0;
    }
  }

  // ---- bucle ---------------------------------------------------------------------
  update(dt) {
    dt = Math.min(dt, 0.1);
    this.t += dt;
    const t = this.t + this.seed;

    const tgt = STATES[this.state];
    for (const k of Object.keys(this.pose)) {
      this.pose[k] = damp(this.pose[k], tgt[k], CONFIG.stateSpeed, dt);
    }

    // salida del frame — objeto REUTILIZADO: crear ~45 objetos por frame
    // generaba pausas de GC (micro-trabones visibles cada pocos segundos)
    let out = this._out;
    if (!out) {
      out = this._out = { bones: {}, expr: {},
                          gazeBias: { x: 0, y: 0 }, hipsBounce: 0 };
      for (const b of BONES) out.bones[b] = { x: 0, y: 0, z: 0 };
    }
    for (const b of BONES) { const r = out.bones[b]; r.x = r.y = r.z = 0; }
    for (const k of EXPR_KEYS) out.expr[k] = 0;
    out.gazeBias.x = out.gazeBias.y = 0;
    out.hipsBounce = 0;

    this._basePose(out);
    this._breathing(out, dt, t);
    this._weightShift(out, dt, t);
    this._microNoise(out, t);
    this._gestures(out, dt);           // antes que la mirada: gazeBias
    this._microScheduler(dt);
    this._gaze(out, dt, t);
    this._blink(out, dt);
    this._mouthUpdate(out, dt, t);
    this._emotion(out, dt);
    this._groove(out, dt, t);

    this._apply(out, dt);
  }

  // 1. pose base
  _basePose(out) {
    out.bones.leftUpperArm.z += CONFIG.armDown;
    out.bones.rightUpperArm.z -= CONFIG.armDown;
    out.bones.leftUpperArm.y -= 0.06;             // un pelín al frente (no clava
    out.bones.rightUpperArm.y += 0.06;            // las manos en los muslos)
    out.bones.leftLowerArm.z += CONFIG.elbowBend;
    out.bones.rightLowerArm.z -= CONFIG.elbowBend;
    out.bones.leftHand.z += 0.05;
    out.bones.rightHand.z -= 0.05;
    // dedos relajados con variación por dedo (manos vivas)
    let i = 0;
    for (const b of FINGER_BONES) {
      const left = b.startsWith("left");
      const thumb = b.includes("Thumb");
      const seg = b.endsWith("Distal") ? 0.6 : b.endsWith("Intermediate") ? 1.1 : 0.8;
      const vary = 0.75 + 0.5 * ((Math.sin(this.seed * 3 + i * 1.7) + 1) / 2);
      const curl = CONFIG.fingerCurl * seg * vary * (thumb ? 0.35 : 1);
      out.bones[b].z += left ? curl : -curl;
      i++;
    }
    // postura de estado + emoción
    const lean = this.pose.lean;
    out.bones.spine.x += lean * 0.5;
    out.bones.chest.x += lean * 0.5;
    const emoPitch = this.valence < 0 ? -this.valence * 0.07 : -this.valence * 0.02;
    out.bones.head.x += this.pose.pitch + emoPitch;
    out.bones.head.z += this.pose.tilt;
    out.bones.neck.x += (this.pose.pitch + emoPitch) * 0.5;
    out.bones.neck.z += this.pose.tilt * 0.4;
    // hombros caídos si está triste
    const sad = clamp01(-this.valence);
    out.bones.leftShoulder.z += sad * 0.05;
    out.bones.rightShoulder.z -= sad * 0.05;
  }

  // 2. respiración (ritmo con leve irregularidad orgánica)
  _breathing(out, dt, t) {
    const irregular = 1 + wnoise(t * 0.07, this.seed + 11) * 0.15;
    const rate = (CONFIG.breathBase + CONFIG.breathArousal * this.arousal) * irregular;
    this.breathPhase += dt * rate * Math.PI * 2;
    const b = Math.sin(this.breathPhase);
    const amp = CONFIG.breathAmp * (0.8 + 0.5 * this.arousal);
    out.bones.chest.x += b * amp;
    out.bones.upperChest.x += b * amp * 0.6;
    out.bones.leftShoulder.z += b * amp * 0.5;
    out.bones.rightShoulder.z -= b * amp * 0.5;
    out.bones.spine.x -= b * amp * 0.3;
  }

  // desplazamiento de peso lento (cadera), cada 6-18 s
  _weightShift(out, dt, t) {
    this.shiftTimer -= dt;
    if (this.shiftTimer <= 0) {
      this.shiftGoal = (Math.random() * 2 - 1) * 0.035;
      this.shiftTimer = 6 + Math.random() * 12;
    }
    this.shift = damp(this.shift, this.shiftGoal, 0.8, dt);
    out.bones.hips.z += this.shift;
    out.bones.spine.z -= this.shift * 0.55;
    out.bones.chest.z -= this.shift * 0.3;
  }

  // 4. micro-ruido
  _microNoise(out, t) {
    const a = CONFIG.noiseAmp * (0.7 + 0.6 * this.arousal);
    out.bones.head.x += wnoise(t * 0.31, this.seed + 1) * 0.016 * a;
    out.bones.head.y += wnoise(t * 0.23, this.seed + 2) * 0.028 * a;
    out.bones.head.z += wnoise(t * 0.19, this.seed + 3) * 0.012 * a;
    out.bones.neck.y += wnoise(t * 0.23, this.seed + 2) * 0.012 * a;
    out.bones.spine.y += wnoise(t * 0.11, this.seed + 4) * 0.014 * a;
    out.bones.chest.y += wnoise(t * 0.13, this.seed + 5) * 0.010 * a;
    // los brazos tampoco están nunca 100% muertos
    out.bones.leftUpperArm.z += wnoise(t * 0.17, this.seed + 21) * 0.008 * a;
    out.bones.rightUpperArm.z -= wnoise(t * 0.15, this.seed + 22) * 0.008 * a;
    out.bones.leftHand.z += wnoise(t * 0.21, this.seed + 23) * 0.02 * a;
    out.bones.rightHand.z -= wnoise(t * 0.19, this.seed + 24) * 0.02 * a;
    if (this.state === "speaking") {
      const m = this.mouth;
      out.bones.head.x += wnoise(t * 2.1, this.seed + 6) * 0.05 * m;
      out.bones.head.y += wnoise(t * 1.7, this.seed + 7) * 0.045 * m;
    }
    // escuchando: micro-asentimiento de atención (backchannel), muy sutil
    if (this.state === "listening") {
      const k = clamp01(wnoise(t * 0.09, this.seed + 15) + 0.3);  // va y viene
      out.bones.head.x += Math.sin(t * 2.6) * 0.012 * k;
    }
  }

  // 8. gestos activos (multi-pista)
  _gestures(out, dt) {
    const ctx = this._ctx || (this._ctx = {});
    ctx.t = this.t; ctx.seed = this.seed; ctx.arousal = this.arousal;
    ctx.valence = this.valence; ctx.mouth = this.mouth;
    // modo afinado: pose cruda por evento (deltas sobre la pose base)
    if (this.freezePose) {
      for (const [b, v] of Object.entries(this.freezePose)) {
        const r = out.bones[b];
        if (r) { r.x += v[0] || 0; r.y += v[1] || 0; r.z += v[2] || 0; }
      }
      return;
    }
    // modo afinado: ?gest=x&p=0.5 congela el gesto en ese progreso
    if (this.freezeGesture) {
      const { def, p } = this.freezeGesture;
      def.apply(p, out, ctx);
      return;
    }
    for (const g of this.active) {
      g.t += dt;
      const p = g.t / g.def.dur;
      if (p >= 1) continue;
      if (g.fade < 0) {
        g.def.apply(p, out, ctx);
        continue;
      }
      // desplazado: aplica sobre un scratch y mézclalo con peso decreciente
      g.fade += dt;
      const k = 1 - g.fade / 0.22;
      if (k <= 0) continue;
      const s = this._scratchReset();
      g.def.apply(p, s, ctx);
      this._scratchBlend(s, out, k);
    }
    this.active = this.active.filter(
      (g) => g.t / g.def.dur < 1 && (g.fade < 0 || g.fade < 0.22));
  }

  _scratchReset() {
    if (!this._scratch) {
      this._scratch = { bones: {}, expr: {}, gazeBias: { x: 0, y: 0 }, hipsBounce: 0 };
      for (const b of BONES) this._scratch.bones[b] = { x: 0, y: 0, z: 0 };
    }
    const s = this._scratch;
    for (const b of BONES) { const r = s.bones[b]; r.x = r.y = r.z = 0; }
    for (const k in s.expr) s.expr[k] = 0;
    s.gazeBias.x = s.gazeBias.y = 0;
    s.hipsBounce = 0;
    return s;
  }

  _scratchBlend(s, out, k) {
    for (const b of BONES) {
      const r = s.bones[b], o = out.bones[b];
      if (r.x) o.x += r.x * k;
      if (r.y) o.y += r.y * k;
      if (r.z) o.z += r.z * k;
    }
    for (const kk in s.expr) {
      if (s.expr[kk]) out.expr[kk] = Math.max(out.expr[kk] || 0, s.expr[kk] * k);
    }
    out.gazeBias.x += s.gazeBias.x * k;
    out.gazeBias.y += s.gazeBias.y * k;
    out.hipsBounce += s.hipsBounce * k;
  }

  // 9. micro-gestos programados — nunca interrumpen un gesto en curso (soft)
  _microScheduler(dt) {
    if (CONFIG.microMin >= 1e8) return;          // modo captura (still)
    for (const track in this.microT) {
      this.microT[track] -= dt;
      if (this.microT[track] > 0) continue;
      const scale = MICRO_TRACK_SCALE[track];
      this.microT[track] =
        (CONFIG.microMin + Math.random() * CONFIG.microRand) * scale;
      const name = pickMicro(this.state, track, Math.random());
      if (name) this.playGesture(name, true);
    }
  }

  // 5. mirada: ojos rápidos (sacadas), cabeza sigue con retardo
  _gaze(out, dt, t) {
    this.saccadeTimer -= dt * Math.max(this.pose.sacc, 0.05);
    if (this.saccadeTimer <= 0) {
      let goal;
      if (this.state === "thinking") {
        const side = wnoise(t * 0.15, this.seed) > 0 ? 1 : -1;
        goal = { x: side * (0.45 + Math.random() * 0.2),
                 y: 0.28 + Math.random() * 0.15 };
        this.saccadeTimer = 2.2 + Math.random() * 2.2;
      } else {
        const cone = CONFIG.saccadeCone;
        goal = { x: (Math.random() * 2 - 1) * cone,
                 y: (Math.random() * 2 - 1) * cone * 0.5 };
        this.saccadeTimer = 0.7 + Math.random() * 2.6;
      }
      // tras una sacada grande, a veces se parpadea (acople natural)
      const jump = Math.abs(goal.x - this.gazeGoal.x) + Math.abs(goal.y - this.gazeGoal.y);
      if (jump > 0.3 && Math.random() < 0.35 && this.blinkAnim < 0) this.blinkAnim = 0;
      this.gazeGoal = goal;
    }
    const gx = this.gazeGoal.x + out.gazeBias.x;
    // triste → mirada ligeramente baja (sale del humor, no del último dato)
    const gy = this.gazeGoal.y + out.gazeBias.y - clamp01(-this.moodV) * 0.22;
    this.gazeOff.x = damp(this.gazeOff.x, gx, CONFIG.gazeSpeed, dt);
    this.gazeOff.y = damp(this.gazeOff.y, gy, CONFIG.gazeSpeed, dt);
    this.headOff.x = damp(this.headOff.x, gx, CONFIG.headFollow, dt);
    this.headOff.y = damp(this.headOff.y, gy, CONFIG.headFollow, dt);

    const cam = this.camera.position;
    const k = this.pose.gazeCam;
    const head = this.nodes.head;
    const hy = head ? head.getWorldPosition(this._v3).y : 1.3;
    this.lookTarget.position.set(
      cam.x * k + this.gazeOff.x,
      (cam.y * k + hy * (1 - k)) + this.gazeOff.y,
      cam.z * k + (1 - k) * 1.5,
    );
    // la cabeza sigue una fracción de la mirada, con su retardo propio
    out.bones.head.y += this.headOff.x * 0.3;
    out.bones.head.x -= this.headOff.y * 0.4;
    out.bones.neck.y += this.headOff.x * 0.14;
  }

  // 3. parpadeo
  _blink(out, dt) {
    if (this.blinkAnim >= 0) {
      this.blinkAnim += dt;
      const closeT = 0.07, openT = 0.14;
      if (this.blinkAnim < closeT) {
        this.eyelid = this.blinkAnim / closeT;
      } else if (this.blinkAnim < closeT + openT) {
        this.eyelid = 1 - (this.blinkAnim - closeT) / openT;
      } else {
        this.eyelid = 0;
        this.blinkAnim = -1;
        if (this.blinkQueue > 0) { this.blinkQueue--; this.blinkAnim = 0; }
      }
    } else {
      this.blinkTimer -= dt * (0.7 + 0.7 * this.arousal);
      if (this.blinkTimer <= 0) {
        this.blinkAnim = 0;
        this.blinkQueue = Math.random() < CONFIG.doubleBlinkP ? 1 : 0;
        this.blinkTimer = CONFIG.blinkMin + Math.random() * CONFIG.blinkRand;
      }
    }
    let lid = this.eyelid;
    if (this.state === "warmup") lid = Math.max(lid, 0.7);
    out.expr.blink = Math.max(out.expr.blink, clamp01(lid));
  }

  // 6. lip-sync: máquina de visemas + beats de énfasis en los picos de la voz.
  // En vez de mezclar las 5 vocales con ruido (boca "gelatina"), se elige UNA
  // vocal dominante por sílaba (~90-200 ms, frecuencias del español) y se hace
  // crossfade entre ellas; la energía real del TTS manda la apertura.
  _mouthUpdate(out, dt, t) {
    if (this.freezeViseme) {                 // modo afinado ?vis=aa,0.8
      const { name, w } = this.freezeViseme;
      if (out.expr[name] !== undefined) out.expr[name] = clamp01(w);
      return;
    }
    this.mouthHold += dt;
    if (this.mouthHold > 0.3) this.mouthT = 0;
    const speed = this.mouthT > this.mouth ? CONFIG.mouthAttack : CONFIG.mouthRelease;
    this.mouth = damp(this.mouth, this.mouthT, speed, dt);

    // beat gestual: cuando la voz "ataca" (sube fuerte), a veces enfatiza
    this.beatCooldown -= dt;
    if (this.state === "speaking" && this.beatCooldown <= 0 &&
        this.mouth > 0.5 && this.mouthPrev <= 0.35 &&
        Math.random() < CONFIG.beatChance) {
      this.playGesture("m_beat");
      this.beatCooldown = 1.3 + Math.random();
    }
    this.mouthPrev = this.mouth;

    const m = this.mouth;
    // elegir visema al ritmo silábico; en silencio se resetea a vocal abierta
    this.visTimer -= dt;
    if (m > 0.04 && this.visTimer <= 0) {
      let next = this.visCur;
      while (next === this.visCur) next = pickWeighted(VISEME_FREQ);
      this.visCur = next;
      this.visTimer = 0.09 + Math.random() * 0.11;   // 5-9 "sílabas"/s
    } else if (m <= 0.04) {
      this.visCur = "aa";
      this.visTimer = 0;
    }
    // crossfade entre visemas (rápido pero no instantáneo)
    for (const k of VISEME_KEYS) {
      this.visW[k] = damp(this.visW[k], k === this.visCur ? 1 : 0, 16, dt);
    }
    if (m < 0.01) return;
    for (const k of VISEME_KEYS) {
      // apertura = energía × peso del visema; "aa" de base para que la
      // mandíbula acompañe también a las vocales cerradas
      const w = m * this.visW[k] * VISEME_AMP[k];
      out.expr[k] = Math.max(out.expr[k], w);
    }
    out.expr.aa = Math.max(out.expr.aa, m * 0.22);
  }

  // 7. emoción — OJO: en VRoid "happy" (joy) ABRE la boca; la sonrisa
  // sostenida usa "relaxed" (fun, boca cerrada) y joy queda para picos.
  // Dos tiempos: el HUMOR deriva despacio hacia (valence,arousal) — la cara
  // no salta con cada dato — y encima van PICOS fugaces (cambio brusco de
  // valencia, micro-expresiones espontáneas). Las expresiones suben rápido
  // y se desvanecen despacio, como en una cara real.
  _emotion(out, dt) {
    this.moodV = damp(this.moodV, this.valence, 0.6, dt);
    this.moodA = damp(this.moodA, this.arousal, 0.6, dt);
    const v = this.moodV, a = this.moodA;
    const tgt = {
      happy: clamp01(v) * clamp01(a - 0.35) * 0.55,
      relaxed: clamp01(v) * (0.45 + 0.25 * (1 - a)) +
               (1 - Math.abs(v)) * (1 - a) * 0.25,
      sad: clamp01(-v) * (0.9 - 0.35 * a),
      angry: clamp01(-v) * clamp01(a - 0.55) * 1.3,
      surprised: clamp01(a - 0.75) * 1.6,
    };
    // micro-expresiones espontáneas acordes al humor (la cara nunca es una máscara)
    this.exprTimer -= dt;
    if (this.exprTimer <= 0 && !this.emoPulse) {
      this.exprTimer = 7 + Math.random() * 11;
      const r = Math.random();
      if (v > 0.15) {
        // solo "relaxed" (fun): "happy" (joy) abre la boca y en reposo queda rara
        this.emoPulse = { k: "relaxed", w: r < 0.6 ? 0.3 : 0.42, t: 0 };
      } else if (v > -0.2 && r < 0.5) {
        this.emoPulse = { k: "relaxed", w: 0.22, t: 0 };
      }
    }
    if (this.emoPulse) {
      const P = this.emoPulse;
      P.t += dt;
      const e = env(Math.min(P.t / 1.5, 1), 0.25, 0.4);
      tgt[P.k] = Math.min(1, (tgt[P.k] || 0) + P.w * e);
      if (P.t >= 1.5) this.emoPulse = null;
    }
    // mientras habla, la sonrisa se retira para no pelearse con los visemas
    const talk = 1 - 0.65 * this.mouth;
    tgt.relaxed *= talk;
    tgt.happy *= talk;
    for (const k of Object.keys(tgt)) {
      const sp = tgt[k] > this.emo[k] ? CONFIG.exprSpeed * 1.8 : CONFIG.exprSpeed * 0.45;
      this.emo[k] = damp(this.emo[k], tgt[k], sp, dt);
      out.expr[k] = Math.max(out.expr[k], this.emo[k]);
    }
    // sonreír entrecierra un poco los ojos (squint cálido)
    const squint = this.emo.happy * 0.32 + this.emo.relaxed * 0.14;
    out.expr.blink = Math.max(out.expr.blink, clamp01(squint));
  }

  // 10. groove: dos estilos (A balanceo lateral · B bob con brazos) que se alternan
  _groove(out, dt, t) {
    this.groove = damp(this.groove, this.pose.groove * CONFIG.grooveAmp, 1.2, dt);
    const g = this.groove;
    if (g < 0.01) {
      if (this.hipsRest) this.nodes.hips.position.copy(this.hipsRest);
      return;
    }
    this.grooveStyleTimer -= dt;
    if (this.grooveStyleTimer <= 0) {
      this.grooveStyleGoal = this.grooveStyleGoal > 0.5 ? 0 : 1;
      this.grooveStyleTimer = 9 + Math.random() * 8;
    }
    this.grooveStyle = damp(this.grooveStyle, this.grooveStyleGoal, 0.8, dt);
    const A = 1 - this.grooveStyle, B = this.grooveStyle;

    const beat = (CONFIG.grooveBPM / 60) * Math.PI;
    const bt = this.t * beat;
    // estilo A: balanceo lateral con contrapeso
    out.bones.hips.z += Math.sin(bt * 0.5) * 0.06 * g * A;
    out.bones.spine.z -= Math.sin(bt * 0.5) * 0.04 * g * A;
    out.bones.head.z += Math.sin(bt * 0.5 + 1.2) * 0.05 * g * A;
    out.bones.head.y += Math.sin(bt * 0.25) * 0.06 * g * A;
    // estilo B: bob vertical con bombeo suave de brazos
    const bounce = Math.abs(Math.sin(bt)) * B + out.hipsBounce;
    out.bones.head.x += Math.sin(bt * 2 + 0.6) * 0.05 * g * B;
    out.bones.leftUpperArm.z += Math.sin(bt + 0.3) * 0.09 * g * B;
    out.bones.rightUpperArm.z -= Math.sin(bt + 1.1) * 0.09 * g * B;
    out.bones.leftLowerArm.y -= (Math.sin(bt) * 0.5 + 0.5) * 0.35 * g * B;
    out.bones.rightLowerArm.y += (Math.sin(bt + 1.1) * 0.5 + 0.5) * 0.35 * g * B;
    if (this.hipsRest) {
      this.nodes.hips.position.y = this.hipsRest.y - bounce * 0.02 * g;
    }
    out.expr.relaxed = Math.max(out.expr.relaxed, 0.3 * g);
    out.expr.happy = Math.max(out.expr.happy, 0.1 * g);
  }

  // vuelca el frame a los huesos y expresiones
  _apply(out, dt) {
    for (const b of BONES) {
      const n = this.nodes[b];
      if (!n) continue;
      const r = out.bones[b];
      const sp = LAG_SPEED[b];
      if (sp && !this.freezePose && !this.freezeGesture) {
        // follow-through: persigue el objetivo con retardo propio del hueso
        let s = this.lag[b];
        if (!s) s = this.lag[b] = { x: r.x, y: r.y, z: r.z };
        s.x = damp(s.x, r.x, sp, dt);
        s.y = damp(s.y, r.y, sp, dt);
        s.z = damp(s.z, r.z, sp, dt);
        n.rotation.set(s.x, s.y, s.z);
      } else {
        n.rotation.set(r.x, r.y, r.z);
      }
    }
    if (this.hipsRest && this.groove < 0.01 && out.hipsBounce > 0) {
      this.nodes.hips.position.y = this.hipsRest.y - out.hipsBounce;
    }
    if (!this.expr) return;
    // solo expresiones que EXISTEN en el modelo (sin try/catch por frame)
    for (const name of this.exprOk) {
      this.expr.setValue(name, clamp01(out.expr[name]));
    }
  }
}
