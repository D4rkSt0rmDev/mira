/**
 * Librería de gestos procedurales de Mira.
 *
 * Cada gesto es un clip paramétrico: una función apply(p, out, ctx) que recibe
 * el progreso p ∈ [0,1] y escribe deltas ADITIVOS sobre la pose del frame
 * (out.bones.<hueso>.{x,y,z} en radianes, out.expr.<expresión> en pesos 0-1).
 * No hay keyframes grabados: todo son curvas con principios de animación
 * (anticipación, easing, overshoot, follow-through, decaimiento).
 *
 * Convenciones del rig normalizado three-vrm (verificadas POR CAPTURA):
 *   - brazo abajo (reposo):    left z=+1.12 · right z=-1.12  (0 = T-pose)
 *   - levantar brazo lateral:  left z→0 (restar) · right z→0 (sumar)
 *   - brazo hacia delante:     upperArm.y  (left −, right +)
 *   - flexión de codo:         lowerArm.y  (left −, right +)  → mano hacia el
 *     CENTRO del cuerpo (>2 rad sola la entierra en el pecho)
 *   - subir el antebrazo:      lowerArm.z  (left −, right +)  → mano arriba
 *   - MANO A LA CARA:          lowerArm.y ≈2.2 + lowerArm.z ≈1.1-1.3
 *     + upperArm.y ≈0.8 (mentón/boca/frente según proporción; ver think/kiss)
 *   - palma al frente:         hand.x −  ·  flexión hacia el cuerpo: hand.x +
 *   - vaivén de muñeca:        hand.z (el eje del saludo)
 *   - ¡SIGNOS OPUESTOS torso/cabeza! spine/chest x+ = ATRÁS (arquearse), pero
 *     head/neck x+ = ABAJO (asentir). Verificado por captura: el bow con
 *     spine.x + tumbaba a Mira hacia atrás con la barbilla al aire.
 *   - "happy" (joy de VRoid) ABRE LA BOCA: sonrisa sostenida = relaxed (fun),
 *     happy solo como matiz breve (<0.35)
 *   - track: "head" | "arms" | "body" | "full" — gestos de tracks distintos
 *     pueden solaparse; "full" desplaza a todos (con fundido, no corte).
 */

// ---- curvas ------------------------------------------------------------------
export const easeIO = (p) => p * p * (3 - 2 * p);              // smoothstep
export const easeOutBack = (p) => {                             // overshoot suave
  const c = 1.70158, q = p - 1;
  return 1 + (c + 1) * q * q * q + c * q * q;
};
export const bell = (p) => Math.sin(Math.PI * p);               // 0→1→0
// envolvente: sube en `a`, mantiene, baja en `r` (con smoothstep en ambos)
export const env = (p, a = 0.2, r = 0.28) =>
  easeIO(Math.min(p / a, 1)) * easeIO(Math.min((1 - p) / r, 1));
// oscilación que decae (para saludos, risas, negaciones)
const wob = (p, cycles, decay = 1.6) =>
  Math.sin(p * Math.PI * 2 * cycles) * Math.pow(1 - p, decay);
// anticipación: pequeño retroceso antes del movimiento principal
const antic = (p, k = 0.14) =>
  p < k ? -easeIO(p / k) * 0.35 : easeOutBack((p - k) / (1 - k));

const clamp01 = (v) => Math.min(1, Math.max(0, v));

// dedos: la pose base los deja semi-curvados; estos helpers los abren
// (palma extendida, saludo) o los cierran (puño). Signo: curl right = −z, left = +z.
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
// GESTOS PRINCIPALES (se disparan por eventos, texto o estados)
// ================================================================================
export const GESTURES = {

  // SOLO AFINADO: explora los ejes de la muñeca derecha con el brazo en alto
  // (congelar con p: .1 hand.x+ · .3 hand.x− · .5 hand.y+ · .7 hand.y− · .9 hand.z+)
  t_wrist: {
    dur: 1, track: "arms",
    apply(p, out) {
      out.bones.rightUpperArm.z += 0.95;
      out.bones.rightUpperArm.y += 0.15;
      out.bones.rightLowerArm.z += 1.25;
      for (const f of ["Thumb", "Index", "Middle", "Ring", "Little"]) {
        for (const seg of ["Proximal", "Intermediate", "Distal"]) {
          const b = out.bones["right" + f + seg];
          if (b) b.z += 0.35;                            // dedos extendidos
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

  // Saludo con la mano derecha: anticipación, sube el brazo, 3 ondas de muñeca
  // que decaen, sonrisa, y vuelve con follow-through.
  wave: {
    dur: 3.0, track: "arms",
    apply(p, out) {
      const e = env(p, 0.22, 0.3);
      const a = antic(Math.min(p / 0.35, 1));            // subida con retroceso
      out.bones.rightUpperArm.z += e * a * 0.95;         // -1.12 → ~-0.2 (casi horizontal)
      out.bones.rightUpperArm.y += e * 0.15;             // un pelín al frente
      out.bones.rightLowerArm.z += e * 1.25;             // codo: mano hacia ARRIBA
      out.bones.rightHand.x -= e * 0.3;                  // palma al FRENTE (verificado)
      openHand(out, "right", e);                         // dedos extendidos
      const w = wob(clamp01((p - 0.3) / 0.55), 2.6, 1.2);
      out.bones.rightHand.z += e * w * 0.5;              // la muñeca ondea (eje z = vaivén)
      out.bones.rightLowerArm.z += e * w * 0.12;         // el antebrazo acompaña
      out.bones.chest.z -= e * 0.05;                     // el torso contrapesa
      out.bones.spine.z -= e * 0.03;
      out.bones.rightShoulder.z += e * 0.12;             // el hombro sube con el brazo
      out.bones.head.z -= e * 0.08;                      // ladea la cabeza
      out.bones.head.y += e * 0.05;
      // sonrisa con "fun" (boca cerrada); joy solo de matiz (joy ABRE la boca)
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.5);
      out.expr.happy = Math.max(out.expr.happy, e * 0.15);
    },
  },

  // Asentimiento suave único, con participación del pecho (no solo el cuello).
  nod: {
    dur: 0.9, track: "head",
    apply(p, out) {
      const n = bell(easeIO(p));
      out.bones.head.x += n * 0.22;
      out.bones.neck.x += n * 0.09;
      out.bones.chest.x -= n * 0.03;                     // el pecho acompaña (x- = adelante)
      out.expr.blink = Math.max(out.expr.blink, bell(clamp01((p - 0.15) / 0.5)) * 0.5);
      out.expr.relaxed = Math.max(out.expr.relaxed, n * 0.25);
    },
  },

  // Doble asentimiento entusiasta ("¡sí!").
  nod2: {
    dur: 1.3, track: "head",
    apply(p, out) {
      const e = env(p, 0.12, 0.2);
      out.bones.head.x += Math.abs(Math.sin(p * Math.PI * 2)) * e * 0.2;
      out.bones.neck.x += Math.abs(Math.sin(p * Math.PI * 2)) * e * 0.07;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.35);
    },
  },

  // Negación suave, 2.5 ciclos que decaen.
  shake: {
    dur: 1.3, track: "head",
    apply(p, out) {
      const e = env(p, 0.15, 0.25);
      out.bones.head.y += wob(p, 2.5, 1.4) * e * 0.24;
      out.bones.neck.y += wob(p, 2.5, 1.4) * e * 0.08;
    },
  },

  // Ladeo curioso mantenido (oreja hacia quien habla).
  tilt: {
    dur: 2.4, track: "head",
    apply(p, out) {
      const e = env(p, 0.25, 0.3);
      out.bones.head.z += e * 0.18;
      out.bones.head.x -= e * 0.04;
      out.bones.neck.z += e * 0.07;
      if (out.gazeBias) out.gazeBias.y += e * 0.12;      // ojos atentos a la cámara
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.35);  // media sonrisa curiosa
    },
  },

  // Encogerse de hombros ("no sé"): clavículas arriba, antebrazos arriba a los
  // lados con palmas al frente (codo en z: verificado por captura, la
  // flexión en y doblaba los brazos hacia DENTRO del torso).
  shrug: {
    dur: 2.2, track: "full",
    apply(p, out) {
      const e = env(p, 0.2, 0.32);
      out.bones.leftShoulder.z -= e * 0.30;              // clavículas arriba
      out.bones.rightShoulder.z += e * 0.25;             // (asimetría: más humano)
      out.bones.leftUpperArm.z -= e * 0.15;              // brazos se separan un poco
      out.bones.rightUpperArm.z += e * 0.15;
      out.bones.leftLowerArm.z -= e * 1.55;              // antebrazos arriba, a los lados
      out.bones.rightLowerArm.z += e * 1.55;
      out.bones.leftLowerArm.y -= e * 0.15;
      out.bones.rightLowerArm.y += e * 0.15;
      out.bones.leftHand.x -= e * 0.3;                   // palmas al frente-arriba
      out.bones.rightHand.x -= e * 0.3;
      openHand(out, "left", e);
      openHand(out, "right", e);
      out.bones.head.z += e * 0.1;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.5);
    },
  },

  // Pensativa: mano derecha hacia el mentón, cabeza ladeada HACIA la mano.
  // Valores verificados por captura: y-fold fuerte acerca la mano al centro,
  // el z-fold le da altura (y-fold solo la enterraba en el pecho).
  think: {
    dur: 3.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.22, 0.25);
      out.bones.rightUpperArm.y += e * 0.7;              // brazo al frente
      out.bones.rightUpperArm.z += e * 0.42;             // codo fuera del torso
      out.bones.rightLowerArm.y += e * 2.15;             // mano hacia el mentón…
      out.bones.rightLowerArm.z += e * 1.15;             // …con altura
      out.bones.rightHand.x -= e * 0.25;
      out.bones.rightHand.z += e * 0.1;
      out.bones.head.z += e * 0.16;                      // la cabeza acude a la mano
      out.bones.head.x += e * 0.08;
      out.bones.neck.z += e * 0.06;
      out.bones.spine.x -= e * 0.02;
    },
  },

  // Emoción: dos botecitos con los puños medio arriba.
  excited: {
    dur: 1.7, track: "full",
    apply(p, out) {
      const e = env(p, 0.15, 0.25);
      const b = Math.abs(Math.sin(p * Math.PI * 3));
      const b2 = Math.abs(Math.sin(p * Math.PI * 3 - 0.5));  // el otro puño, a destiempo
      out.bones.leftUpperArm.z -= e * 0.3;
      out.bones.rightUpperArm.z += e * 0.3;
      out.bones.leftLowerArm.z -= e * (1.75 + b2 * 0.12);    // puños arriba (codo en z)
      out.bones.rightLowerArm.z += e * (1.85 + b * 0.12);
      closeFist(out, "left", e);                             // puños de verdad
      closeFist(out, "right", e);
      out.bones.chest.x -= e * b * 0.045;                // botecito
      out.bones.head.x -= e * b * 0.06;
      if (out.hipsBounce !== undefined) out.hipsBounce += e * b * 0.012;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.45);
      out.expr.happy = Math.max(out.expr.happy, e * 0.3);
    },
  },

  // Risa: cabeza atrás, hombros sacudiéndose, boca en pulsos.
  laugh: {
    dur: 2.4, track: "full",
    apply(p, out) {
      const e = env(p, 0.18, 0.3);
      out.bones.head.x -= e * 0.16;                      // cabeza atrás
      out.bones.spine.x -= e * 0.04;
      const sh = Math.sin(p * Math.PI * 2 * 4.5) * e * 0.06 * (1 - p * 0.5);
      out.bones.leftShoulder.z -= Math.abs(sh);
      out.bones.rightShoulder.z += Math.abs(sh);
      out.bones.chest.x += sh * 0.5;                     // hipo de risa
      out.bones.leftLowerArm.z -= e * 0.35 + Math.abs(sh) * 1.2;  // brazos con vida:
      out.bones.rightLowerArm.z += e * 0.35 + Math.abs(sh) * 1.2; // botan con la risa
      out.bones.leftHand.z += sh * 0.8;
      out.bones.rightHand.z -= sh * 0.8;
      out.expr.happy = Math.max(out.expr.happy, e * 0.9);
      out.expr.aa = Math.max(out.expr.aa, (0.3 + Math.abs(sh) * 4) * e * 0.5);
    },
  },

  // Reverencia amable y corta.
  bow: {
    dur: 1.9, track: "body",
    apply(p, out) {
      const e = env(p, 0.3, 0.35);
      out.bones.spine.x -= e * 0.3;                      // ¡OJO! spine/chest x+ = ATRÁS
      out.bones.chest.x -= e * 0.2;                      // (verificado: el + la tumbaba)
      out.bones.head.x += e * 0.25;                      // head x+ = abajo (signo opuesto)
      out.bones.leftUpperArm.z += e * 0.08;              // brazos pegaditos
      out.bones.rightUpperArm.z -= e * 0.08;
      out.bones.leftUpperArm.y -= e * 0.12;              // manos un poco al frente
      out.bones.rightUpperArm.y += e * 0.12;
      out.expr.blink = Math.max(out.expr.blink, e * 0.6);      // ojos corteses
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.4);
    },
  },

  // Estirarse: brazos arriba, espalda atrás, ojos cerrados; suelta con caída.
  stretch: {
    dur: 3.6, track: "full",
    apply(p, out) {
      const e = env(p, 0.3, 0.3);
      out.bones.leftUpperArm.z -= e * 1.7;               // brazos hacia arriba
      out.bones.rightUpperArm.z += e * 1.7;
      out.bones.leftLowerArm.z -= e * 0.25;
      out.bones.rightLowerArm.z += e * 0.25;
      out.bones.spine.x += e * 0.09;                     // espalda atrás (spine x+ = atrás)
      out.bones.chest.x += e * 0.07;
      out.bones.head.x -= e * 0.12;
      openHand(out, "left", e, 0.3);                     // dedos que se estiran también
      openHand(out, "right", e, 0.3);
      out.expr.blink = Math.max(out.expr.blink, e * 0.85);
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.6);
    },
  },

  // Suspiro: inhala hondo (pecho sube), hombros caen al soltar.
  sigh: {
    dur: 2.8, track: "body",
    apply(p, out) {
      const inh = easeIO(Math.min(p / 0.4, 1));          // inhala
      const exh = p > 0.45 ? easeIO((p - 0.45) / 0.55) : 0;   // exhala
      const chest = inh * (1 - exh);
      out.bones.chest.x += chest * 0.05;                 // pecho se hincha (chest x+ = atrás)
      out.bones.upperChest.x += chest * 0.04;
      out.bones.leftShoulder.z -= chest * 0.06 - exh * 0.07;  // caen DE VERDAD al soltar
      out.bones.rightShoulder.z += chest * 0.06 - exh * 0.07;
      out.bones.head.x += exh * 0.09 * (1 - p * 0.6);         // cabecita vencida
      out.bones.spine.x -= exh * 0.03;                        // se hunde hacia delante
      out.expr.relaxed = Math.max(out.expr.relaxed, bell(p) * 0.4);
      out.expr.sad = Math.max(out.expr.sad, exh * (1 - p) * 0.3);  // matiz al exhalar
    },
  },

  // Mirar alrededor con calma (la mirada guía, la cabeza sigue).
  lookaround: {
    dur: 3.4, track: "head",
    apply(p, out) {
      const e = env(p, 0.2, 0.2);
      const sweep = Math.sin(p * Math.PI * 2 * 0.75);    // izq → der → centro
      out.bones.head.y += e * sweep * 0.35;
      out.bones.neck.y += e * sweep * 0.12;
      out.bones.head.x -= e * 0.03;
      if (out.gazeBias) { out.gazeBias.x += e * sweep * 0.5; }
      // parpadeo al cambiar de lado (la gente parpadea en las sacadas grandes)
      const turn = Math.pow(1 - Math.abs(sweep), 3);
      out.expr.blink = Math.max(out.expr.blink, e * turn * 0.7);
    },
  },

  // Cariño: manos juntas al pecho, ladeo, sonrisa cálida.
  love: {
    dur: 2.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.25, 0.3);
      out.bones.leftUpperArm.y -= e * 0.68;              // brazos al frente
      out.bones.rightUpperArm.y += e * 0.73;             // (una mano algo más alta)
      out.bones.leftUpperArm.z += e * 0.25;              // pegados al cuerpo
      out.bones.rightUpperArm.z -= e * 0.25;
      out.bones.leftLowerArm.y -= e * 2.0;               // manos al pecho
      out.bones.rightLowerArm.y += e * 2.15;
      out.bones.leftHand.x += e * 0.45;                  // muñecas flexionadas
      out.bones.rightHand.x += e * 0.45;                 // (manos, no zarpas)
      out.bones.leftHand.z -= e * 0.1;
      out.bones.rightHand.z += e * 0.1;
      out.bones.head.z += e * 0.12;
      out.bones.head.x += e * 0.05;
      out.expr.relaxed = Math.max(out.expr.relaxed, e * 0.7);
      out.expr.happy = Math.max(out.expr.happy, e * 0.15);
    },
  },

  // Cabeceo somnoliento (para warmup / despedidas de noche).
  sleepy: {
    dur: 3.2, track: "head",
    apply(p, out) {
      const e = env(p, 0.3, 0.3);
      out.bones.head.x += e * (0.12 + Math.sin(p * Math.PI * 2) * 0.05);
      out.bones.head.z += e * 0.05;                      // cae un poco de lado
      out.expr.blink = Math.max(out.expr.blink, e * 0.75);
      // mini-bostezo a mitad del cabeceo
      out.expr.aa = Math.max(out.expr.aa, bell(clamp01((p - 0.35) / 0.4)) * 0.3);
    },
  },

  // Guiño con sonrisa (ojo derecho del modelo) — coqueto.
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

  // Lanzar un beso: mano a los labios ("ou"), luego extiende el brazo.
  kiss: {
    dur: 2.6, track: "full",
    apply(p, out) {
      const hold = env(Math.min(p / 0.55, 1), 0.3, 0.35);   // mano en la boca
      const send = p > 0.5 ? easeIO(Math.min((p - 0.5) / 0.28, 1)) *
                             easeIO(Math.min((1 - p) / 0.2, 1)) : 0;
      out.bones.rightUpperArm.y += hold * 0.9 + send * 0.2;
      out.bones.rightUpperArm.z += hold * 0.5;
      out.bones.rightLowerArm.y += hold * 2.3 - send * 1.1;   // de la boca hacia fuera
      out.bones.rightLowerArm.z += hold * 1.1 + send * 0.5;
      out.bones.rightHand.x -= send * 0.3;                    // palma al frente al soltar
      openHand(out, "right", send, 0.3);
      out.bones.head.z += (hold - send) * 0.08;
      out.bones.head.x -= send * 0.05;
      out.expr.ou = Math.max(out.expr.ou, hold * 0.85);
      out.expr.blinkLeft = Math.max(out.expr.blinkLeft, send);  // guiño al enviarlo
      out.expr.relaxed = Math.max(out.expr.relaxed, send * 0.6);
    },
  },

  // Celebrar: brazos en V arriba con botecito.
  celebrate: {
    dur: 2.2, track: "full",
    apply(p, out) {
      const e = env(p, 0.18, 0.3);
      const e2 = env(clamp01((p - 0.045) / 0.955), 0.18, 0.3);  // brazo izq con lag
      const b = Math.abs(Math.sin(p * Math.PI * 2.5));
      out.bones.leftUpperArm.z -= e2 * 1.75;             // brazos arriba en V
      out.bones.rightUpperArm.z += e * 1.85;             // (no exactamente a la vez)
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

  // Señalar al frente (a la cámara) con el índice derecho.
  point: {
    dur: 2.0, track: "arms",
    apply(p, out) {
      const e = env(p, 0.22, 0.3);
      out.bones.rightUpperArm.y += e * 1.05;             // brazo al frente (a cámara)
      out.bones.rightUpperArm.z += e * 0.55;             // (0.9 lo abría de lado)
      out.bones.rightLowerArm.y += e * 0.35;
      out.bones.rightLowerArm.z += e * 0.3;              // antebrazo con altura
      out.bones.rightHand.x -= e * 0.35;                 // muñeca firme (sin caer floja)
      // índice extendido (compensa el curl base), el resto BIEN cerrado
      for (const seg of ["Proximal", "Intermediate", "Distal"]) {
        out.bones["rightIndex" + seg].z += e * 0.45;     // extiende (curl base ~-0.3)
        out.bones["rightMiddle" + seg].z -= e * 0.75;    // cierra
        out.bones["rightRing" + seg].z -= e * 0.75;
        out.bones["rightLittle" + seg].z -= e * 0.75;
      }
      out.bones.head.x -= e * 0.03;
      out.bones.head.x += bell(clamp01((p - 0.25) / 0.4)) * 0.05;  // cabeceo de énfasis
    },
  },

  // Bostezo: mano a la boca, cabeza atrás, boca muy abierta, ojos cerrados.
  yawn: {
    dur: 3.4, track: "full",
    apply(p, out) {
      const e = env(p, 0.3, 0.35);
      out.bones.rightUpperArm.y += e * 0.85;
      out.bones.rightUpperArm.z += e * 0.45;
      out.bones.rightLowerArm.y += e * 2.2;              // mano tapa la boca
      out.bones.rightLowerArm.z += e * 0.95;             // (a la boca, no a la sien)
      out.bones.head.x -= e * 0.14;                      // cabeza atrás
      out.bones.spine.x -= e * 0.04;
      out.expr.aa = Math.max(out.expr.aa, e * 0.9);
      out.expr.blink = Math.max(out.expr.blink, e * 0.9);
      // al final, cabecita caída de sueño
      const droop = p > 0.75 ? easeIO((p - 0.75) / 0.25) : 0;
      out.bones.head.x += droop * 0.1;
    },
  },

  // Sorpresa: cabeza atrás + manos abiertas a los lados + "oh".
  surprise: {
    dur: 1.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.1, 0.35);                       // entrada RÁPIDA
      out.bones.head.x -= e * 0.14;
      out.bones.spine.x += e * 0.06;                     // retrocede (spine x+ = atrás)
      out.bones.leftUpperArm.z -= e * 0.35;              // manos se abren, arriba
      out.bones.rightUpperArm.z += e * 0.35;
      out.bones.leftLowerArm.z -= e * 1.3;               // (codo en z, no hacia dentro)
      out.bones.rightLowerArm.z += e * 1.3;
      out.bones.leftHand.x -= e * 0.3;                   // palmas al frente
      out.bones.rightHand.x -= e * 0.3;
      openHand(out, "left", e);                          // dedos abiertos (¡oh!)
      openHand(out, "right", e);
      out.expr.oh = Math.max(out.expr.oh, e * 0.8);
      out.expr.surprised = Math.max(out.expr.surprised, e);   // si el modelo lo tiene
    },
  },

  // Facepalm suave: mano a la frente, cabeza baja.
  facepalm: {
    dur: 2.8, track: "full",
    apply(p, out) {
      const e = env(p, 0.25, 0.3);
      out.bones.rightUpperArm.y += e * 0.95;
      out.bones.rightUpperArm.z += e * 0.55;
      out.bones.rightLowerArm.y += e * 2.35;             // mano a la frente
      out.bones.rightLowerArm.z += e * 1.25;             // (altura verificada)
      out.bones.rightHand.x += e * 0.2;                  // palma hacia la cara
      out.bones.head.x += e * 0.16;                      // cabeza cae a la mano
      out.bones.spine.x -= e * 0.04;                     // se hunde (x- = adelante)
      out.expr.blink = Math.max(out.expr.blink, e * 0.7);
      out.expr.sad = Math.max(out.expr.sad, e * 0.3);
    },
  },

  // "No-no" con el índice: antebrazo arriba, dedo que oscila.
  nono: {
    dur: 2.0, track: "arms",
    apply(p, out) {
      const e = env(p, 0.2, 0.28);
      out.bones.rightUpperArm.z += e * 0.25;             // codo pegado al cuerpo
      out.bones.rightUpperArm.y += e * 0.3;              // un poco al frente
      out.bones.rightLowerArm.z += e * 1.95;             // antebrazo bien vertical
      out.bones.rightLowerArm.y += e * 0.7;
      out.bones.rightHand.x -= e * 0.3;                  // palma al frente
      out.bones.rightHand.z += e * wob(p, 3, 1.1) * 0.4; // el dedo dice no-no
      for (const seg of ["Proximal", "Intermediate", "Distal"]) {
        out.bones["rightIndex" + seg].z += e * 0.45;
        out.bones["rightMiddle" + seg].z -= e * 0.5;
        out.bones["rightRing" + seg].z -= e * 0.5;
        out.bones["rightLittle" + seg].z -= e * 0.5;
      }
      out.bones.head.y += e * wob(p, 3, 1.1) * 0.06;     // la cabeza acompaña
    },
  },

  // Abrazo ofrecido: brazos abiertos hacia la cámara, palmas arriba,
  // sonrisa cálida (pose encontrada por captura — ver p_loveB).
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
      out.bones.leftLowerArm.y -= e * 1.35;              // manos que se juntan al centro
      out.bones.rightLowerArm.y += e * 1.35;             // (1.05 quedaban en las caderas)
      out.bones.leftLowerArm.z -= e * 0.22;              // un pelín de altura
      out.bones.rightLowerArm.z += e * 0.22;
      out.bones.leftHand.x += e * 0.25;                  // muñecas suaves, no zarpas
      out.bones.rightHand.x += e * 0.25;
      out.bones.spine.z += Math.sin(p * Math.PI * 2) * e * 0.02;  // balanceo tímido
      if (out.gazeBias) out.gazeBias.y -= e * 0.35;      // ojos abajo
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

  // una respiración honda (rompe la regularidad del ciclo base)
  m_breath: {
    dur: 2.9, track: "body",
    apply(p, out) {
      const e = bell(easeIO(p));
      out.bones.chest.x += e * 0.035;                    // pecho se hincha (x+ = atrás)
      out.bones.upperChest.x += e * 0.028;
      out.bones.leftShoulder.z -= e * 0.04;
      out.bones.rightShoulder.z += e * 0.04;
    },
  },

  // giro sutil de muñecas (manos nunca muertas)
  m_wrist: {
    dur: 1.6, track: "arms",
    apply(p, out) {
      const e = bell(p);
      out.bones.leftHand.z += e * Math.sin(p * Math.PI * 3) * 0.22;
      out.bones.rightHand.z -= e * Math.sin(p * Math.PI * 3 + 0.7) * 0.22;
      out.bones.leftLowerArm.y -= e * 0.12;              // el antebrazo acompaña
      out.bones.rightLowerArm.y += e * 0.12;             // (0.12 solo era invisible)
    },
  },

  // enderezar la postura (como quien se recoloca)
  m_spine: {
    dur: 2.1, track: "body",
    apply(p, out) {
      const e = bell(easeIO(p));
      out.bones.spine.x += e * 0.03;                     // se yergue (spine x+ = atrás)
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

  // micro balanceo de cabeza (escuchando música mentalmente)
  m_headsway: {
    dur: 2.3, track: "head",
    apply(p, out) {
      const e = env(p, 0.3, 0.3);
      out.bones.head.z += Math.sin(p * Math.PI * 2) * e * 0.05;
    },
  },

  // "beat" al hablar: pulso pequeño de antebrazo + cabeza (énfasis)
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

  // beat doble: ambas manos se abren un poco ("¿ves?")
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

  // los dedos "juegan" (tamborileo suave, manos nunca muertas)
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

  // mirada tímida abajo con sonrisita (para la persona romántica)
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

// planificador: qué micro-gestos pegan con cada estado (con pesos)
const MICRO_BY_STATE = {
  idle:      [["m_glance", 3], ["m_shoulders", 2], ["m_breath", 3], ["m_wrist", 2],
              ["m_spine", 2], ["m_smile", 2], ["m_headsway", 1], ["m_fingers", 2],
              ["m_shy", 1]],
  listening: [["m_smile", 3], ["m_breath", 2], ["m_headsway", 1], ["m_shy", 1]],
  thinking:  [["m_glance", 2], ["m_breath", 2], ["m_fingers", 1]],
  music:     [["m_smile", 2], ["m_glance", 1], ["m_fingers", 1]],
  speaking:  [["m_beat2", 2], ["m_glance", 1], ["m_headsway", 1]],  // + beats por picos de voz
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

// mapeo texto → gesto (heurística sobre lo que Mira dice)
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
