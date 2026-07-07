/**
 * Procedural animation engine for Mira's VRM avatar.
 *
 * No recorded clips: motion is synthesized in layers every frame on top of
 * three-vrm's NORMALIZED humanoid bones (VRM1 space, T-pose):
 *
 *   1. base pose       — arms down, soft elbows, relaxed fingers
 *   2. breathing       — chest/shoulders, rate modulated by arousal
 *   3. blinking        — stochastic (doubles, and after big saccades)
 *   4. micro-noise     — pseudo-Perlin on head/spine (never 100% still)
 *   5. gaze            — fast saccades; the HEAD follows with human lag
 *   6. lip-sync        — visemes from real TTS energy + beats while speaking
 *   7. emotion         — (valence, arousal) → expressions + posture
 *   8. gestures        — library in gestures.js, multi-track (head/arms/body/full)
 *   9. micro-gestures  — fidgets scheduled on their own based on state
 *  10. groove          — dance with 2 styles that alternate
 *  11. states          — idle/listening/thinking/speaking/music/warmup, crossfade
 *
 * Layers WRITE the pose from scratch every frame (no drift). After
 * animator.update(dt) you must call vrm.update(dt).
 *
 * HEADS UP: the normalized hips position carries the model's HEIGHT;
 * only ever animate it relative to hipsRest (writing 0 buries the avatar).
 */
import { Vector3 } from "three";
import { GESTURES, MICRO, pickMicro, bell, env } from "./gestures.js";

// ---- tunable parameters ----------------------------------------------------------
export const CONFIG = {
  armDown: 1.12,        // rad: how much the arms drop from T-pose
  elbowBend: 0.18,      // rad: soft elbow flexion
  fingerCurl: 0.28,     // rad: resting finger curl
  breathBase: 0.20,     // Hz breathing rate at rest
  breathArousal: 0.26,  // Hz extra at max arousal
  breathAmp: 0.02,      // rad of chest pitch while breathing
  noiseAmp: 1.0,        // global micro-noise multiplier
  blinkMin: 2.4,        // s minimum interval between blinks
  blinkRand: 3.8,       // s random component of the interval
  doubleBlinkP: 0.14,   // probability of a double blink
  saccadeCone: 0.15,    // saccade amplitude
  gazeSpeed: 12,        // 1/s eyes toward target (fast)
  headFollow: 3.2,      // 1/s head follows the eyes (slow: human lag)
  mouthAttack: 28,      // 1/s mouth opening (fast: perceived sync)
  mouthRelease: 10,     // 1/s mouth closing
  exprSpeed: 3.5,       // 1/s expression smoothing
  stateSpeed: 2.5,      // 1/s crossfade between state postures
  grooveBPM: 112,       // dance pulse
  grooveAmp: 1.0,       // overall dance intensity
  microMin: 6.5,        // s minimum between micro-gestures
  microRand: 9,         // s random component
  beatChance: 0.5,      // probability of an emphasis gesture on each voice peak
};

const EXPR_KEYS = ["aa", "ih", "ou", "ee", "oh", "happy", "sad", "angry",
                   "relaxed", "surprised", "blink", "blinkLeft", "blinkRight"];

// visemes: approximate frequency of Spanish vowels (a-e-o dominate)
// and max opening per viseme (closed ones open the mouth less).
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

// cheap pseudo-Perlin: three sines with incommensurate frequencies
function wnoise(t, seed) {
  return (Math.sin(t * 0.97 + seed * 12.9) +
          Math.sin(t * 1.61 + seed * 78.2) +
          Math.sin(t * 2.53 + seed * 37.7)) / 3;
}
const clamp01 = (v) => Math.min(1, Math.max(0, v));
const lerp = (a, b, k) => a + (b - a) * k;
const damp = (cur, target, speed, dt) => lerp(cur, target, 1 - Math.exp(-speed * dt));

// posture per state: [lean, pitch, tilt, gaze-at-camera, saccades, groove]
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
// fingers: for the resting pose (living hands, not T-pose stiff)
const FINGER_BONES = [];
for (const side of ["left", "right"]) {
  for (const f of ["Thumb", "Index", "Middle", "Ring", "Little"]) {
    const segs = f === "Thumb" ? ["Metacarpal", "Proximal", "Distal"]
                               : ["Proximal", "Intermediate", "Distal"];
    for (const s of segs) FINGER_BONES.push(side + f + s);
  }
}
const BONES = [...CORE_BONES, ...FINGER_BONES];

// the head fidgets more often than the hands, and the hands more than the torso
const MICRO_TRACK_SCALE = { head: 1.0, arms: 1.5, body: 1.9 };

// follow-through: these bones don't jump to their target, they chase it (1/s).
// Hands go last (visible inertia), arms are almost direct — they only
// smooth out discontinuities. The rest of the bones write directly.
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
    // which expressions EXIST on this model (avoids try/catch every frame)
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
        } catch (e) { /* doesn't exist */ }
      }
    }
    this.lag = {};                     // follow-through state per bone
    // the normalized hips position carries the model's HEIGHT:
    // always animate it relative to this rest pose.
    this.hipsRest = this.nodes.hips ? this.nodes.hips.position.clone() : null;

    this.t = 0;
    this.seed = Math.random() * 100;
    this.state = "warmup";
    this.pose = { ...STATES.warmup };
    this.valence = 0.2;
    this.arousal = 0.3;
    this.moodV = 0.2;                  // mood: slowly follows (valence,arousal)
    this.moodA = 0.3;
    this.emo = { happy: 0, sad: 0, angry: 0, relaxed: 0, surprised: 0 };
    this.emoPulse = null;              // fleeting expression spike {k, w, t}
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

    this.gazeOff = { x: 0, y: 0 };     // eyes (fast)
    this.headOff = { x: 0, y: 0 };     // head (follows with lag)
    this.gazeGoal = { x: 0, y: 0 };
    this.saccadeTimer = 0.5;

    this.active = [];                  // gestures in progress: {name, def, t, fade}
    // one clock per track: head/hands/body fidgets are decoupled
    // (in sync and in phase they look mechanical)
    this.microT = { head: 4 + Math.random() * 5,
                    arms: 7 + Math.random() * 7,
                    body: 9 + Math.random() * 8 };
    this.groove = 0;
    this.beatPhase = 0;                // beats elapsed (dance oscillator clock)
    this.phaseErr = 0;                 // pending phase correction, applied gradually
    this.bpm = CONFIG.grooveBPM;
    this.musicEnergy = 0.6;            // smoothed intensity actually used
    this.energyGoal = 0.6;             // raw target from musicRms events
    this.lastRmsT = -10;               // when the last musicRms arrived
    this.beatPulse = 0;                // accent that decays after each beat event
    this.pop = 0;                      // smoothed accent (instant attack = jerk)
    this.lastBeatT = -10;
    this.moveA = 0;                    // current / next dance move indices
    this.moveB = 1;
    this.moveMix = 0;                  // 0 = pure A, 1 = pure B
    this.moveTimer = 10;

    this.shift = 0;
    this.shiftGoal = 0;
    this.shiftTimer = 5;
    this._v3 = new Vector3();
  }

  // ---- API (Mira events) ---------------------------------------------------------
  setState(s) { if (STATES[s]) this.state = s; }
  // music pump (avatar server): real-time energy, onsets and tempo of the song
  setMusicRms(v) {
    this.lastRmsT = this.t;
    this.energyGoal = clamp01(v);      // _groove damps toward this over time
  }
  onBeat(v) {
    this.lastBeatT = this.t;
    this.beatPulse = Math.max(this.beatPulse, 0.4 + 0.6 * clamp01(v ?? 0.5));
    // phase-lock: STORE the correction; _groove spreads it over ~0.4 s
    // (an instant nudge here twitched every limb on every onset)
    const frac = this.beatPhase - Math.floor(this.beatPhase);
    this.phaseErr = (frac > 0.5 ? 1 - frac : -frac) * 0.35;
  }
  setTempo(bpm) {
    if (!(bpm >= 60 && bpm <= 200)) return;
    // estimates often flip between double/half tempo: fold toward current
    if (Math.abs(bpm * 2 - this.bpm) < this.bpm * 0.12) bpm *= 2;
    else if (Math.abs(bpm / 2 - this.bpm) < this.bpm * 0.12) bpm /= 2;
    this.bpm += (bpm - this.bpm) * 0.2;
  }
  setEmotion(valence, arousal) {
    const v = Math.max(-1, Math.min(1, valence ?? 0));
    // a sharp valence jump produces an immediate spike on the face
    // (the slow drift is handled by mood in _emotion)
    if (v - this.valence > 0.45) this.emoPulse = { k: "happy", w: 0.5, t: 0 };
    else if (v - this.valence < -0.45) this.emoPulse = { k: "sad", w: 0.4, t: 0 };
    this.valence = v;
    this.arousal = clamp01(arousal ?? 0.3);
  }
  setMouth(v) { this.mouthT = clamp01(v); this.mouthHold = 0; }

  /** Triggers a gesture from the library (gestures.js). Multi-track: a head
   *  gesture and an arms gesture can coexist; "full" displaces the others.
   *  The displaced one is CROSSFADED out over ~0.22 s (never cut: cutting =
   *  a pose jump). soft=true (fidgets): if the track is busy, don't
   *  interrupt — skip it. */
  playGesture(name, soft = false) {
    const def = GESTURES[name] || MICRO[name];
    if (!def) return;
    const clash = (g) => g.fade < 0 &&
      (def.track === "full" || g.def.track === def.track || g.def.track === "full");
    if (soft && this.active.some(clash)) return;
    for (const g of this.active) if (clash(g)) g.fade = 0;
    if (this.active.length < 4) this.active.push({ name, def, t: 0, fade: -1 });
    // starting a big head/body movement often triggers a blink
    if ((def.track === "full" || def.track === "head") && def.dur > 1.2 &&
        !soft && this.blinkAnim < 0 && Math.random() < 0.45) {
      this.blinkAnim = 0;
    }
  }

  // ---- loop -----------------------------------------------------------------------
  update(dt) {
    dt = Math.min(dt, 0.1);
    this.t += dt;
    const t = this.t + this.seed;

    const tgt = STATES[this.state];
    for (const k of Object.keys(this.pose)) {
      this.pose[k] = damp(this.pose[k], tgt[k], CONFIG.stateSpeed, dt);
    }

    // frame output — REUSED object: creating ~45 objects per frame
    // caused GC pauses (visible micro-stutters every few seconds)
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
    this._gestures(out, dt);           // before gaze: gazeBias
    this._microScheduler(dt);
    this._gaze(out, dt, t);
    this._blink(out, dt);
    this._mouthUpdate(out, dt, t);
    this._emotion(out, dt);
    this._groove(out, dt, t);

    this._apply(out, dt);
  }

  // 1. base pose
  _basePose(out) {
    out.bones.leftUpperArm.z += CONFIG.armDown;
    out.bones.rightUpperArm.z -= CONFIG.armDown;
    out.bones.leftUpperArm.y -= 0.06;             // a touch forward (keeps the
    out.bones.rightUpperArm.y += 0.06;            // hands off the thighs)
    out.bones.leftLowerArm.z += CONFIG.elbowBend;
    out.bones.rightLowerArm.z -= CONFIG.elbowBend;
    out.bones.leftHand.z += 0.05;
    out.bones.rightHand.z -= 0.05;
    // relaxed fingers with per-finger variation (living hands)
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
    // state posture + emotion
    const lean = this.pose.lean;
    out.bones.spine.x += lean * 0.5;
    out.bones.chest.x += lean * 0.5;
    const emoPitch = this.valence < 0 ? -this.valence * 0.07 : -this.valence * 0.02;
    out.bones.head.x += this.pose.pitch + emoPitch;
    out.bones.head.z += this.pose.tilt;
    out.bones.neck.x += (this.pose.pitch + emoPitch) * 0.5;
    out.bones.neck.z += this.pose.tilt * 0.4;
    // shoulders droop when sad
    const sad = clamp01(-this.valence);
    out.bones.leftShoulder.z += sad * 0.05;
    out.bones.rightShoulder.z -= sad * 0.05;
  }

  // 2. breathing (rhythm with slight organic irregularity)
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

  // slow weight shift (hip), every 6-18 s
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

  // 4. micro-noise
  _microNoise(out, t) {
    const a = CONFIG.noiseAmp * (0.7 + 0.6 * this.arousal);
    out.bones.head.x += wnoise(t * 0.31, this.seed + 1) * 0.016 * a;
    out.bones.head.y += wnoise(t * 0.23, this.seed + 2) * 0.028 * a;
    out.bones.head.z += wnoise(t * 0.19, this.seed + 3) * 0.012 * a;
    out.bones.neck.y += wnoise(t * 0.23, this.seed + 2) * 0.012 * a;
    out.bones.spine.y += wnoise(t * 0.11, this.seed + 4) * 0.014 * a;
    out.bones.chest.y += wnoise(t * 0.13, this.seed + 5) * 0.010 * a;
    // the arms are never 100% dead either
    out.bones.leftUpperArm.z += wnoise(t * 0.17, this.seed + 21) * 0.008 * a;
    out.bones.rightUpperArm.z -= wnoise(t * 0.15, this.seed + 22) * 0.008 * a;
    out.bones.leftHand.z += wnoise(t * 0.21, this.seed + 23) * 0.02 * a;
    out.bones.rightHand.z -= wnoise(t * 0.19, this.seed + 24) * 0.02 * a;
    if (this.state === "speaking") {
      const m = this.mouth;
      out.bones.head.x += wnoise(t * 2.1, this.seed + 6) * 0.05 * m;
      out.bones.head.y += wnoise(t * 1.7, this.seed + 7) * 0.045 * m;
    }
    // listening: very subtle micro-nod of attention (backchannel)
    if (this.state === "listening") {
      const k = clamp01(wnoise(t * 0.09, this.seed + 15) + 0.3);  // comes and goes
      out.bones.head.x += Math.sin(t * 2.6) * 0.012 * k;
    }
  }

  // 8. active gestures (multi-track)
  _gestures(out, dt) {
    const ctx = this._ctx || (this._ctx = {});
    ctx.t = this.t; ctx.seed = this.seed; ctx.arousal = this.arousal;
    ctx.valence = this.valence; ctx.mouth = this.mouth;
    // tuning mode: raw pose per event (deltas on top of the base pose)
    if (this.freezePose) {
      for (const [b, v] of Object.entries(this.freezePose)) {
        const r = out.bones[b];
        if (r) { r.x += v[0] || 0; r.y += v[1] || 0; r.z += v[2] || 0; }
      }
      return;
    }
    // tuning mode: ?gest=x&p=0.5 freezes the gesture at that progress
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
      // displaced: apply on a scratch buffer and blend with decreasing weight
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

  // 9. scheduled micro-gestures — never interrupt an in-progress gesture (soft)
  _microScheduler(dt) {
    if (CONFIG.microMin >= 1e8) return;          // capture mode (still)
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

  // 5. gaze: fast eyes (saccades), head follows with lag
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
      // after a big saccade, sometimes a blink follows (natural coupling)
      const jump = Math.abs(goal.x - this.gazeGoal.x) + Math.abs(goal.y - this.gazeGoal.y);
      if (jump > 0.3 && Math.random() < 0.35 && this.blinkAnim < 0) this.blinkAnim = 0;
      this.gazeGoal = goal;
    }
    const gx = this.gazeGoal.x + out.gazeBias.x;
    // sad → gaze slightly downward (comes from mood, not the latest sample)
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
    // the head follows a fraction of the gaze, with its own lag
    out.bones.head.y += this.headOff.x * 0.3;
    out.bones.head.x -= this.headOff.y * 0.4;
    out.bones.neck.y += this.headOff.x * 0.14;
  }

  // 3. blinking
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

  // 6. lip-sync: viseme state machine + emphasis beats on voice peaks.
  // Instead of blending the 5 vowels with noise ("jelly" mouth), ONE dominant
  // vowel is picked per syllable (~90-200 ms, Spanish frequencies) and
  // crossfaded between them; the real TTS energy drives the opening.
  _mouthUpdate(out, dt, t) {
    if (this.freezeViseme) {                 // tuning mode ?vis=aa,0.8
      const { name, w } = this.freezeViseme;
      if (out.expr[name] !== undefined) out.expr[name] = clamp01(w);
      return;
    }
    this.mouthHold += dt;
    if (this.mouthHold > 0.3) this.mouthT = 0;
    const speed = this.mouthT > this.mouth ? CONFIG.mouthAttack : CONFIG.mouthRelease;
    this.mouth = damp(this.mouth, this.mouthT, speed, dt);

    // gestural beat: when the voice "attacks" (rises sharply), sometimes emphasize
    this.beatCooldown -= dt;
    if (this.state === "speaking" && this.beatCooldown <= 0 &&
        this.mouth > 0.5 && this.mouthPrev <= 0.35 &&
        Math.random() < CONFIG.beatChance) {
      this.playGesture("m_beat");
      this.beatCooldown = 1.3 + Math.random();
    }
    this.mouthPrev = this.mouth;

    const m = this.mouth;
    // pick viseme at syllable rate; resets to open vowel during silence
    this.visTimer -= dt;
    if (m > 0.04 && this.visTimer <= 0) {
      let next = this.visCur;
      while (next === this.visCur) next = pickWeighted(VISEME_FREQ);
      this.visCur = next;
      this.visTimer = 0.09 + Math.random() * 0.11;   // 5-9 "syllables"/s
    } else if (m <= 0.04) {
      this.visCur = "aa";
      this.visTimer = 0;
    }
    // crossfade between visemes (fast but not instantaneous)
    for (const k of VISEME_KEYS) {
      this.visW[k] = damp(this.visW[k], k === this.visCur ? 1 : 0, 16, dt);
    }
    if (m < 0.01) return;
    for (const k of VISEME_KEYS) {
      // opening = energy × viseme weight; "aa" as a base so the jaw
      // also follows along on closed vowels
      const w = m * this.visW[k] * VISEME_AMP[k];
      out.expr[k] = Math.max(out.expr[k], w);
    }
    out.expr.aa = Math.max(out.expr.aa, m * 0.22);
  }

  // 7. emotion — HEADS UP: in VRoid "happy" (joy) OPENS the mouth; the
  // sustained smile uses "relaxed" (fun, closed mouth) and joy is reserved
  // for spikes. Two timescales: MOOD drifts slowly toward (valence,arousal)
  // — the face doesn't jump with every sample — and on top of that there are
  // fleeting SPIKES (sharp valence change, spontaneous micro-expressions).
  // Expressions rise fast and fade slowly, like a real face.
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
    // spontaneous micro-expressions matching the mood (the face is never a mask)
    this.exprTimer -= dt;
    if (this.exprTimer <= 0 && !this.emoPulse) {
      this.exprTimer = 7 + Math.random() * 11;
      const r = Math.random();
      if (v > 0.15) {
        // "relaxed" only: "happy" (joy) opens the mouth and looks odd at rest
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
    // while speaking, the smile backs off so it doesn't fight the visemes
    const talk = 1 - 0.65 * this.mouth;
    tgt.relaxed *= talk;
    tgt.happy *= talk;
    for (const k of Object.keys(tgt)) {
      const sp = tgt[k] > this.emo[k] ? CONFIG.exprSpeed * 1.8 : CONFIG.exprSpeed * 0.45;
      this.emo[k] = damp(this.emo[k], tgt[k], sp, dt);
      out.expr[k] = Math.max(out.expr[k], this.emo[k]);
    }
    // smiling narrows the eyes a bit (warm squint)
    const squint = this.emo.happy * 0.32 + this.emo.relaxed * 0.14;
    out.expr.blink = Math.max(out.expr.blink, clamp01(squint));
  }

  // 10. groove: a small library of dance MOVES that rotate randomly with
  // crossfade, phase-locked to the song's real beats (music pump events).
  // Each move writes bones with weight w; bounce/offX accumulate into the
  // hips POSITION (relative to hipsRest — never absolute, see header gotcha).
  // `_sw` is a "swung" wave (a second harmonic breaks the metronome feel);
  // loose hands (hand.z) and shoulder pumps everywhere sell the looseness.
  _sw(x) { return Math.sin(x) + 0.22 * Math.sin(2 * x + 1.3); }
  _mSway(out, bt, w) {                       // side-to-side sway, counterweight
    const s = this._sw(bt * 0.5);
    out.bones.hips.z += s * 0.10 * w;
    out.bones.spine.z -= s * 0.06 * w;
    out.bones.head.z += this._sw(bt * 0.5 + 1.2) * 0.08 * w;
    out.bones.head.y += Math.sin(bt * 0.25) * 0.09 * w;
    out.bones.leftShoulder.z += Math.sin(bt * 0.5 + 0.4) * 0.05 * w;
    out.bones.rightShoulder.z -= Math.sin(bt * 0.5 + 0.9) * 0.05 * w;
    out.bones.leftHand.z += Math.sin(bt + 0.5) * 0.14 * w;
    out.bones.rightHand.z += Math.sin(bt + 1.6) * 0.14 * w;
    return { bounce: Math.abs(Math.sin(bt)) * 0.35 * w, offX: 0 };
  }
  _mBob(out, bt, w) {                        // vertical bob with arm pumping
    out.bones.head.x += this._sw(bt * 2 + 0.6) * 0.08 * w;
    out.bones.leftUpperArm.z += this._sw(bt + 0.3) * 0.15 * w;
    out.bones.rightUpperArm.z -= this._sw(bt + 0.75) * 0.15 * w;
    out.bones.leftLowerArm.y -= (Math.sin(bt) * 0.5 + 0.5) * 0.5 * w;
    out.bones.rightLowerArm.y += (Math.sin(bt + 0.75) * 0.5 + 0.5) * 0.5 * w;
    out.bones.leftShoulder.z -= (Math.sin(bt) * 0.5 + 0.5) * 0.07 * w;
    out.bones.rightShoulder.z += (Math.sin(bt + 0.75) * 0.5 + 0.5) * 0.07 * w;
    out.bones.leftHand.z += Math.sin(bt * 2) * 0.16 * w;
    out.bones.rightHand.z -= Math.sin(bt * 2 + 0.8) * 0.16 * w;
    return { bounce: Math.abs(Math.sin(bt)) * 1.2 * w, offX: 0 };
  }
  _mTwist(out, bt, w) {                      // torso twist, arms trailing loose
    const s = this._sw(bt * 0.5);
    out.bones.hips.y += s * 0.06 * w;
    out.bones.spine.y += s * 0.20 * w;
    out.bones.chest.y += this._sw(bt * 0.5 - 0.5) * 0.13 * w;
    out.bones.head.y -= s * 0.15 * w;        // face stays on camera
    out.bones.leftUpperArm.y += this._sw(bt * 0.5 - 0.8) * 0.16 * w;
    out.bones.rightUpperArm.y += this._sw(bt * 0.5 - 0.8) * 0.16 * w;
    out.bones.leftHand.z += Math.sin(bt + 0.4) * 0.20 * w;
    out.bones.rightHand.z += Math.sin(bt + 1.2) * 0.20 * w;
    return { bounce: Math.abs(Math.sin(bt)) * 0.5 * w, offX: 0 };
  }
  _mStep(out, bt, w) {                       // side steps: weight shifts L/R
    const s = this._sw(bt * 0.5);
    out.bones.hips.z += s * 0.09 * w;
    out.bones.head.z -= s * 0.06 * w;
    out.bones.leftUpperArm.z += Math.sin(bt + 0.6) * 0.12 * w;
    out.bones.rightUpperArm.z -= Math.sin(bt + 0.95) * 0.12 * w;
    out.bones.leftShoulder.z += Math.sin(bt * 0.5 + 0.3) * 0.05 * w;
    out.bones.rightShoulder.z -= Math.sin(bt * 0.5 + 0.7) * 0.05 * w;
    out.bones.leftHand.z += Math.sin(bt + 1.1) * 0.15 * w;
    out.bones.rightHand.z += Math.sin(bt + 2.0) * 0.15 * w;
    return { bounce: Math.abs(Math.sin(bt)) * 0.5 * w, offX: s * 0.045 * w };
  }
  _mRaise(out, bt, w) {                      // arms up, hands waving on the beat
    const push = Math.abs(Math.sin(bt));     // hits "floor" on each beat
    out.bones.leftUpperArm.z -= (0.85 + push * 0.3) * w;    // raise = z -> 0
    out.bones.rightUpperArm.z += (0.85 + push * 0.28) * w;
    out.bones.leftLowerArm.y -= (0.25 + push * 0.15) * w;
    out.bones.rightLowerArm.y += (0.25 + push * 0.15) * w;
    out.bones.leftHand.z += Math.sin(bt + 0.2) * 0.25 * w;  // wave those hands
    out.bones.rightHand.z -= Math.sin(bt + 0.9) * 0.25 * w;
    out.bones.head.x += this._sw(bt * 2) * 0.06 * w;
    out.bones.spine.z += Math.sin(bt * 0.5) * 0.04 * w;
    return { bounce: push * 1.0 * w, offX: 0 };
  }
  _mSwing(out, bt, w) {                      // opposite arm swing + head groove
    const s = this._sw(bt * 0.5);
    out.bones.leftUpperArm.y += s * 0.35 * w;
    out.bones.rightUpperArm.y -= s * 0.35 * w;
    out.bones.leftLowerArm.y -= (s * 0.5 + 0.5) * 0.3 * w;
    out.bones.rightLowerArm.y += (-s * 0.5 + 0.5) * 0.3 * w;
    out.bones.leftHand.z += Math.sin(bt * 0.5 + 1.4) * 0.22 * w;
    out.bones.rightHand.z -= Math.sin(bt * 0.5 + 2.1) * 0.22 * w;
    out.bones.head.z += this._sw(bt * 0.5 + 0.9) * 0.07 * w;
    out.bones.spine.z += s * 0.05 * w;
    return { bounce: Math.abs(Math.sin(bt)) * 0.6 * w, offX: 0 };
  }

  _groove(out, dt, t) {
    this.groove = damp(this.groove, this.pose.groove * CONFIG.grooveAmp, 1.2, dt);
    const g = this.groove;
    if (g < 0.01) {
      if (this.hipsRest) this.nodes.hips.position.copy(this.hipsRest);
      return;
    }
    const MOVES = [this._mSway, this._mBob, this._mTwist,
                   this._mStep, this._mRaise, this._mSwing];
    // move planner: crossfade to a new random move every 6-11 s.
    // Only switch once the previous crossfade has fully landed (switching
    // mid-fade dropped the old move's residual weight in one frame).
    this.moveTimer -= dt;
    if (this.moveTimer <= 0) {
      if (this.moveMix < 0.97) {
        this.moveTimer = 0.5;
      } else {
        this.moveA = this.moveB;
        this.moveMix = 0;
        let nxt = Math.floor(Math.random() * MOVES.length);
        if (nxt === this.moveA) nxt = (nxt + 1) % MOVES.length;
        this.moveB = nxt;
        this.moveTimer = 6 + Math.random() * 5;
      }
    }
    this.moveMix = damp(this.moveMix, 1, 1.1, dt);

    // dance clock in BEATS: follows the estimated tempo; the phase correction
    // from real onsets is spread over ~0.4 s (no jumps in the oscillators).
    const shift = this.phaseErr * Math.min(1, 2.5 * dt);
    this.beatPhase += dt * this.bpm / 60 + shift;
    this.phaseErr -= shift;
    const bt = this.beatPhase * Math.PI;
    // intensity: damped toward the song's energy envelope (raw musicRms at
    // 5 Hz flickered the amplitude of every limb), plus a slow organic
    // wobble so no two bars are equal
    const eGoal = (this.t - this.lastRmsT < 3) ? this.energyGoal : 0.7;
    this.musicEnergy = damp(this.musicEnergy, eGoal, 2.2, dt);
    const wobble = 1 + wnoise(t * 0.13, this.seed + 21) * 0.18;
    const amp = g * (0.4 + 0.9 * this.musicEnergy) * wobble;

    const wA = (1 - this.moveMix) * amp, wB = this.moveMix * amp;
    const a = MOVES[this.moveA].call(this, out, bt, wA);
    const b = MOVES[this.moveB].call(this, out, bt, wB);

    // beat accent: the whole body pops on each detected onset — head nod,
    // shoulder shrug, a tiny arm lift, and extra bounce. beatPulse has an
    // instant attack (that IS the accent) but the pose uses `pop`, which
    // rises in ~70 ms: snappy to the eye, no single-frame step.
    this.beatPulse *= Math.exp(-3.5 * dt);
    this.pop = damp(this.pop, this.beatPulse, 14, dt);
    const pop = this.pop;
    out.bones.head.x += pop * 0.05 * g;
    out.bones.leftShoulder.z -= pop * 0.05 * g;
    out.bones.rightShoulder.z += pop * 0.05 * g;
    out.bones.leftUpperArm.z -= pop * 0.08 * g;    // lift = z -> 0
    out.bones.rightUpperArm.z += pop * 0.08 * g;
    if (pop > 0.85 && Math.random() < 0.02) {
      this.emoPulse = { k: "happy", w: 0.45, t: 0 };
    }
    if (this.hipsRest) {
      const bounce = (a.bounce + b.bounce + pop * 0.8) * g + out.hipsBounce;
      this.nodes.hips.position.y = this.hipsRest.y - bounce * 0.02;
      this.nodes.hips.position.x = this.hipsRest.x + (a.offX + b.offX) * g;
    }
    out.expr.relaxed = Math.max(out.expr.relaxed, 0.3 * g);
    out.expr.happy = Math.max(out.expr.happy, (0.15 + 0.25 * pop) * g);
  }

  // dumps the frame onto the bones and expressions
  _apply(out, dt) {
    for (const b of BONES) {
      const n = this.nodes[b];
      if (!n) continue;
      const r = out.bones[b];
      const sp = LAG_SPEED[b];
      if (sp && !this.freezePose && !this.freezeGesture) {
        // follow-through: chases the target with the bone's own lag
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
    // only expressions that EXIST on the model (no try/catch every frame)
    for (const name of this.exprOk) {
      this.expr.setValue(name, clamp01(out.expr[name]));
    }
  }
}
