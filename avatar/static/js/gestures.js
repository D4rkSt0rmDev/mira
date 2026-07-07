/**
 * Mira's procedural gesture library.
 *
 * Each gesture is a parametric clip: a function apply(p, out, ctx) that
 * receives progress p ∈ [0,1] and writes ADDITIVE deltas onto the frame's pose
 * (out.bones.<bone>.{x,y,z} in radians, out.expr.<expression> in 0-1 weights).
 * There are no recorded keyframes: it's all curves following animation
 * principles (anticipation, easing, overshoot, follow-through, decay).
 *
 * Normalized three-vrm rig conventions (verified BY CAPTURE):
 *   - arm down (rest):         left z=+1.12 · right z=-1.12  (0 = T-pose)
 *   - raise arm sideways:      left z→0 (subtract) · right z→0 (add)
 *   - arm forward:             upperArm.y  (left −, right +)
 *   - elbow flexion:           lowerArm.y  (left −, right +)  → hand toward the
 *     CENTER of the body (>2 rad alone buries it in the chest)
 *   - raise the forearm:       lowerArm.z  (left −, right +)  → hand up
 *   - HAND TO FACE:            lowerArm.y ≈2.2 + lowerArm.z ≈1.1-1.3
 *     + upperArm.y ≈0.8 (chin/mouth/forehead depending on proportion; see think/kiss)
 *   - palm forward:            hand.x −  ·  flexion toward the body: hand.x +
 *   - wrist wave:              hand.z (the waving axis)
 *   - OPPOSITE SIGNS for torso/head! spine/chest x+ = BACKWARD (arching), but
 *     head/neck x+ = DOWN (nodding). Verified by capture: the bow with
 *     spine.x + tipped Mira backward with her chin in the air.
 *   - "happy" (VRoid's joy) OPENS THE MOUTH: a sustained smile = relaxed (fun),
 *     happy only as a brief accent (<0.35)
 *   - track: "head" | "arms" | "body" | "full" — gestures on different tracks
 *     can overlap; "full" displaces all of them (with a crossfade, not a cut).
 */

// ---- curves ------------------------------------------------------------------
export const easeIO = (p) => p * p * (3 - 2 * p);              // smoothstep
export const easeOutBack = (p) => {                             // soft overshoot
  const c = 1.70158, q = p - 1;
  return 1 + (c + 1) * q * q * q + c * q * q;
};
export const bell = (p) => Math.sin(Math.PI * p);               // 0→1→0
// envelope: rises over `a`, holds, falls over `r` (smoothstep on both)
export const env = (p, a = 0.2, r = 0.28) =>
  easeIO(Math.min(p / a, 1)) * easeIO(Math.min((1 - p) / r, 1));
// decaying oscillation (for waves, laughs, head shakes)
const wob = (p, cycles, decay = 1.6) =>
  Math.sin(p * Math.PI * 2 * cycles) * Math.pow(1 - p, decay);
// anticipation: small pullback before the main movement
const antic = (p, k = 0.14) =>
  p < k ? -easeIO(p / k) * 0.35 : easeOutBack((p - k) / (1 - k));

const clamp01 = (v) => Math.min(1, Math.max(0, v));

// fingers: the base pose leaves them half-curled; these helpers open them
// (extended palm, wave) or close them (fist). Sign: curl right = −z, left = +z.
const FINGERS = ["Thumb", "Index", "Middle", "Ring", "Little"];
const SEGS = ["Proximal", "Intermediate", "Distal"];
export function openHand(out, side, e, k = 0.34) {
  const s = side === "right" ? 1 : -1;
  for (const f of FINGERS) {
    for (const seg of SEGS) {
      const b = out.bones[side + f + seg];
      if (b) b.z += s * e * (f === "Thumb" ? k * 0.35 : k);
    }
  }
}
export function closeFist(out, side, e, k = 1.0) {
  const s = side === "right" ? -1 : 1;
  for (const f of FINGERS) {
    for (const seg of SEGS) {
      const b = out.bones[side + f + seg];
      if (b) b.z += s * e * (f === "Thumb" ? k * 0.3 : k);
    }
  }
}

// ================================================================================
// MAIN GESTURES (triggered by events, text, or states)
// ================================================================================
export const GESTURES = {

  // TUNING ONLY: explores the right wrist's axes with the arm raised
  // (freeze with p: .1 hand.x+ · .3 hand.x− · .5 hand.y+ · .7 hand.y− · .9 hand.z+)
  t_wrist: {
    dur: 1, track: "arms",
    apply(p, out) {
      out.bones.rightUpperArm.z += 0.95;
      out.bones.rightUpperArm.y += 0.15;
      out.bones.rightLowerArm.z += 1.25;
      for (const f of ["Thumb", "Index", "Middle", "Ring", "Little"]) {
        for (const seg of ["Proximal", "Intermediate", "Distal"]) {
          const b = out.bones["right" + f + seg];
          if (b) b.z += 0.35;                            // fingers extended
        }
      }
      const v = 0.7;
      if (p < 0.2) out.bones.rightHand.x += v;
      else if (p < 0.4) out.bones.rightHand.x -= v;
      else if (p < 0.6) out.bones.rightHand.y += v;
      else if (p < 0.8) out.bones.rightHand.y -= v;
      else out.bones.rightHand.z += v;
    },
  },

  // Wave with the right hand: anticipation, raises the arm, 3 decaying wrist
  // waves, a smile, and returns with follow-through.
  wave: {
    dur: 3.0, track: "arms",
    apply(p, out) {
      const e = env(p, 0.22, 0.3);
      const a = antic(Math.min(p / 0.35, 1));            // rise with a pullback
      out.bones.rightUpperArm.z += e * a * 0.95;         // -1.12 → ~-0.2 (nearly horizontal)
      out.bones.rightUpperArm.y += e * 0.15;             // a touch forward
      out.bones.rightLowerArm.z += e * 1.25;             // elbow: hand goes UP
      out.bones.rightHand.x -= e * 0.3;                  // palm FORWARD (verified)
      openHand(out, "right", e);                         // fingers extended
      const w = wob(clamp01((p - 0.3) / 0.55), 2.6, 1.2);
      out.bones.rightHand.z += e * w * 0.5;              // the wrist waves (z axis = swing)
      out.bones.rightLowerArm.z += e * w * 0.12;         // the forearm follows along
      out.bones.chest.z -= e * 0.05;                     // the torso counterbalances
      out.bones.spine.z -= e * 0.03;
      out.bones.rightShoulder.z += e * 0.12;             // the shoulder rises with the arm
      out.bones.head.z -= e * 0.08;                      // tilts the head
      out.bones.head.y += e * 0.05;
      // smile with "fun" (closed mouth); joy only as an accent (joy OPENS the mouth)
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.5);
      out.expr.happy = Math.max(out.expr.happy, e * 0.15);
    },
  },

  // Single soft nod, with the chest joining in (not just the neck).
  nod: {
    dur: 0.9, track: "head",
    apply(p, out) {
      const n = bell(easeIO(p));
      out.bones.head.x += n * 0.22;
      out.bones.neck.x += n * 0.09;
      out.bones.chest.x -= n * 0.03;                     // the chest joins in (x- = forward)
      out.expr.blink = Math.max(out.expr.blink, bell(clamp01((p - 0.15) / 0.5)) * 0.5);
      out.expr.relaxed = Math.max(out.expr.relaxed, n * 0.25);
    },
  },

  // Enthusiastic double nod ("¡sí!").
  nod2: {
    dur: 1.3, track: "head",
    apply(p, out) {
      const e = env(p, 0.12, 0.2);
      out.bones.head.x += Math.abs(Math.sin(p * Math.PI * 2)) * e * 0.2;
      out.bones.neck.x += Math.abs(Math.sin(p * Math.PI * 2)) * e * 0.07;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.35);
    },
  },

  // Soft head shake, 2.5 decaying cycles.
  shake: {
    dur: 1.3, track: "head",
    apply(p, out) {
      const e = env(p, 0.15, 0.25);
      out.bones.head.y += wob(p, 2.5, 1.4) * e * 0.24;
      out.bones.neck.y += wob(p, 2.5, 1.4) * e * 0.08;
    },
  },

  // Sustained curious tilt (ear toward whoever's talking).
  tilt: {
    dur: 2.4, track: "head",
    apply(p, out) {
      const e = env(p, 0.25, 0.3);
      out.bones.head.z += e * 0.18;
      out.bones.head.x -= e * 0.04;
      out.bones.neck.z += e * 0.07;
      if (out.gazeBias) out.gazeBias.y += e * 0.12;      // eyes attentive to the camera
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.35);  // curious half-smile
    },
  },

  // Shrug ("I don't know"): clavicles up, forearms up at the
  // sides with palms forward (elbow in z: verified by capture, y
  // flexion bent the arms INWARD into the torso).
  shrug: {
    dur: 2.2, track: "full",
    apply(p, out) {
      const e = env(p, 0.2, 0.32);
      out.bones.leftShoulder.z -= e * 0.30;              // clavicles up
      out.bones.rightShoulder.z += e * 0.25;             // (asymmetry: more human)
      out.bones.leftUpperArm.z -= e * 0.15;              // arms separate a bit
      out.bones.rightUpperArm.z += e * 0.15;
      out.bones.leftLowerArm.z -= e * 1.55;              // forearms up, at the sides
      out.bones.rightLowerArm.z += e * 1.55;
      out.bones.leftLowerArm.y -= e * 0.15;
      out.bones.rightLowerArm.y += e * 0.15;
      out.bones.leftHand.x -= e * 0.3;                   // palms forward-up
      out.bones.rightHand.x -= e * 0.3;
      openHand(out, "left", e);
      openHand(out, "right", e);
      out.bones.head.z += e * 0.1;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.5);
    },
  },

  // Thinking: right hand toward the chin, head tilted TOWARD the hand.
  // Values verified by capture: a strong y-fold brings the hand toward the
  // center, the z-fold gives it height (y-fold alone just buried it in the chest).
  think: {
    dur: 3.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.22, 0.25);
      out.bones.rightUpperArm.y += e * 0.7;              // arm forward
      out.bones.rightUpperArm.z += e * 0.42;             // elbow away from the torso
      out.bones.rightLowerArm.y += e * 2.15;             // hand toward the chin…
      out.bones.rightLowerArm.z += e * 1.15;             // …with height
      out.bones.rightHand.x -= e * 0.25;
      out.bones.rightHand.z += e * 0.1;
      out.bones.head.z += e * 0.16;                      // the head leans into the hand
      out.bones.head.x += e * 0.08;
      out.bones.neck.z += e * 0.06;
      out.bones.spine.x -= e * 0.02;
    },
  },

  // Excitement: two little bounces with fists half-raised.
  excited: {
    dur: 1.7, track: "full",
    apply(p, out) {
      const e = env(p, 0.15, 0.25);
      const b = Math.abs(Math.sin(p * Math.PI * 3));
      const b2 = Math.abs(Math.sin(p * Math.PI * 3 - 0.5));  // the other fist, offbeat
      out.bones.leftUpperArm.z -= e * 0.3;
      out.bones.rightUpperArm.z += e * 0.3;
      out.bones.leftLowerArm.z -= e * (1.75 + b2 * 0.12);    // fists up (elbow in z)
      out.bones.rightLowerArm.z += e * (1.85 + b * 0.12);
      closeFist(out, "left", e);                             // actual fists
      closeFist(out, "right", e);
      out.bones.chest.x -= e * b * 0.045;                // little bounce
      out.bones.head.x -= e * b * 0.06;
      if (out.hipsBounce !== undefined) out.hipsBounce += e * b * 0.012;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.45);
      out.expr.happy = Math.max(out.expr.happy, e * 0.3);
    },
  },

  // Laugh: head back, shoulders shaking, mouth pulsing.
  laugh: {
    dur: 2.4, track: "full",
    apply(p, out) {
      const e = env(p, 0.18, 0.3);
      out.bones.head.x -= e * 0.16;                      // head back
      out.bones.spine.x -= e * 0.04;
      const sh = Math.sin(p * Math.PI * 2 * 4.5) * e * 0.06 * (1 - p * 0.5);
      out.bones.leftShoulder.z -= Math.abs(sh);
      out.bones.rightShoulder.z += Math.abs(sh);
      out.bones.chest.x += sh * 0.5;                     // laughter hiccup
      out.bones.leftLowerArm.z -= e * 0.35 + Math.abs(sh) * 1.2;  // arms with life:
      out.bones.rightLowerArm.z += e * 0.35 + Math.abs(sh) * 1.2; // bounce with the laugh
      out.bones.leftHand.z += sh * 0.8;
      out.bones.rightHand.z -= sh * 0.8;
      out.expr.happy = Math.max(out.expr.happy, e * 0.9);
      out.expr.aa = Math.max(out.expr.aa, (0.3 + Math.abs(sh) * 4) * e * 0.5);
    },
  },

  // Short, gentle bow.
  bow: {
    dur: 1.9, track: "body",
    apply(p, out) {
      const e = env(p, 0.3, 0.35);
      out.bones.spine.x -= e * 0.3;                      // WATCH OUT! spine/chest x+ = BACKWARD
      out.bones.chest.x -= e * 0.2;                      // (verified: + would tip her over)
      out.bones.head.x += e * 0.25;                      // head x+ = down (opposite sign)
      out.bones.leftUpperArm.z += e * 0.08;              // arms tucked in
      out.bones.rightUpperArm.z -= e * 0.08;
      out.bones.leftUpperArm.y -= e * 0.12;              // hands a bit forward
      out.bones.rightUpperArm.y += e * 0.12;
      out.expr.blink = Math.max(out.expr.blink, e * 0.6);      // polite eyes
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.4);
    },
  },

  // Stretch: arms up, back arched, eyes closed; releases with a drop.
  stretch: {
    dur: 3.6, track: "full",
    apply(p, out) {
      const e = env(p, 0.3, 0.3);
      out.bones.leftUpperArm.z -= e * 1.7;               // arms up
      out.bones.rightUpperArm.z += e * 1.7;
      out.bones.leftLowerArm.z -= e * 0.25;
      out.bones.rightLowerArm.z += e * 0.25;
      out.bones.spine.x += e * 0.09;                     // back arched (spine x+ = backward)
      out.bones.chest.x += e * 0.07;
      out.bones.head.x -= e * 0.12;
      openHand(out, "left", e, 0.3);                     // fingers stretch too
      openHand(out, "right", e, 0.3);
      out.expr.blink = Math.max(out.expr.blink, e * 0.85);
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.6);
    },
  },

  // Sigh: deep inhale (chest rises), shoulders drop on release.
  sigh: {
    dur: 2.8, track: "body",
    apply(p, out) {
      const inh = easeIO(Math.min(p / 0.4, 1));          // inhale
      const exh = p > 0.45 ? easeIO((p - 0.45) / 0.55) : 0;   // exhale
      const chest = inh * (1 - exh);
      out.bones.chest.x += chest * 0.05;                 // chest swells (chest x+ = backward)
      out.bones.upperChest.x += chest * 0.04;
      out.bones.leftShoulder.z -= chest * 0.06 - exh * 0.07;  // ACTUALLY drop on release
      out.bones.rightShoulder.z += chest * 0.06 - exh * 0.07;
      out.bones.head.x += exh * 0.09 * (1 - p * 0.6);         // head droops a bit
      out.bones.spine.x -= exh * 0.03;                        // sinks forward
      out.expr.relaxed = Math.max(out.expr.relaxed, bell(p) * 0.4);
      out.expr.sad = Math.max(out.expr.sad, exh * (1 - p) * 0.3);  // hint on exhale
    },
  },

  // Look around calmly (the gaze leads, the head follows).
  lookaround: {
    dur: 3.4, track: "head",
    apply(p, out) {
      const e = env(p, 0.2, 0.2);
      const sweep = Math.sin(p * Math.PI * 2 * 0.75);    // left → right → center
      out.bones.head.y += e * sweep * 0.35;
      out.bones.neck.y += e * sweep * 0.12;
      out.bones.head.x -= e * 0.03;
      if (out.gazeBias) { out.gazeBias.x += e * sweep * 0.5; }
      // blink when switching sides (people blink on big saccades)
      const turn = Math.pow(1 - Math.abs(sweep), 3);
      out.expr.blink = Math.max(out.expr.blink, e * turn * 0.7);
    },
  },

  // Affection: hands together at the chest, tilt, warm smile.
  love: {
    dur: 2.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.25, 0.3);
      out.bones.leftUpperArm.y -= e * 0.68;              // arms forward
      out.bones.rightUpperArm.y += e * 0.73;             // (one hand a bit higher)
      out.bones.leftUpperArm.z += e * 0.25;              // tucked against the body
      out.bones.rightUpperArm.z -= e * 0.25;
      out.bones.leftLowerArm.y -= e * 2.0;               // hands to the chest
      out.bones.rightLowerArm.y += e * 2.15;
      out.bones.leftHand.x += e * 0.45;                  // flexed wrists
      out.bones.rightHand.x += e * 0.45;                 // (hands, not claws)
      out.bones.leftHand.z -= e * 0.1;
      out.bones.rightHand.z += e * 0.1;
      out.bones.head.z += e * 0.12;
      out.bones.head.x += e * 0.05;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.7);
      out.expr.happy = Math.max(out.expr.happy, e * 0.15);
    },
  },

  // Sleepy nod (for warmup / nighttime goodbyes).
  sleepy: {
    dur: 3.2, track: "head",
    apply(p, out) {
      const e = env(p, 0.3, 0.3);
      out.bones.head.x += e * (0.12 + Math.sin(p * Math.PI * 2) * 0.05);
      out.bones.head.z += e * 0.05;                      // droops a bit to the side
      out.expr.blink = Math.max(out.expr.blink, e * 0.75);
      // mini-yawn halfway through the nod
      out.expr.aa = Math.max(out.expr.aa, bell(clamp01((p - 0.35) / 0.4)) * 0.3);
    },
  },

  // Wink with a smile (model's right eye) — flirty.
  wink: {
    dur: 1.4, track: "head",
    apply(p, out) {
      const e = env(p, 0.18, 0.3);
      out.expr.blinkRight = Math.max(out.expr.blinkRight, e);
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.5);
      out.bones.head.z -= e * 0.09;
      out.bones.head.y += e * 0.05;
    },
  },

  // Blow a kiss: hand to the lips ("ou"), then extends the arm.
  kiss: {
    dur: 2.6, track: "full",
    apply(p, out) {
      const hold = env(Math.min(p / 0.55, 1), 0.3, 0.35);   // hand on the mouth
      const send = p > 0.5 ? easeIO(Math.min((p - 0.5) / 0.28, 1)) *
                             easeIO(Math.min((1 - p) / 0.2, 1)) : 0;
      out.bones.rightUpperArm.y += hold * 0.9 + send * 0.2;
      out.bones.rightUpperArm.z += hold * 0.5;
      out.bones.rightLowerArm.y += hold * 2.3 - send * 1.1;   // from the mouth outward
      out.bones.rightLowerArm.z += hold * 1.1 + send * 0.5;
      out.bones.rightHand.x -= send * 0.3;                    // palm forward on release
      openHand(out, "right", send, 0.3);
      out.bones.head.z += (hold - send) * 0.08;
      out.bones.head.x -= send * 0.05;
      out.expr.ou = Math.max(out.expr.ou, hold * 0.85);
      out.expr.blinkLeft = Math.max(out.expr.blinkLeft, send);  // wink as she sends it
      out.expr.relaxed = Math.max(out.expr.relaxed, send * 0.6);
    },
  },

  // Celebrate: arms up in a V with a little bounce.
  celebrate: {
    dur: 2.2, track: "full",
    apply(p, out) {
      const e = env(p, 0.18, 0.3);
      const e2 = env(clamp01((p - 0.045) / 0.955), 0.18, 0.3);  // left arm with lag
      const b = Math.abs(Math.sin(p * Math.PI * 2.5));
      out.bones.leftUpperArm.z -= e2 * 1.75;             // arms up in a V
      out.bones.rightUpperArm.z += e * 1.85;             // (not exactly in sync)
      out.bones.leftLowerArm.z -= e * 0.2;
      out.bones.rightLowerArm.z += e * 0.2;
      out.bones.head.x -= e * 0.1;
      out.bones.chest.x -= e * 0.05;
      openHand(out, "left", e, 0.28);
      openHand(out, "right", e, 0.28);
      if (out.hipsBounce !== undefined) out.hipsBounce += e * b * 0.015;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.5);
      out.expr.happy = Math.max(out.expr.happy, e * 0.35);
    },
  },

  // Point forward (at the camera) with the right index finger.
  point: {
    dur: 2.0, track: "arms",
    apply(p, out) {
      const e = env(p, 0.22, 0.3);
      out.bones.rightUpperArm.y += e * 1.05;             // arm forward (at the camera)
      out.bones.rightUpperArm.z += e * 0.55;             // (0.9 opened it out sideways)
      out.bones.rightLowerArm.y += e * 0.35;
      out.bones.rightLowerArm.z += e * 0.3;              // forearm with height
      out.bones.rightHand.x -= e * 0.35;                 // firm wrist (doesn't droop)
      // index extended (compensates for the base curl), the rest WELL closed
      for (const seg of ["Proximal", "Intermediate", "Distal"]) {
        out.bones["rightIndex" + seg].z += e * 0.45;     // extends (base curl ~-0.3)
        out.bones["rightMiddle" + seg].z -= e * 0.75;    // closes
        out.bones["rightRing" + seg].z -= e * 0.75;
        out.bones["rightLittle" + seg].z -= e * 0.75;
      }
      out.bones.head.x -= e * 0.03;
      out.bones.head.x += bell(clamp01((p - 0.25) / 0.4)) * 0.05;  // emphasis nod
    },
  },

  // Yawn: hand to the mouth, head back, mouth wide open, eyes closed.
  yawn: {
    dur: 3.4, track: "full",
    apply(p, out) {
      const e = env(p, 0.3, 0.35);
      out.bones.rightUpperArm.y += e * 0.85;
      out.bones.rightUpperArm.z += e * 0.45;
      out.bones.rightLowerArm.y += e * 2.2;              // hand covers the mouth
      out.bones.rightLowerArm.z += e * 0.95;             // (to the mouth, not the temple)
      out.bones.head.x -= e * 0.14;                      // head back
      out.bones.spine.x -= e * 0.04;
      out.expr.aa = Math.max(out.expr.aa, e * 0.9);
      out.expr.blink = Math.max(out.expr.blink, e * 0.9);
      // at the end, a sleepy head droop
      const droop = p > 0.75 ? easeIO((p - 0.75) / 0.25) : 0;
      out.bones.head.x += droop * 0.1;
    },
  },

  // Surprise: head back + hands open at the sides + "oh".
  surprise: {
    dur: 1.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.1, 0.35);                       // FAST entry
      out.bones.head.x -= e * 0.14;
      out.bones.spine.x += e * 0.06;                     // pulls back (spine x+ = backward)
      out.bones.leftUpperArm.z -= e * 0.35;              // hands open, upward
      out.bones.rightUpperArm.z += e * 0.35;
      out.bones.leftLowerArm.z -= e * 1.3;               // (elbow in z, not inward)
      out.bones.rightLowerArm.z += e * 1.3;
      out.bones.leftHand.x -= e * 0.3;                   // palms forward
      out.bones.rightHand.x -= e * 0.3;
      openHand(out, "left", e);                          // fingers open (¡oh!)
      openHand(out, "right", e);
      out.expr.oh = Math.max(out.expr.oh, e * 0.8);
      out.expr.surprised = Math.max(out.expr.surprised, e);   // if the model has it
    },
  },

  // Soft facepalm: hand to the forehead, head down.
  facepalm: {
    dur: 2.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.25, 0.3);
      out.bones.rightUpperArm.y += e * 0.95;
      out.bones.rightUpperArm.z += e * 0.55;
      out.bones.rightLowerArm.y += e * 2.35;             // hand to the forehead
      out.bones.rightLowerArm.z += e * 1.25;             // (height verified)
      out.bones.rightHand.x += e * 0.2;                  // palm toward the face
      out.bones.head.x += e * 0.16;                      // head drops into the hand
      out.bones.spine.x -= e * 0.04;                     // sinks (x- = forward)
      out.expr.blink = Math.max(out.expr.blink, e * 0.7);
      out.expr.sad = Math.max(out.expr.sad, e * 0.3);
    },
  },

  // "No-no" with the index finger: forearm up, finger wagging.
  nono: {
    dur: 2.0, track: "arms",
    apply(p, out) {
      const e = env(p, 0.2, 0.28);
      out.bones.rightUpperArm.z += e * 0.25;             // elbow tucked against the body
      out.bones.rightUpperArm.y += e * 0.3;              // a bit forward
      out.bones.rightLowerArm.z += e * 1.95;             // forearm nicely vertical
      out.bones.rightLowerArm.y += e * 0.7;
      out.bones.rightHand.x -= e * 0.3;                  // palm forward
      out.bones.rightHand.z += e * wob(p, 3, 1.1) * 0.4; // the finger says no-no
      for (const seg of ["Proximal", "Intermediate", "Distal"]) {
        out.bones["rightIndex" + seg].z += e * 0.45;
        out.bones["rightMiddle" + seg].z -= e * 0.5;
        out.bones["rightRing" + seg].z -= e * 0.5;
        out.bones["rightLittle" + seg].z -= e * 0.5;
      }
      out.bones.head.y += e * wob(p, 3, 1.1) * 0.06;     // the head follows along
    },
  },

  // Offered hug: arms open toward the camera, palms up,
  // warm smile (pose found by capture — see p_loveB).
  hug: {
    dur: 3.0, track: "full",
    apply(p, out) {
      const e = env(p, 0.28, 0.3);
      out.bones.leftUpperArm.y -= e * 0.35;
      out.bones.rightUpperArm.y += e * 0.35;
      out.bones.leftUpperArm.z += e * -0.1;
      out.bones.rightUpperArm.z += e * 0.1;
      out.bones.leftLowerArm.y -= e * 1.0;
      out.bones.rightLowerArm.y += e * 1.0;
      out.bones.leftLowerArm.z -= e * 1.3;
      out.bones.rightLowerArm.z += e * 1.3;
      out.bones.leftHand.x += e * 0.5;                   // palmas arriba, abiertas
      out.bones.rightHand.x += e * 0.5;
      out.bones.leftHand.z -= e * 0.2;
      out.bones.rightHand.z += e * 0.2;
      openHand(out, "left", e, 0.3);
      openHand(out, "right", e, 0.3);
      out.bones.head.z += e * 0.08;                      // ladeo tierno
      out.bones.spine.x -= e * 0.03;                     // se ofrece un poquito (x- = adelante)
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.7);
      out.expr.happy = Math.max(out.expr.happy, e * 0.15);
    },
  },

  // Timidez: mirada abajo, cabeza ladeada, manos juntitas delante.
  shy: {
    dur: 3.0, track: "full",
    apply(p, out) {
      const e = env(p, 0.3, 0.3);
      out.bones.head.x += e * 0.15;                      // mirada baja
      out.bones.head.z += e * 0.11;
      out.bones.leftUpperArm.y -= e * 0.3;               // manos juntitas delante
      out.bones.rightUpperArm.y += e * 0.3;
      out.bones.leftUpperArm.z += e * 0.1;
      out.bones.rightUpperArm.z -= e * 0.1;
      out.bones.leftLowerArm.y -= e * 1.35;              // hands come together at the center
      out.bones.rightLowerArm.y += e * 1.35;             // (1.05 was left sitting on the hips)
      out.bones.leftLowerArm.z -= e * 0.22;              // a touch of height
      out.bones.rightLowerArm.z += e * 0.22;
      out.bones.leftHand.x += e * 0.25;                  // soft wrists, not claws
      out.bones.rightHand.x += e * 0.25;
      out.bones.spine.z += Math.sin(p * Math.PI * 2) * e * 0.02;  // shy sway
      if (out.gazeBias) out.gazeBias.y -= e * 0.35;      // eyes down
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.55);
    },
  },
};

// ================================================================================
// MICRO-GESTOS (fidgets): sutiles, el planificador los dispara solo
// ================================================================================
export const MICRO = {

  // vistazo al lado y de vuelta
  m_glance: {
    dur: 1.9, track: "head",
    apply(p, out, ctx) {
      const side = (ctx.seed * 7) % 1 > 0.5 ? 1 : -1;
      const e = env(p, 0.2, 0.35);
      if (out.gazeBias) { out.gazeBias.x += e * side * 0.4; out.gazeBias.y += e * 0.1; }
      out.bones.head.y += e * side * 0.07;
    },
  },

  // roll suave de hombros
  m_shoulders: {
    dur: 1.7, track: "body",
    apply(p, out) {
      const e = bell(p);
      out.bones.leftShoulder.z -= e * 0.09;
      out.bones.rightShoulder.z += e * 0.09;
      out.bones.chest.x -= e * 0.015;
    },
  },

  // one deep breath (breaks the regularity of the base cycle)
  m_breath: {
    dur: 2.9, track: "body",
    apply(p, out) {
      const e = bell(easeIO(p));
      out.bones.chest.x += e * 0.035;                    // chest swells (x+ = backward)
      out.bones.upperChest.x += e * 0.028;
      out.bones.leftShoulder.z -= e * 0.04;
      out.bones.rightShoulder.z += e * 0.04;
    },
  },

  // subtle wrist twist (hands never dead)
  m_wrist: {
    dur: 1.6, track: "arms",
    apply(p, out) {
      const e = bell(p);
      out.bones.leftHand.z += e * Math.sin(p * Math.PI * 3) * 0.22;
      out.bones.rightHand.z -= e * Math.sin(p * Math.PI * 3 + 0.7) * 0.22;
      out.bones.leftLowerArm.y -= e * 0.12;              // the forearm follows along
      out.bones.rightLowerArm.y += e * 0.12;             // (0.12 alone was invisible)
    },
  },

  // straightening the posture (like someone repositioning themselves)
  m_spine: {
    dur: 2.1, track: "body",
    apply(p, out) {
      const e = bell(easeIO(p));
      out.bones.spine.x += e * 0.03;                     // straightens up (spine x+ = backward)
      out.bones.chest.x += e * 0.02;
      out.bones.head.x -= e * 0.025;
    },
  },

  // media sonrisa que aparece y se va (fun = boca cerrada)
  m_smile: {
    dur: 2.6, track: "head",
    apply(p, out) {
      out.expr.relaxed = Math.max(out.expr.relaxed, bell(easeIO(p)) * 0.4);
    },
  },

  // micro head sway (mentally listening to music)
  m_headsway: {
    dur: 2.3, track: "head",
    apply(p, out) {
      const e = env(p, 0.3, 0.3);
      out.bones.head.z += Math.sin(p * Math.PI * 2) * e * 0.05;
    },
  },

  // "beat" while speaking: small forearm + head pulse (emphasis)
  m_beat: {
    dur: 0.75, track: "arms",
    apply(p, out, ctx) {
      const e = bell(easeIO(p));
      const side = (ctx.seed * 13) % 1 > 0.35 ? "right" : "left";
      const s = side === "right" ? 1 : -1;
      out.bones[side + "LowerArm"].y += s * e * 0.45;
      out.bones[side + "UpperArm"].y += s * e * 0.1;
      out.bones.head.x += e * 0.035;
    },
  },

  // double beat: both hands open up a bit ("you see?")
  m_beat2: {
    dur: 1.0, track: "arms",
    apply(p, out) {
      const e = bell(easeIO(p));
      out.bones.leftLowerArm.y -= e * 0.55;
      out.bones.rightLowerArm.y += e * 0.55;
      out.bones.leftHand.z -= e * 0.15;
      out.bones.rightHand.z += e * 0.15;
    },
  },

  // the fingers "play" (gentle drumming, hands never dead)
  m_fingers: {
    dur: 2.2, track: "arms",
    apply(p, out) {
      const e = env(p, 0.25, 0.25);
      for (const [i, f] of ["Index", "Middle", "Ring", "Little"].entries()) {
        const w = Math.sin(p * Math.PI * 2 * 2.5 - i * 0.9) * 0.32 * e;  // (0.14 invisible)
        for (const seg of ["Proximal", "Intermediate"]) {
          out.bones["right" + f + seg].z -= Math.max(0, w);
          out.bones["left" + f + seg].z += Math.max(0, -w);
        }
      }
    },
  },

  // shy downward glance with a little smile (for the romantic persona)
  m_shy: {
    dur: 2.4, track: "head",
    apply(p, out) {
      const e = env(p, 0.3, 0.35);
      if (out.gazeBias) out.gazeBias.y -= e * 0.3;
      out.bones.head.x += e * 0.06;
      out.bones.head.z += e * 0.06;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.45);
    },
  },
};

// scheduler: which micro-gestures fit each state (with weights)
const MICRO_BY_STATE = {
  idle:      [["m_glance", 3], ["m_shoulders", 2], ["m_breath", 3], ["m_wrist", 2],
              ["m_spine", 2], ["m_smile", 2], ["m_headsway", 1], ["m_fingers", 2],
              ["m_shy", 1]],
  listening: [["m_smile", 3], ["m_breath", 2], ["m_headsway", 1], ["m_shy", 1]],
  thinking:  [["m_glance", 2], ["m_breath", 2], ["m_fingers", 1]],
  music:     [["m_smile", 2], ["m_glance", 1], ["m_fingers", 1]],
  speaking:  [["m_beat2", 2], ["m_glance", 1], ["m_headsway", 1]],  // + beats on voice peaks
  warmup:    [["m_breath", 1]],
};

export function pickMicro(state, track, rnd) {
  const list = (MICRO_BY_STATE[state] || [])
    .filter(([name]) => MICRO[name]?.track === track);
  const total = list.reduce((s, [, w]) => s + w, 0);
  if (!total) return null;
  let r = rnd * total;
  for (const [name, w] of list) {
    r -= w;
    if (r <= 0) return name;
  }
  return null;
}

// text → gesture mapping (heuristic over what Mira says)
const TEXT_RULES = [
  [/\bjaja|jeje|jiji/i, "laugh", 0.9],
  [/\b(beso|besito|muak|mua)\b/i, "kiss", 0.9],
  [/\b(abrazo|abrazar|abrázame|ven aquí)\b/i, "hug", 0.8],
  [/te (quiero|amo|extrañ)|cariño|mi amor|corazón/i, "love", 0.7],
  [/\b(guiño|pícar|coquet)/i, "wink", 0.8],
  [/\b(genial|bravo|lo logr|conseguí|yuju|viva|bien hecho)\b/i, "celebrate", 0.7],
  [/\b(en serio|no me digas|increíble|vaya|wow|guau|¿de verdad)\b/i, "surprise", 0.6],
  [/\b(ay no|uy|qué pena|lo siento|perdón|me equivoqu)\b/i, "facepalm", 0.4],
  [/\b(eso no|nada de eso|ni se te ocurra|no no)\b/i, "nono", 0.7],
  [/\b(me da vergüenza|qué vergüenza|tímid|sonroj)/i, "shy", 0.8],
  [/\b(sueño|dormir|cansada|bostez)/i, "yawn", 0.5],
  [/\b(hola|buenos días|buenas|hey)\b/i, "wave", 0.7],
  [/\b(adiós|hasta luego|hasta mañana|chao|nos vemos|descansa|dulces sueños)\b/i, "wave", 0.7],
  [/no (sé|lo sé|tengo idea)|ni idea|quién sabe/i, "shrug", 0.8],
  [/\b(mira|fíjate|escucha|atenta)\b/i, "point", 0.25],
  [/\b(sí|claro|por supuesto|vale|obvio|exacto)\b/i, "nod2", 0.45],
  [/\b(no|nunca|jamás|para nada)\b/i, "shake", 0.35],
  [/\?\s*$/, "tilt", 0.4],
  [/!/, "excited", 0.25],
  [/mmm+|déjame pensar|a ver\.\.\./i, "think", 0.8],
];

export function gestureFromText(text) {
  for (const [re, name, prob] of TEXT_RULES) {
    if (re.test(text) && Math.random() < prob) return name;
  }
  return null;
}
