// Marty HUD. State streams in from /api/stream (at most 25 Hz);
// the arm, gauge needles and sticks ease toward it every animation frame.

// ---- Tuning: change these to match the real arm ----------------------------
const ELBOW_STRAIGHT_DEG = 141;  // elbow reading if the arm were straight (0 = rest, folded; max 137.4)
const DRAW_SIGN = [1, 1, 1, -1, 1];  // flip a joint that draws mirrored vs. the real arm
const STALE_S = 2;     // no state for this long = link lost
const SMOOTH_MS = 80;  // easing time constant
const CAM_ROLL_SIGN = 1;  // flip if the camera's ARM UP marker turns the wrong way as the spinner rotates

const JOINTS = ['BASE', 'SHOULDER', 'ELBOW', 'TILT', 'ROTATE'];
const ACTIONS = ['BASE', 'SHO', 'ELB', 'TLT', 'ROT', 'GRP'];
const SAVED = 'Zero saved';
const SVG = 'http://www.w3.org/2000/svg';
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;

const $ = id => document.getElementById(id);
function el(tag, attrs = {}, parent) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}
const rad = d => d * Math.PI / 180;
// A point r from (cx, cy) at angle a degrees from straight up, clockwise positive.
const polar = (cx, cy, r, a) => [cx + r * Math.sin(rad(a)), cy - r * Math.cos(rad(a))];

// ---- Live state --------------------------------------------------------------
let S = null;            // latest state from main.py
let lastMsgAt = 0;       // performance.now() of the last state
let msgCount = 0;
let busy = false;        // a command is in flight
let homingGripper = false;  // main.py is blocked homing the gripper: silence is expected
let booted = reducedMotion;  // boot sequence finished (LINK LOST waits for it)
let lastError = null;    // shown until the next command
let flash = null;        // {text, kind, until, joint}: a short message after calibration
let prevCalibrating = null, prevMessage = '';
const shown = [0, 0, 0, 0, 0];  // eased joint angles
const sticks = { lx: 0, ly: 0, rx: 0, ry: 0 };
const trails = { l: [], r: [] };

// ---- Arm drawing ---------------------------------------------------------------
// Drawn from Robert's photo (2026-12-01). Each part is an SVG group in its own
// frame, pointing "up" (-y) from its joint, nested so that rotating a joint
// carries everything beyond it: base > upper arm > forearm > wrist block.
const arm = $('arm');
const PIVOT = [-20, -70];  // shoulder axis
const LEN = { upper: 100, fore: 104, hand: 64 };  // proportions off the photo
let gripOpen = 0.5;  // eased 0 (closed)..1 (open)

function part(parent, tag, attrs) { return el(tag, attrs, parent); }
(function buildArm() {
  const grid = el('g', { class: 'grid' }, arm);
  for (let x = -240; x <= 240; x += 40) el('line', { x1: x, y1: -330, x2: x, y2: 0 }, grid);
  for (let y = -320; y <= 0; y += 40) el('line', { x1: -240, y1: y, x2: 240, y2: y }, grid);
  el('line', { class: 'floor', x1: -240, y1: 0, x2: 240, y2: 0 }, arm);

  // Base: electronics box, turntable, shoulder housing, shoulder motor
  const [px, py] = PIVOT;
  part(arm, 'rect', { class: 'base', x: px - 104, y: -24, width: 54, height: 24, rx: 2 });
  part(arm, 'rect', { class: 'base', x: px - 40, y: -38, width: 80, height: 38, rx: 6 });
  part(arm, 'line', { class: 'rim', x1: px - 40, y1: -28, x2: px + 40, y2: -28 });
  part(arm, 'path', { class: 'base', d: `M${px - 20} -38 L${px - 15} ${py} A15 15 0 0 1 ${px + 15} ${py} L${px + 20} -38 Z` });
  part(arm, 'rect', { class: 'motor', x: px - 6, y: -36, width: 22, height: 22, rx: 2 });
  part(arm, 'circle', { class: 'hub', cx: px + 5, cy: -25, r: 4 });

  // Upper arm: truss with the belt up to the elbow pulley
  const up = el('g', { id: 'g-upper' }, arm);
  part(up, 'path', { id: 'p-upper', class: 'part', d: 'M-12 0 L-12 -100 A12 12 0 0 1 12 -100 L12 0 A12 12 0 0 1 -12 0 Z' });
  const zig = [];
  for (let i = 0, y = -12; y >= -88; i++, y -= 12.5) zig.push(`${i % 2 ? 7 : -7},${y}`);
  part(up, 'polyline', { class: 'truss', points: zig.join(' ') });
  part(up, 'line', { class: 'belt', x1: -5, y1: -6, x2: -14, y2: -100 });
  part(up, 'line', { class: 'belt', x1: 5, y1: -6, x2: 14, y2: -100 });
  part(up, 'circle', { class: 'hub', cx: 0, cy: -6, r: 5 });
  part(up, 'circle', { class: 'joint', cx: 0, cy: 0, r: 7 });

  // Forearm: rounded slab, belt from the elbow pulley to the wrist pulley
  const fore = el('g', { id: 'g-fore' }, up);
  part(fore, 'path', { id: 'p-fore', class: 'part', d: 'M15 0 A15 15 0 0 1 -15 0 L-11 -104 A11 11 0 0 1 11 -104 Z' });
  part(fore, 'line', { class: 'belt', x1: -14, y1: 0, x2: -8, y2: -104 });
  part(fore, 'line', { class: 'belt', x1: 14, y1: 0, x2: 8, y2: -104 });
  part(fore, 'circle', { class: 'hub', cx: 0, cy: -50, r: 6 });
  part(fore, 'circle', { class: 'pulley', cx: 0, cy: 0, r: 14 });
  part(fore, 'circle', { class: 'hubcap', cx: 0, cy: 0, r: 3.5 });
  part(fore, 'circle', { class: 'pulley', cx: 0, cy: -104, r: 8 });

  // Wrist block: tilt housing, rotate unit (with a roll dial), gripper
  const hand = el('g', { id: 'g-hand' }, fore);
  part(hand, 'rect', { id: 'p-tilt', class: 'part', x: -15, y: -30, width: 30, height: 22, rx: 3 });
  part(hand, 'rect', { id: 'p-rot', class: 'part', x: -13, y: -48, width: 26, height: 18, rx: 2 });
  const roll = el('g', { id: 'g-roll', transform: 'translate(0 -39)' }, hand);
  part(roll, 'circle', { id: 'roll', class: 'roll', r: 6 });
  part(roll, 'line', { id: 'roll-tick', class: 'roll-tick', x1: 0, y1: 0, x2: 0, y2: -6 });
  part(hand, 'rect', { class: 'part plate', x: -13, y: -52, width: 26, height: 4 });
  part(hand, 'rect', { id: 'jaw-l', class: 'jaw', y: -LEN.hand, width: 5, height: 13, rx: 1 });
  part(hand, 'rect', { id: 'jaw-r', class: 'jaw', y: -LEN.hand, width: 5, height: 13, rx: 1 });

  for (const id of ['tag-1', 'tag-2', 'tag-3', 'tag-4']) el('text', { id, class: 'tag' }, arm);
})();

function setCircle(id, p) { $(id).setAttribute('cx', p[0].toFixed(1)); $(id).setAttribute('cy', p[1].toFixed(1)); }
function setTag(j, p, dx, dy, prefix = '') {
  const t = $(`tag-${j}`);
  const live = S && S.joint_pos[j] !== null;
  t.setAttribute('x', (p[0] + dx).toFixed(1)); t.setAttribute('y', (p[1] + dy).toFixed(1));
  t.setAttribute('text-anchor', dx < 0 ? 'end' : 'start');
  t.textContent = prefix + (live ? `${shown[j].toFixed(1)}°` : (S && !S.limits[j] ? 'NOT ZEROED' : 'NO READING'));
  t.classList.toggle('blind', !live);
}
const rot = (id, x, y, deg) => $(id).setAttribute('transform', `translate(${x.toFixed(1)} ${y.toFixed(1)}) rotate(${deg.toFixed(2)})`);

function drawArm() {
  const a1 = DRAW_SIGN[1] * shown[1];
  const bend = DRAW_SIGN[2] * (ELBOW_STRAIGHT_DEG - shown[2]);  // folds as the reading drops toward rest
  const tilt = DRAW_SIGN[3] * shown[3];
  rot('g-upper', PIVOT[0], PIVOT[1], a1);
  rot('g-fore', 0, -LEN.upper, bend);
  rot('g-hand', 0, -LEN.fore, tilt);
  rot('g-roll', 0, -39, DRAW_SIGN[4] * shown[4]);
  const gap = 1 + 9 * gripOpen;
  $('jaw-l').setAttribute('x', (-gap - 5).toFixed(1));
  $('jaw-r').setAttribute('x', gap.toFixed(1));

  // Tags in world space, on the outside of each joint
  const a2 = a1 + bend, a3 = a2 + tilt;
  const elbow = polar(...PIVOT, LEN.upper, a1);
  const wrist = polar(...elbow, LEN.fore, a2);
  const rollAt = polar(...wrist, 39, a3);
  const side = p => (p[0] < PIVOT[0] ? -1 : 1);
  setTag(1, PIVOT, -48, 22);
  setTag(2, elbow, side(elbow) * 24, -16);
  setTag(3, wrist, side(wrist) * 22, -6);
  setTag(4, rollAt, side(rollAt) * 22, 4, 'ROT ');

  const parts = { 1: ['p-upper'], 2: ['p-fore'], 3: ['p-tilt'], 4: ['p-rot', 'roll', 'roll-tick'] };
  for (const [j, ids] of Object.entries(parts)) {
    for (const id of ids) {
      $(id).classList.toggle('blind', !S || S.joint_pos[j] === null);
      $(id).classList.toggle('cal', !!S && S.calibrating === +j);
    }
  }
}

function gripTarget() {
  const g = S && S.gripper;
  if (!g || g.open === null || g.open === g.closed) return 0.5;
  return Math.max(0, Math.min(1, (g.position - g.closed) / (g.open - g.closed)));
}

// ---- Gauges ----------------------------------------------------------------------
const GR = 52;  // gauge radius
function arcPath(r, from, to) {
  const [lo, hi] = from < to ? [from, to] : [to, from];
  const p = polar(0, 0, r, lo), q = polar(0, 0, r, hi);
  return `M${p[0].toFixed(1)} ${p[1].toFixed(1)} A${r} ${r} 0 ${hi - lo > 180 ? 1 : 0} 1 ${q[0].toFixed(1)} ${q[1].toFixed(1)}`;
}
const gauges = JOINTS.map((name, j) => {
  const box = document.createElement('div');
  box.className = 'panel gauge';
  box.innerHTML = `<div class="label">${name}</div>`;
  const svg = el('svg', { viewBox: '-66 -62 132 106' }, box);
  const parts = {
    arc: el('path', { class: 'arc' }, svg),
    slowLo: el('path', { class: 'slow' }, svg),
    slowHi: el('path', { class: 'slow' }, svg),
    home: el('line', { class: 'home' }, svg),
    needle: el('line', { class: 'needle', x1: 0, y1: 0 }, svg),
    hub: el('circle', { class: 'hub', r: 3.5 }, svg),
  };
  const value = document.createElement('div'); value.className = 'big'; box.appendChild(value);
  const sub = document.createElement('div'); sub.className = 'small'; box.appendChild(sub);
  const btn = document.createElement('button'); btn.textContent = 'CALIBRATE'; box.appendChild(btn);
  btn.onclick = () => command(`/api/calibrate/${j}`);
  $('gauges').insertBefore(box, $('gripper-panel'));
  return { box, svg, parts, value, sub, btn };
});

function renderGauge(j) {
  const g = gauges[j], lim = S && S.limits[j], s = DRAW_SIGN[j];
  const live = S && S.joint_pos[j] !== null;
  let off = null;
  if (!S) off = '—';
  else if (!S.encoders_ok[j]) off = (S.encoder_status ? S.encoder_status[j] : 'no encoder').toUpperCase();
  else if (!lim) off = 'NOT ZEROED';
  else if (!live) off = 'NO READING';
  g.box.classList.toggle('off', !!off);
  g.svg.style.visibility = lim ? 'visible' : 'hidden';
  if (lim) {
    g.parts.arc.setAttribute('d', arcPath(GR, s * lim.min, s * lim.max));
    const slow = Math.min(lim.slow || 0, (lim.max - lim.min) / 2);
    g.parts.slowLo.setAttribute('d', slow ? arcPath(GR, s * lim.min, s * (lim.min + slow)) : '');
    g.parts.slowHi.setAttribute('d', slow ? arcPath(GR, s * (lim.max - slow), s * lim.max) : '');
    const h1 = polar(0, 0, GR - 9, s * lim.home), h2 = polar(0, 0, GR + 7, s * lim.home);
    g.parts.home.setAttribute('x1', h1[0]); g.parts.home.setAttribute('y1', h1[1]);
    g.parts.home.setAttribute('x2', h2[0]); g.parts.home.setAttribute('y2', h2[1]);
    g.parts.needle.style.visibility = live ? 'visible' : 'hidden';
  }
  g.value.textContent = off || `${shown[j].toFixed(1)}°`;
  g.sub.textContent = S && S.zeros[j] !== null ? `ZERO ${S.zeros[j]}` : 'ZERO NOT SET';
  const calibrating = S && S.calibrating !== null;
  g.btn.disabled = lost() || busy || calibrating || !S || !S.encoders_ok[j];
  g.box.classList.toggle('cal', !!S && S.calibrating === j);
  g.box.classList.toggle('saved', !!flash && flash.joint === j && performance.now() < flash.until);
}
function drawNeedle(j) {
  const n = polar(0, 0, GR - 4, DRAW_SIGN[j] * shown[j]);
  gauges[j].parts.needle.setAttribute('x2', n[0].toFixed(1));
  gauges[j].parts.needle.setAttribute('y2', n[1].toFixed(1));
  if (S && S.joint_pos[j] !== null && !gauges[j].box.classList.contains('off')) {
    gauges[j].value.textContent = `${shown[j].toFixed(1)}°`;
  }
}

// ---- Controller --------------------------------------------------------------------
const pad = $('pad');
const padButtons = {};
(function buildPad() {
  const g = el('g', { id: 'pad-body' }, pad);
  const btn = (name, shape, label) => {
    shape.classList.add('btn');
    g.appendChild(shape);
    const [x, y] = shape.tagName === 'circle'
      ? [+shape.getAttribute('cx'), +shape.getAttribute('cy')]
      : [+shape.getAttribute('x') + +shape.getAttribute('width') / 2, +shape.getAttribute('y') + +shape.getAttribute('height') / 2];
    const t = el('text', { x, y }, g); t.textContent = label;
    padButtons[name] = [shape, t];
  };
  const rect = (x, y, w, h) => el('rect', { x, y, width: w, height: h, rx: 3 });
  btn('LT', rect(44, 4, 66, 12), 'LT · OPEN');
  btn('RT', rect(190, 4, 66, 12), 'RT · CLOSE');
  btn('LB', rect(44, 20, 66, 12), 'LB · TILT');
  btn('RB', rect(190, 20, 66, 12), 'RB · TILT');
  el('path', { class: 'body', d: 'M62 38 Q150 26 238 38 Q286 48 291 108 Q293 152 258 152 Q232 152 216 122 L84 122 Q68 152 42 152 Q7 152 9 108 Q14 48 62 38 Z' }, g);
  // d-pad
  el('path', { class: 'btn', id: 'dpad', d: 'M54 58 h12 v12 h12 v12 h-12 v12 h-12 v-12 h-12 v-12 h12 Z' }, g);
  btn('Back', rect(124, 56, 22, 9), 'BACK');
  btn('Start', rect(154, 56, 22, 9), 'START');
  el('text', { x: 135, y: 72, class: 'axis' }, g).textContent = 'HOME';
  el('text', { x: 165, y: 72, class: 'axis' }, g).textContent = 'DEMO';
  btn('Y', el('circle', { cx: 240, cy: 58, r: 8 }), 'Y');
  btn('B', el('circle', { cx: 256, cy: 74, r: 8 }), 'B');
  btn('A', el('circle', { cx: 240, cy: 90, r: 8 }), 'A');
  btn('X', el('circle', { cx: 224, cy: 74, r: 8 }), 'X');
  for (const [side, cx] of [['l', 110], ['r', 190]]) {
    el('circle', { class: 'well', cx, cy: 104, r: 20 }, g);
    el('polyline', { id: `trail-${side}`, class: 'trail' }, g);
    el('circle', { id: `stick-${side}`, class: 'stick', cx, cy: 104, r: 6 }, g);
    const [v, h] = side === 'l' ? ['SHO', 'BASE'] : ['ELB', 'ROT'];
    el('text', { x: cx, y: 78, class: 'axis' }, g).textContent = `▲ ${v}`;
    el('text', { x: cx + 33, y: 104, class: 'axis' }, g).textContent = `${h} ▶`;
  }
  el('text', { id: 'pad-msg', x: 150, y: 140 }, pad);
})();

function drawSticks(dt) {
  for (const [side, cx, kx, ky] of [['l', 110, 'lx', 'ly'], ['r', 190, 'rx', 'ry']]) {
    const x = cx + sticks[kx] * 14, y = 104 - sticks[ky] * 14;
    setCircle(`stick-${side}`, [x, y]);
    const t = trails[side];
    t.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    if (t.length > 14) t.shift();
    $(`trail-${side}`).setAttribute('points', t.join(' '));
  }
}

function renderPad() {
  const p = S ? S.pad : null;
  const live = p && p.connected && p.ready;
  $('pad-body').style.opacity = live ? 1 : .25;
  const msg = $('pad-msg');
  msg.textContent = !p || !p.connected ? 'NO PAD' : (!p.ready ? 'CENTER STICKS' : '');
  msg.setAttribute('class', p && p.connected && !p.ready ? 'wait' : '');
  for (const [name, [shape, text]] of Object.entries(padButtons)) {
    const on = !!(live && p.buttons[name]);
    shape.classList.toggle('on', on);
    text.classList.toggle('on', on);
  }
  $('dpad').classList.toggle('on', !!(live && (p.dpad[0] || p.dpad[1])));
  renderPadWhere(p);

  const action = S && S.action;
  ACTIONS.forEach((_, i) => {
    const v = action ? Math.max(-1, Math.min(1, action[i])) : 0;
    const box = $('actions').children[i];
    const fill = box.querySelector('.fill');
    fill.style.left = `${50 + Math.min(0, v) * 50}%`;
    fill.style.width = `${Math.abs(v) * 50}%`;
    box.classList.toggle('on', v !== 0);
  });

  // Header: the robot's own pad (it overrides everything); the panel above shows the station's
  const r = S ? S.robot_pad : null;
  const rLive = r && r.connected && r.ready;
  $('pad-dot').className = 'dot' + (rLive ? ' live' : r && r.connected ? ' wait' : '');
  $('pad-name').textContent = r && r.connected ? 'ROBOT ' + (r.name || 'PAD').toUpperCase() : 'NO ROBOT PAD';
}
ACTIONS.forEach(name => {
  const d = document.createElement('div');
  d.className = 'act';
  d.innerHTML = `<div class="bar"><div class="fill"></div></div>${name}`;
  $('actions').appendChild(d);
});

// ---- Header, prompt, gripper ----------------------------------------------------------
const agoText = s => s < 120 ? `${s.toFixed(0)} s` : `${Math.round(s / 60)} min`;
function lost() { return !S || performance.now() - lastMsgAt > STALE_S * 1000; }

function renderStatus() {
  const isLost = lost() && !homingGripper;
  document.body.classList.toggle('lost', isLost && booted);
  $('link-lost').hidden = !(isLost && booted);
  $('link-lost-detail').textContent = (S ? `nothing from marty for ${agoText((performance.now() - lastMsgAt) / 1000)}` : 'waiting for marty')
    + ' · is it on? Everything that doesn\'t need the arm still works.';
  $('link').textContent = isLost ? 'LINK LOST' : 'ONLINE';
  $('link').className = isLost ? '' : 'ok';

  let mode = 'IDLE';
  if (homingGripper) mode = 'GRIPPER CAL';
  else if (!S || isLost) mode = '—';
  else if (S.calibrating !== null) mode = 'CALIBRATING';
  else if (S.homing) mode = 'HOMING';
  else if ((S.pose_moves || []).some(m => m.status === 'moving')) mode = 'POSING';
  else if (S.session && S.session.phase !== 'idle') mode = 'RECORDING';
  else if (S.action) mode = 'DRIVING';
  $('mode').textContent = mode;
  $('mode').className = homingGripper ? 'homing' : mode.toLowerCase();
}

function renderPrompt() {
  const bar = $('prompt'), text = $('prompt-text');
  let msg = null, kind = '';
  if (homingGripper) { msg = 'Calibrating gripper — arm paused until it finishes'; }
  else if (lastError) { msg = lastError; kind = 'error'; }
  else if (S && S.awaiting_confirm) { msg = 'Far from the old zero — press START again to confirm, or CANCEL'; kind = 'confirm'; }
  else if (S && S.calibrating !== null) { msg = S.message || `${JOINTS[S.calibrating]}: calibrating`; }
  else if (flash && performance.now() < flash.until) { msg = flash.text; kind = flash.kind; }
  bar.hidden = msg === null;
  bar.className = 'panel ' + kind;
  if (msg !== null) text.textContent = msg.toUpperCase();
  $('cancel').hidden = !(S && S.calibrating !== null);
}

const gripMeter = $('grip-meter');
el('line', { class: 'rail', x1: 10, y1: 44, x2: 110, y2: 44 }, gripMeter);
el('rect', { id: 'gm-l', class: 'jaw-l', y: 18, width: 10, height: 30, rx: 2 }, gripMeter);
el('rect', { id: 'gm-r', class: 'jaw-r', y: 18, width: 10, height: 30, rx: 2 }, gripMeter);
function drawGripMeter() {
  const gap = 4 + 40 * gripOpen;
  $('gm-l').setAttribute('x', (60 - gap - 10).toFixed(1));
  $('gm-r').setAttribute('x', (60 + gap).toFixed(1));
  const g = S && S.gripper;
  if (g && g.homed) $('gripper-pos').textContent = `${Math.round(gripOpen * 100)}%`;
}

function renderGripper() {
  const g = S && S.gripper;
  $('gripper-panel').classList.toggle('off', !g || !g.homed);
  if (!g || !g.homed) $('gripper-pos').textContent = '—';
  $('gripper-state').textContent = g ? (g.homed ? `OPEN · ${g.position}` : 'NOT CALIBRATED · LOCKED') : 'NOT CONNECTED';
  $('home-gripper').disabled = lost() || busy || !g || (S && S.calibrating !== null);
}

// ---- Joint alarm: a dead encoder, or a homing that gave up, on every tab ------------------
const ALARM_HOLD_MS = 8000;  // an encoder that drops for a moment still gets seen
const dropped = {};          // joint -> {why, at}: when it last had no reading
let homesFailed = null, homeAlarmUntil = 0;
function watchJoints(s) {
  for (let j = 0; j < JOINTS.length; j++) {
    if (s.limits[j] && !s.encoders_ok[j]) {
      dropped[j] = { why: (s.encoder_status ? s.encoder_status[j] : 'no encoder').toUpperCase(), at: performance.now() };
    }
  }
  const failed = s.homes_failed || 0;
  if (homesFailed !== null && failed > homesFailed) homeAlarmUntil = performance.now() + ALARM_HOLD_MS;
  homesFailed = failed;
}
function renderAlarm() {
  const now = performance.now(), parts = [];
  for (const [j, d] of Object.entries(dropped)) {
    if (S && !S.encoders_ok[j]) parts.push(`${JOINTS[j].toUpperCase()}: ${d.why} - THE ARM CAN'T GO HOME`);
    else if (now - d.at < ALARM_HOLD_MS) parts.push(`${JOINTS[j].toUpperCase()}: ${d.why} FOR A MOMENT`);
  }
  if (now < homeAlarmUntil && S.home_error) parts.push(`NOT HOME: ${S.home_error.toUpperCase()}`);
  const text = lost() ? '' : parts.join('  //  '), bar = $('joint-alarm');
  if (bar.textContent !== text) bar.textContent = text;  // only on a change, or a screen reader repeats it
  bar.hidden = !text;

  // The base sensor moved (core/sensor_watch.py): stays up until dismissed or the base is zeroed
  const slip = !lost() && S && S.base_slip;
  const said = !slip ? '' : `BASE SENSOR MOVED${slip.moved === null ? '' : ` ${Math.abs(slip.moved).toFixed(1)}°`} `
    + `WITH THE MOTOR STILL (${slip.at}) - CHECK THE MARKS - RECORDING BLOCKED`;
  if ($('slip-text').textContent !== said) $('slip-text').textContent = said;
  $('slip-alarm').hidden = !said;
  $('slip-dismiss').disabled = busy;
}
$('slip-dismiss').onclick = () => command('/api/clear_slip');

function render() {
  renderStatus();
  renderAlarm();
  for (let j = 0; j < JOINTS.length; j++) renderGauge(j);
  renderPad();
  renderPrompt();
  renderGripper();
  renderPoses();
  renderRecord();
}

// ---- Incoming state ------------------------------------------------------------------
function onState(s) {
  const first = S === null;
  if (lost() && tab === 'hud') setTimeout(refreshVolume, 500);  // marty is back: its volume wasn't readable before
  // A calibration that ended with a message (saved, cancelled): show it briefly
  if (s.message && s.message !== prevMessage && s.calibrating === null) {
    const saved = s.message === SAVED;
    flash = { text: s.message, kind: saved ? 'saved' : '', until: performance.now() + 2500, joint: saved ? prevCalibrating : null };
  }
  prevMessage = s.message;
  prevCalibrating = s.calibrating;
  watchJoints(s);
  S = s;
  lastMsgAt = performance.now();
  msgCount++;
  if (first) {
    // Start the drawing at the real pose instead of easing up from zero
    for (let j = 0; j < 5; j++) shown[j] = target(j);
  }
  render();
}

function target(j) {
  if (!S) return 0;
  if (S.joint_pos[j] !== null) return S.joint_pos[j];
  return S.limits[j] ? S.limits[j].home : 0;
}

const source = new EventSource('/api/stream');
source.onmessage = e => onState(JSON.parse(e.data));

setInterval(() => { $('rate').textContent = msgCount; msgCount = 0; }, 1000);
setInterval(render, 250);  // keeps LINK LOST and flashes current when no state arrives

// ---- Commands ---------------------------------------------------------------------------
async function command(url) {
  busy = true;
  homingGripper = url === '/api/home_gripper';
  lastError = null;
  render();
  try {
    const r = await fetch(url, { method: 'POST' });
    const body = await r.json();
    if (!body.ok) lastError = body.error;
  } catch (e) {
    lastError = 'dashboard not reachable';
  }
  busy = false;
  homingGripper = false;
  lastMsgAt = Math.max(lastMsgAt, performance.now() - 500);  // give the stream a moment to resume
  render();
}
$('cancel').onclick = () => command('/api/cancel');

// ---- POSES panel ------------------------------------------------------------------------
// Poses and rules live on marty and come back in its state, so the page only asks and redraws.
const SHORT = ['BASE', 'SHOULDER', 'ELBOW', 'TILT', 'ROTATE'];
const SPINNER_JOINT = 4;
let posesDrawn = null;    // what the panel was last built from
let poseReply = null;     // {text, bad}: what the last save, delete or rule change said
let poseMoveSeen = null;  // the newest move when poseReply was set: a later one replaces it
function poseMove() { return S && S.pose_moves && S.pose_moves.length ? S.pose_moves[S.pose_moves.length - 1] : null; }
const moveKey = m => m && `${m.client} ${m.seq} ${m.status}`;

async function posesApi(action, body, done) {
  let reply;
  try {
    reply = await (await fetch('/api/poses/' + action, { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })).json();
  } catch (e) { reply = { ok: false, error: 'station not reachable' }; }
  poseReply = { text: reply.ok ? done : reply.error, bad: !reply.ok };
  poseMoveSeen = moveKey(poseMove());
  posesDrawn = null;  // a refused change goes back to what marty has
  renderPoses();
  return reply.ok;
}
const setRules = rules => posesApi('rules', { rules }, 'Rules saved');

function drawPoses() {
  const rows = $('pose-table').tBodies[0], names = Object.keys(S.poses).sort();
  rows.replaceChildren();
  $('pose-empty').hidden = names.length > 0;
  for (const name of names) {
    const tr = h('tr', {}, rows);
    h('td', {}, tr).textContent = name;
    h('td', { class: 'dim' }, tr).textContent = S.poses[name].map((a, j) => `${SHORT[j]}\u00a0${Math.round(a)}`).join('  ');
    const buttons = h('td', {}, tr);
    const go = h('button', { class: 'pose-go' }, buttons), del = h('button', { class: 'pose-del' }, buttons);
    go.textContent = 'GO';
    del.textContent = 'DELETE';
    go.onclick = () => posesApi('go', { name }, `Going to ${name}`);
    del.onclick = () => { if (confirm(`Delete the pose "${name}"?`)) posesApi('delete', { name }, `Deleted ${name}`); };
  }
  const order = S.pose_rules.unfold_order;
  $('rule-order').replaceChildren();
  order.forEach((j, i) => {
    const li = h('li', {}, $('rule-order'));
    h('span', {}, li).textContent = SHORT[j];
    for (const [text, by, word] of [['▲', -1, 'earlier'], ['▼', 1, 'later']]) {
      const b = h('button', { 'aria-label': `${SHORT[j]} ${word}`, title: `Move ${SHORT[j]} ${word}` }, li);
      b.textContent = text;
      b.disabled = i + by < 0 || i + by >= order.length;
      b.onclick = () => {
        const next = [...order];
        [next[i], next[i + by]] = [next[i + by], next[i]];
        setRules({ unfold_order: next });
      };
    }
  });
  $('rule-direct').replaceChildren();
  for (let j = 0; j < SPINNER_JOINT; j++) {
    const label = h('label', {}, $('rule-direct')), box = h('input', { type: 'checkbox' }, label);
    box.checked = S.pose_rules.direct_joints.includes(j);
    label.append(' ' + SHORT[j]);
    box.onchange = () => setRules({ direct_joints: [0, 1, 2, 3].filter(k => k === j ? box.checked : S.pose_rules.direct_joints.includes(k)) });
  }
  $('rule-speed').value = S.pose_rules.speed;
  $('rule-scan').value = S.pose_rules.scan_angle;
}

function renderPoses() {
  const known = !!(S && S.poses), usable = known && !lost(), move = poseMove();
  if (known) {
    const now = JSON.stringify([S.poses, S.pose_rules]);
    const typing = [$('rule-speed'), $('rule-scan')].includes(document.activeElement);
    if (now !== posesDrawn && !typing) { drawPoses(); posesDrawn = now; }
  }
  const moving = !!move && S.pose_moves.some(m => m.status === 'moving');
  $('pose-save').disabled = !usable || moving || S.calibrating !== null;
  for (const b of document.querySelectorAll('.pose-go')) b.disabled = !usable || moving || S.homing;
  let msg = poseReply;
  if (move && moveKey(move) !== poseMoveSeen) {
    msg = move.status === 'failed' ? { text: `${move.name}: ${move.reason}`, bad: true }
      : { text: move.status === 'done' ? `At ${move.name}` : `Going to ${move.name}` };
  }
  if (S && !known) msg = { text: 'marty needs updating before it can save poses', bad: true };
  $('pose-msg').textContent = msg ? msg.text : '';
  $('pose-msg').className = 'small' + (msg && msg.bad ? ' bad' : '');
}
$('pose-save').onclick = async () => {
  const name = $('pose-name').value.trim();
  const exists = !!(S && S.poses && name in S.poses);
  if (exists && !confirm(`Replace the pose "${name}" with where the arm is now?`)) return;
  if (await posesApi('save', { name, replace: exists }, `Saved ${name}`)) $('pose-name').value = '';
};
$('pose-name').onkeydown = e => { if (e.key === 'Enter') $('pose-save').click(); };
for (const [id, key] of [['rule-speed', 'speed'], ['rule-scan', 'scan_angle']]) {
  $(id).onkeydown = e => { if (e.key === 'Enter') $(id).blur(); };
  $(id).onchange = () => setRules({ [key]: $(id).value === '' ? null : Number($(id).value) });
}
$('rules-reset').onclick = () => { if (confirm('Put every move rule back to its default?')) posesApi('reset_rules', {}, 'Rules reset'); };

// ---- RECORD tab -----------------------------------------------------------------------------
// The page only steers: main.py holds the session, the recorder on the client machine
// records through the env and reports its counts back in its hello status.
let tab = 'hud';
let statsKept;  // the recorder's kept count when the stats were last fetched
let statsSeq = 0;
async function showTab(name) {
  // The recorder ignores the pad's START on RUN; it refuses RUN mid-demo
  const mode = name === 'run' ? 'run' : 'record';
  let reply;
  try {
    reply = await (await fetch('/api/mode', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                              body: JSON.stringify({ mode }) })).json();
  } catch (e) { reply = { ok: false, error: 'station not reachable' }; }
  if (!reply.ok && name === 'run') { $('stats-msg').textContent = reply.error; return; }
  tab = name;
  for (const t of ['hud', 'record', 'run']) $('tab-' + t).classList.toggle('active', name === t);
  if (name === 'record') refreshStats();
  $('arm-panel').hidden = name !== 'hud';
  $('controller-panel').hidden = name !== 'hud';
  $('speaker-panel').hidden = name !== 'hud';
  $('policy-panel').hidden = name !== 'hud';
  $('poses-panel').hidden = name !== 'hud';
  if (name === 'hud') refreshVolume();
  $('record-panel').hidden = name !== 'record';
  $('run-panel').hidden = name !== 'run';
  if (name === 'run') refreshCheckpoints();
  if (name !== 'record') pollLab();
}
$('tab-hud').onclick = () => showTab('hud');
$('tab-record').onclick = () => showTab('record');
$('tab-run').onclick = () => showTab('run');
showTab('hud');  // a reloaded page puts the recorder back in record mode

// ---- RUN tab --------------------------------------------------------------------------------
// The policy runs on lab; the station relays these requests to it (/api/vla/*).
let runStatus = null;
let runModelPath;  // the loaded checkpoint the dropdown was last built for
const ADD_NEW = '__add_new__';  // the dropdown's last entry: shows the path field
async function vla(path, body) {
  try {
    const r = await fetch('/api/vla/' + path, body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    return await r.json();
  } catch (e) { return { ok: false, error: 'station not reachable' }; }
}
const baseName = p => p ? p.split('/').pop() : '';
function ago(t) {
  const s = Date.now() / 1000 - t;
  return s < 3600 ? `${Math.max(1, Math.round(s / 60))} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago`
    : `${Math.round(s / 86400)} d ago`;
}
async function refreshCheckpoints() {
  const body = await vla('checkpoints');
  const sel = $('run-ckpt');
  if (!body.ok) { sel.replaceChildren(); return; }
  const keep = sel.value;
  const option = (value, text) => { const o = document.createElement('option'); o.value = value; o.textContent = text; return o; };
  const listed = body.checkpoints.map(c =>
    option(c.path, `${c.name} · ${ago(c.modified)}` + (c.path === body.loaded ? ' · LOADED' : '')));
  const paths = body.checkpoints.map(c => c.path);
  // A model loaded by path (outside lab's checkpoint folders) stays pickable
  if (body.loaded && !paths.includes(body.loaded)) {
    listed.unshift(option(body.loaded, `${baseName(body.loaded)} · LOADED`));
    paths.unshift(body.loaded);
  }
  sel.replaceChildren(...listed, option(ADD_NEW, '+ ADD NEW…'));
  sel.value = paths.includes(keep) ? keep : (body.loaded || paths[0] || ADD_NEW);
  showPathField();
}
function showPathField() {
  const adding = $('run-ckpt').value === ADD_NEW;
  $('run-path-field').hidden = !adding;
  if (adding && document.activeElement !== $('run-path')) $('run-path').focus();
}
$('run-ckpt').onchange = () => { showPathField(); renderRun(); };
$('run-path').oninput = renderRun;
// The checkpoint picked in the form; '' while ADD NEW's path is blank or there is no list
function pickedCheckpoint() {
  const picked = $('run-ckpt').value;
  return picked === ADD_NEW ? $('run-path').value.trim() : picked;
}
// A run that finishes training shows up without a reload; never redraw the list under an open menu
setInterval(() => { if (tab === 'run' && document.activeElement !== $('run-ckpt')) refreshCheckpoints(); }, 30000);
async function pollLab() {
  runStatus = await vla('status');
  renderRun();
  renderSteps();
}
(async function labLoop() {  // one loop, however often the tabs change
  if (tab !== 'record') await pollLab();
  setTimeout(labLoop, 1000);
})();

// STEPS PER PLAN lives on lab, so every page and marty's voice share it (20 Hz: 8 steps = 0.4 s)
let stepsSaving = false;
function renderSteps() {
  const st = runStatus || {}, chunk = st.ok && st.model && st.model.chunk_size, box = $('steps');
  const editing = document.activeElement === box || stepsSaving;
  $('run-steps-now').textContent = chunk ? `${st.execute_steps} of ${chunk} per plan` : '—';
  if (!editing) {
    box.disabled = !chunk || st.state === 'loading';
    if (chunk) box.value = st.execute_steps;   // lab not answering: keep showing the last known
  }
  if (chunk) box.max = chunk;
  $('steps-hint').textContent = chunk ? `of ${chunk} predicted · ${(Number(box.value) / 20).toFixed(2)} s`
    : (st.error || 'waiting for lab');
}
$('steps').oninput = renderSteps;
$('steps').onkeydown = e => { if (e.key === 'Enter') $('steps').blur(); };
$('steps').onchange = async () => {
  stepsSaving = true;
  const reply = await vla('settings', { execute_steps: Number($('steps').value) });
  $('steps-msg').textContent = reply.ok ? `Saved: every run now uses ${reply.execute_steps}, from this page or by voice.`
    : `Not saved: ${reply.error}`;
  $('steps-msg').className = 'small ' + (reply.ok ? 'saved' : 'bad');
  stepsSaving = false;
  pollLab();
};
function renderRun() {
  const st = runStatus || {};
  const up = !!st.ok;
  $('run-lab-dot').className = 'dot' + (up ? ' live' : '');
  $('run-lab').textContent = up ? 'UP' : (st.error || '—').toUpperCase();
  $('run-marty').textContent = up ? st.marty.toUpperCase() : '—';
  $('run-state').textContent = up ? st.state.toUpperCase() : '—';
  $('run-state').className = up ? st.state : '';
  const m = (up && st.model) || {};
  $('run-model').textContent = m.loading ? `loading ${baseName(m.loading)}…` : (baseName(m.path) || 'none loaded');
  if (up && !m.loading && m.path !== runModelPath) {
    // Loaded from another page or by an agent: follow it, unless another model was picked here
    if ($('run-ckpt').value === runModelPath) $('run-ckpt').value = m.path;
    runModelPath = m.path;
    refreshCheckpoints().then(renderRun);
  }
  if (up && !m.loading && $('run-msg').textContent.startsWith('loading ')) $('run-msg').textContent = '';
  // RUN drives the loaded model, so a pick that was never loaded blocks it (2026-12-25: two runs on the wrong one)
  const picked = pickedCheckpoint(), adding = $('run-ckpt').value === ADD_NEW;
  const unloaded = !up || m.loading || !m.path || !(picked || adding) || picked === m.path ? ''
    : picked ? `${baseName(picked)} is picked but not loaded: press LOAD` : 'type a path and press LOAD, or pick the loaded model';
  $('run-model-msg').textContent = m.error || unloaded;
  $('run-model-msg').className = m.error || unloaded ? 'bad' : '';
  const idle = up && st.state === 'idle';
  $('run-load').disabled = !idle;
  $('run-go').disabled = !idle || st.marty !== 'up' || !m.path || !!unloaded;
  $('run-stop').disabled = !(up && (st.state === 'running' || st.state === 'homing'));
  // HOME is the station's own (what Back does), so it works with lab down; not over a run
  const active = up && (st.state === 'running' || st.state === 'homing');
  $('run-home').disabled = lost() || active;
  $('run-home').title = lost() ? 'no link to marty' : active ? 'STOP the run first' : '';
  $('run-go').title = !up ? 'lab not answering' : st.marty !== 'up' ? "marty hasn't checked in" : !m.path ? 'load a model first' : unloaded;
  const r = up && st.run;
  $('run-now').textContent = r ? `#${r.id} “${r.text}”` : '—';
  const l = up && st.last;
  $('run-last').textContent = l ? `#${l.id} “${l.text}” → ${l.result} · ${l.steps} steps`
    + (l.execute_steps ? ` · ${l.execute_steps} per plan` : '') : '—';
}
async function runAction(path, body, msg) {
  $('run-msg').textContent = msg || '';
  const reply = await vla(path, body);
  if (!reply.ok) $('run-msg').textContent = reply.error;
  await pollLab();
}
$('run-load').onclick = () => {
  const path = pickedCheckpoint();
  if (!path) { $('run-msg').textContent = 'type a path on lab first'; return; }
  runAction('load', { path }, `loading ${baseName(path)}…`);
};
$('run-go').onclick = () => {
  const text = $('run-text').value.trim();
  if (!text) { $('run-msg').textContent = 'type a command first'; return; }
  runAction('run', { text });
};
$('run-text').onkeydown = e => { if (e.key === 'Enter' && !$('run-go').disabled) $('run-go').onclick(); };
$('run-stop').onclick = () => runAction('stop', {});
$('run-home').onclick = async () => {
  const reply = await (await fetch('/api/home', { method: 'POST' })).json();
  $('run-msg').textContent = reply.ok ? 'going home' : reply.error;
};

const PHASE_BUTTONS = { 'rec-start': ['idle'], 'rec-done': ['recording'], 'rec-keep': ['review'],
                        'rec-discard': ['recording', 'done_hold', 'review'] };
function renderRecord() {
  const sess = S && !lost() ? S.session : null;
  const rec = S && S.clients && S.clients.length ? S.clients[0] : null;
  const st = (rec && rec.status) || {};
  const phase = sess ? sess.phase : null;
  $('rec-dot').className = 'dot' + (rec ? ' live' : '');
  $('rec-name').textContent = rec ? `${rec.name} · ${Math.round(rec.age_ms)} ms` : 'NONE';
  $('rec-phase').textContent = phase ? phase.replace('_', ' ').toUpperCase() : '—';
  $('rec-phase').className = phase || '';
  $('rec-episode').textContent = sess ? sess.episode : '—';
  $('rec-step').textContent = st.step ?? '—';
  $('rec-kept').textContent = st.kept ?? '—';
  if (st.kept !== undefined && st.kept !== statsKept) { statsKept = st.kept; refreshStats(); }
  const stops = S && S.control ? S.control.link_stops : null;
  $('rec-link').textContent = stops === null ? '—' : (st.link_drops ? `${st.link_drops} DROPS` : 'OK');
  $('rec-link').className = st.link_drops ? 'bad' : '';
  $('rec-fumble').textContent = sess ? (sess.fumble ? 'ON' : 'off') : '—';
  const task = $('task');
  task.disabled = !sess || phase !== 'idle';
  if (sess && document.activeElement !== task && task.value !== sess.task) task.value = sess.task;
  if (sess && sess.task !== statsTask) { statsTask = sess.task; linkedTask = null; refreshStats(); }
  $('rec-linked').textContent = linkedTask || '—';
  $('rec-linked').disabled = !linkedTask || task.disabled;
  for (const [id, phases] of Object.entries(PHASE_BUTTONS)) {
    $(id).disabled = busy || !sess || !phases.includes(phase) || (id === 'rec-start' && (!rec || !sess.task || !!S.base_slip));
  }
  $('rec-start').title = !rec ? 'no recorder connected' : (sess && !sess.task ? 'type a task first' : S.base_slip ? 'dismiss the base sensor alarm first' : '');
  $('rec-hint').textContent = !S ? '' : !rec ? 'No recorder connected: is ./station.sh running?'
    : st.phase === 'review' && sess && sess.episode === 0 ? 'marty restarted: keep or discard the finished demo on the pad'
    : phase && phase !== 'idle' && st.base_slip ? 'The base sensor moved during this demo: its base angles are wrong. Discard it'
    : (sess && !sess.task ? 'Type a task, then press Enter' : '');
}
// The dataset on this machine, per task. Fetched when the tab opens, the task changes or a
// demo is kept: the files only change then, so nothing polls.
const fmtMin = s => (s / 60).toFixed(1);
const fmtSize = b => b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`;
let statsTask = null;      // marty's task when the table was last asked for: its row is highlighted
let statsEditing = false;  // a task name is being edited: a refresh would wipe the input
let linkedTask = null;     // the task linked to marty's task (the pad's bottom button swaps to it)
async function refreshStats() {
  if (statsEditing) return;    // finishing the edit refreshes
  // marty's own task, which demos are saved under. Not the box: just after a click it can
  // still show the old one, and the highlight stayed there (2026-12-16).
  const task = S && S.session ? S.session.task : '';
  const seq = ++statsSeq;
  let body;
  try { body = await (await fetch('/api/stats?task=' + encodeURIComponent(task))).json(); } catch (e) { return; }
  if (seq !== statsSeq) return;  // a newer request was sent while this one was in flight
  linkedTask = body.linked || null;
  if (body.links_error) { $('stats-msg').textContent = `Linked tasks: ${body.links_error}`; $('stats-msg').className = 'error'; }
  const t = body.total;
  $('stats-total').textContent = `${t.demos} DEMOS · ${t.today} TODAY · ${fmtMin(t.seconds)} MIN · ${fmtSize(t.bytes)}`;
  const byDemos = [...body.tasks].sort((a, b) => b.demos - a.demos || a.description.localeCompare(b.description));
  const rows = byDemos.map(k => {  // most demos first
    const tr = document.createElement('tr');
    if (k.task === body.current) tr.className = 'current';
    const cells = [k.description, '', k.demos, k.today, fmtMin(k.seconds), `${k.mean_seconds.toFixed(0)}s`,
                   `${Math.round(100 * k.idle_frac)}%`, k.fumbled, fmtSize(k.bytes),
                   k.today ? k.last.slice(11, 16) : k.last.slice(5, 10)];  // today: the time; else the date
    cells.forEach((v, i) => {
      const td = document.createElement('td');
      td.textContent = v;
      if (i === cells.length - 1) td.className = 'last';
      tr.appendChild(td);
    });
    tr.cells[0].title = 'Click to record this task · double-click to rename it (all its demos)';
    tr.cells[0].classList.add('renamable');
    tr.cells[0].onclick = () => { if (!statsEditing) loadTask(k.description); };
    tr.cells[0].ondblclick = () => { if (!statsEditing) editTask(tr.cells[0], k, body.tasks); };
    const n = k.phrases ? k.phrases.train + k.phrases.eval : 0;
    const phr = htmlEl('button', { class: 'stats-edit', title: 'Other ways to say this task (training variety, held-out eval)' }, tr.cells[1]);
    phr.textContent = n ? `PHRASES ${n}` : 'PHRASES';
    phr.onclick = () => openPhrases(k);
    const link = htmlEl('button', { class: 'stats-edit' + (k.linked ? ' linked' : ''),
      title: k.linked ? `Linked to "${k.linked}"` : 'Link the task that undoes this one: the pad swaps between them' }, tr.cells[1]);
    link.textContent = '⇄';
    link.setAttribute('aria-label', k.linked ? 'Linked task' : 'Link a task');
    link.onclick = () => openLink(k, byDemos);
    return tr;
  });
  $('stats-table').tBodies[0].replaceChildren(...rows);
  $('stats-table').hidden = !rows.length;
  $('stats-empty').hidden = rows.length > 0;
}

function htmlEl(tag, attrs = {}, parent) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}
// As marty_v1_data.dataset.task_slug: the folder a phrase records into
const taskSlug = text => text.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '')
  .slice(0, 60).replace(/_+$/, '');

function editTask(td, k, tasks) {
  statsEditing = true;
  $('stats-msg').textContent = '';
  const input = htmlEl('input', { class: 'stats-input', value: k.description });
  td.replaceChildren(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async save => {
    if (done) return;
    done = true;
    const text = input.value.trim();
    if (save && text && text !== k.description) await renameTask(k, text, tasks);
    statsEditing = false;
    refreshStats();
  };
  input.onkeydown = e => {
    if (e.key === 'Enter') finish(true);
    else if (e.key === 'Escape') finish(false);
  };
  input.onblur = () => finish(false);
}

async function renameTask(k, text, tasks) {
  const into = tasks.find(t => t.task === taskSlug(text) && t.task !== k.task);
  const n = `${k.demos} demo${k.demos === 1 ? '' : 's'}`;
  const ask = into ? `Merge ${n} of "${k.description}" into "${into.description}" (${into.demos} demos)?`
                   : `Rename ${n} from "${k.description}" to "${text}"?`;
  if (!confirm(ask)) return;
  let reply;
  try {
    const r = await fetch('/api/rename_task', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                body: JSON.stringify({ task: k.task, description: text }) });
    reply = await r.json();
  } catch (e) { reply = { ok: false, error: 'station not responding' }; }
  $('stats-msg').textContent = reply.ok
    ? `${reply.moved} demo${reply.moved === 1 ? '' : 's'} ${reply.merged ? 'merged into' : 'renamed to'} "${text}"`
    : `Rename failed: ${reply.error}`;
  $('stats-msg').className = reply.ok ? 'dim' : 'error';
}

// ---- Phrases: other ways to say a task (dataset/<task>/phrases.json) ----------------------
let phrasesTask = null;
const lines = text => text.split('\n').map(l => l.trim()).filter(Boolean);
async function openPhrases(k) {
  let reply;
  try { reply = await (await fetch('/api/phrases/' + encodeURIComponent(k.task))).json(); }
  catch (e) { reply = { ok: false, error: 'station not responding' }; }
  if (!reply.ok) { $('stats-msg').textContent = `Phrases: ${reply.error}`; $('stats-msg').className = 'error'; return; }
  closeEditors();
  statsEditing = true;  // hold the table still while the editor is open
  phrasesTask = k;
  $('phrases-task').textContent = k.description;
  $('phrases-train').value = reply.train.join('\n');
  $('phrases-eval').value = reply.eval.join('\n');
  $('phrases-msg').textContent = '';
  $('phrases').hidden = false;
  $('phrases-train').focus();
}
function closeEditors() {  // one open at a time
  $('phrases').hidden = $('link-editor').hidden = true;
  phrasesTask = linkTask = null;
  statsEditing = false;
}
function closePhrases() {
  closeEditors();
  refreshStats();
}
$('phrases-cancel').onclick = closePhrases;
$('phrases-save').onclick = async () => {
  const k = phrasesTask;
  if (!k) return;
  const train = lines($('phrases-train').value), evals = lines($('phrases-eval').value);
  let reply;
  try {
    const r = await fetch('/api/phrases/' + encodeURIComponent(k.task), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ train, eval: evals }) });
    reply = await r.json();
  } catch (e) { reply = { ok: false, error: 'station not responding' }; }
  if (!reply.ok) { $('phrases-msg').textContent = reply.error; return; }  // stay open to fix it
  closePhrases();
  $('stats-msg').textContent = `"${k.description}": ${train.length} training, ${evals.length} held-out phrase${evals.length === 1 ? '' : 's'} saved`;
  $('stats-msg').className = 'dim';
};

// ---- Linked tasks: a task and the one that undoes it (station/links.py) --------------------
let linkTask = null;
function openLink(k, tasks) {
  closeEditors();
  statsEditing = true;
  linkTask = k;
  $('link-task').textContent = k.description;
  $('link-partner').value = k.linked || '';
  $('link-choices').replaceChildren(...tasks.filter(t => t.task !== k.task)
    .map(t => htmlEl('option', { value: t.description })));
  $('link-remove').hidden = !k.linked;
  $('link-msg').textContent = '';
  $('link-editor').hidden = false;
  $('link-partner').focus();
}
async function saveLink(partner) {
  const k = linkTask;
  if (!k) return;
  let reply;
  try {
    const r = await fetch('/api/link', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                         body: JSON.stringify({ task: k.description, partner }) });
    reply = await r.json();
  } catch (e) { reply = { ok: false, error: 'station not responding' }; }
  if (!reply.ok) { $('link-msg').textContent = reply.error; return; }  // stay open to fix it
  closePhrases();
  $('stats-msg').textContent = partner === null ? `"${k.description}" is no longer linked` : `"${k.description}" ⇄ "${partner}"`;
  $('stats-msg').className = 'dim';
}
$('link-save').onclick = () => saveLink($('link-partner').value.trim());
$('link-remove').onclick = () => saveLink(null);
$('link-cancel').onclick = closePhrases;
$('link-partner').onkeydown = e => { if (e.key === 'Enter') $('link-save').onclick(); else if (e.key === 'Escape') closePhrases(); };
$('rec-linked').onclick = () => { if (linkedTask) loadTask(linkedTask); };

async function sendTask() {
  const task = $('task');
  if (task.disabled || !S || !S.session || task.value.trim() === S.session.task) return;
  lastError = null;
  try {
    const r = await fetch('/api/task', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                         body: JSON.stringify({ task: task.value }) });
    const body = await r.json();
    if (!body.ok) lastError = body.error;
  } catch (e) { lastError = 'dashboard not reachable'; }
  render();  // the table follows when marty's state shows the new task (renderRecord)
}
// A past task, clicked in the DATASET panel, becomes the task to record (not mid-demo)
function loadTask(description) {
  const task = $('task');
  if (task.disabled) {
    $('stats-msg').textContent = !S || !S.session ? 'No recorder connected'
      : 'Finish or discard the current demo before switching tasks';
    $('stats-msg').className = 'error';
    return;
  }
  $('stats-msg').textContent = '';
  task.value = description;
  sendTask();
}
$('task').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); $('task').blur(); } });
$('task').addEventListener('blur', sendTask);
$('rec-start').onclick = () => command('/api/session/start');
$('rec-done').onclick = () => command('/api/session/done');
$('rec-keep').onclick = () => command('/api/session/keep');
$('rec-discard').onclick = () => command('/api/session/discard');

// ---- Bluetooth pads -------------------------------------------------------------------------
// Opens by itself when no pad is connected. Pairing runs in the dashboard process
// (bluetoothctl), so a slow pair never stalls the arm.
let btOpen = false, btTimer = null, btClosedByHand = false, btBusy = false;
let btResult = null;  // outcome of the last pair/connect/forget, shown until the next action
function h(tag, attrs, parent) {  // an HTML element (el() makes SVG ones)
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  parent.appendChild(e);
  return e;
}
function setBt(open) {
  btOpen = open;
  $('bt').hidden = !open;
  $('bt-toggle').textContent = open ? 'CLOSE' : 'PAIR PAD';
  clearInterval(btTimer);
  btTimer = open ? setInterval(refreshBt, 1500) : null;
  if (open) refreshBt();
}
$('bt-toggle').onclick = () => { btClosedByHand = btOpen; setBt(!btOpen); };
async function refreshBt() {
  let body;
  try { body = await (await fetch('/api/bt/devices')).json(); } catch (e) { $('bt-status').textContent = 'dashboard not reachable'; return; }
  if (!btBusy) $('bt-status').textContent = body.scanning ? 'SCANNING…' : (btResult || `${body.devices.length} DEVICES`);
  $('bt-scan').disabled = body.scanning || btBusy;
  const list = $('bt-list');
  // Rebuild only on change: replacing the buttons every refresh eats clicks made mid-refresh
  const key = JSON.stringify([body.devices, btBusy]);
  if (key === list.dataset.key) return;
  list.dataset.key = key;
  list.replaceChildren();
  for (const d of body.devices) {
    const li = h('li', {}, list);
    h('span', { class: 'dot' + (d.connected ? ' live' : d.paired ? ' wait' : '') }, li);
    h('span', { class: 'name' }, li).textContent = d.name;
    h('span', { class: 'mac' }, li).textContent = d.mac;
    const actions = d.paired ? (d.connected ? ['forget'] : ['connect', 'forget']) : ['pair'];
    for (const a of actions) {
      const b = h('button', {}, li);
      b.textContent = a.toUpperCase();
      b.disabled = btBusy;
      b.onclick = () => btAction(a, d.mac, d.name);
    }
  }
}
async function btAction(action, mac, name) {
  btBusy = true;
  $('bt-status').textContent = `${action.toUpperCase()} ${name}…`;
  refreshBt();
  try {
    const body = await (await fetch(`/api/bt/${action}/${mac}`, { method: 'POST' })).json();
    const failed = (body.steps || []).find(s => !s.ok);
    btResult = body.ok ? `${action.toUpperCase()} ${name}: OK`
      : `${(failed ? failed.step : action).toUpperCase()} FAILED: ${failed ? failed.output : body.error}`;
  } catch (e) { btResult = 'dashboard not reachable'; }
  btBusy = false;
  refreshBt();
}
$('bt-scan').onclick = async () => { btResult = null; await fetch('/api/bt/scan', { method: 'POST' }); refreshBt(); };
setInterval(() => {
  // Show pairing when there's no pad, unless it was closed by hand
  if (S && !lost() && S.robot_pad && !S.robot_pad.connected && !btOpen && !btClosedByHand) setBt(true);
}, 1000);
$('home-gripper').onclick = () => command('/api/home_gripper');

// ---- Animation -----------------------------------------------------------------------------
let lastFrame = performance.now();
function frame(now) {
  const dt = now - lastFrame;
  lastFrame = now;
  const k = reducedMotion ? 1 : 1 - Math.exp(-dt / SMOOTH_MS);
  for (let j = 0; j < 5; j++) shown[j] += (target(j) - shown[j]) * k;
  gripOpen += (gripTarget() - gripOpen) * k;
  const p = S && S.pad && S.pad.connected && S.pad.ready ? S.pad : null;
  for (const [key, field] of [['lx', 'left_x'], ['ly', 'left_y'], ['rx', 'right_x'], ['ry', 'right_y']]) {
    sticks[key] += ((p ? p[field] : 0) - sticks[key]) * k;
  }
  drawArm();
  for (let j = 0; j < 5; j++) drawNeedle(j);
  drawSticks(dt);
  drawGripMeter();
  drawRoll();
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

// ---- Camera roll ring ----------------------------------------------------------------------
// The camera rides on the spinner, so the picture turns with it. The ring turns the
// other way, keeping the chevron on arm-up and the stubs on the arm's horizon.
const ROLL_R = 80;
const roll = (() => {
  const svg = $('cam-roll');
  const g = el('g', {}, svg);
  el('circle', { class: 'ring', r: ROLL_R }, g);
  for (let a = 0; a < 360; a += 30) {
    if (a % 90 === 0) continue;
    const p = polar(0, 0, ROLL_R - 3, a), q = polar(0, 0, ROLL_R + 3, a);
    el('line', { class: 'tick', x1: p[0], y1: p[1], x2: q[0], y2: q[1] }, g);
  }
  for (const s of [-1, 1]) el('line', { class: 'horizon', x1: s * (ROLL_R - 14), y1: 0, x2: s * (ROLL_R + 6), y2: 0 }, g);
  el('path', { class: 'up', d: `M0 ${-ROLL_R - 13} l-5 14 h10 z` }, g);
  const upText = el('text', { class: 'up-text', x: 0, y: -ROLL_R + 11 }, g);
  upText.textContent = 'ARM UP';
  const readout = el('text', { class: 'readout', x: 0, y: 87 }, svg);
  return { svg, g, readout };
})();
// LOCK UP: turn the picture back so arm-up stays on top. Display only: recordings stay raw.
// It keeps its size and turns in place (Robert: shrinking felt like it pushed away);
// what swings past the panel edges is clipped.
let camLocked = localStorage.getItem('camLocked') === '1';
function setCamLock(on) {
  camLocked = on;
  localStorage.setItem('camLocked', on ? '1' : '0');
  $('cam-lock').classList.toggle('on', on);
  $('cam-lock').textContent = on ? 'UP LOCKED' : 'LOCK UP';
}
$('cam-lock').onclick = () => setCamLock(!camLocked);
setCamLock(camLocked);

function drawRoll() {
  const live = S && S.joint_pos[4] !== null;
  roll.svg.style.visibility = live ? 'visible' : 'hidden';
  $('cam-lock').disabled = !live;
  if (!live) { $('camera').style.transform = ''; return; }
  const zero = S.limits[4] ? S.limits[4].home : 0;
  const deg = shown[4] - zero;
  const turn = CAM_ROLL_SIGN * deg;  // arm-up sits at -turn in the raw picture
  $('camera').style.transform = camLocked ? `rotate(${turn.toFixed(1)}deg)` : '';
  roll.g.setAttribute('transform', `rotate(${camLocked ? 0 : (-turn).toFixed(1)})`);
  roll.svg.classList.toggle('level', camLocked || Math.abs(deg) < 5);
  roll.readout.textContent = `ROLL ${deg >= 0 ? '+' : '−'}${Math.abs(deg).toFixed(0)}°` + (camLocked ? ' · UP LOCKED' : '');
}

// ---- Camera placeholder ------------------------------------------------------------------
const noise = $('noise').getContext('2d');
function drawNoise() {
  if (!$('camera').hidden) return;
  const img = noise.createImageData(160, 90);
  for (let i = 0; i < img.data.length; i += 4) {
    const v = Math.random() * 255;
    img.data[i] = v * .5; img.data[i + 1] = v; img.data[i + 2] = v; img.data[i + 3] = 255;
  }
  noise.putImageData(img, 0, 0);
}
drawNoise();
if (!reducedMotion) setInterval(drawNoise, 90);

// Live feed from the camera service: show it while frames flow, noise otherwise
async function checkCamera() {
  const img = $('camera');
  let status = null;
  try { status = await (await fetch('/api/camera')).json(); } catch (e) { /* dashboard down */ }
  const live = !!(status && status.frames);
  if (live && img.hidden) {
    img.src = '/video?' + Date.now();
    img.hidden = false;
  } else if (!live && !img.hidden) {
    img.removeAttribute('src');  // closes the stream
    img.hidden = true;
  }
  $('noise').hidden = $('no-signal').hidden = live;
  $('cam-label').textContent = live ? `CAM 01 · ${status.width}×${status.height} · ${Math.round(status.fps)} FPS` : 'CAM 01';
}
$('camera').onerror = () => { $('camera').hidden = true; };  // retried by the next check
checkCamera();
setInterval(checkCamera, 1000);
function tick() { $('clock').textContent = new Date().toLocaleTimeString([], { hour12: false }) + ' · REC —'; }
tick(); setInterval(tick, 1000);

// ---- Boot sequence -------------------------------------------------------------------------
(function boot() {
  const box = $('boot');
  if (reducedMotion) { box.remove(); return; }
  const lines = [
    () => 'MARTY v1 // ARM CONTROL',
    () => 'LINK TO MAIN.PY ........ ' + (S ? 'OK' : 'WAITING'),
    () => 'ENCODERS ................ ' + (S ? `${S.encoders_ok.filter(Boolean).length}/5` : '—'),
    () => 'GAMEPAD ................. ' + (S && S.robot_pad && S.robot_pad.connected ? (S.robot_pad.name || 'OK').toUpperCase() : 'NONE'),
    () => 'GRIPPER ................. ' + (S && S.gripper ? 'OK' : 'NONE'),
    () => '> SYSTEMS ONLINE',
  ];
  let i = 0;
  const step = () => {
    if (i < lines.length) {
      $('boot-text').textContent += lines[i++]() + '\n';
      setTimeout(step, 230);
    } else {
      setTimeout(() => { box.classList.add('done'); booted = true; render(); }, 350);
      setTimeout(() => box.remove(), 1000);
    }
  };
  setTimeout(step, 150);
})();


// ---- This browser's pad -----------------------------------------------------------------
// Chrome's Gamepad API: the pad on the machine showing this page drives marty, through the
// station (POST /api/pad, station/browser_pad.py). Sent ~30 times a second while the page is
// visible; the station stops the arm when updates stop for 0.3 s (tab hidden, laptop shut,
// Wi-Fi gone). A pad plugged into the station machine wins over any browser.
const BROWSER_ID = Math.random().toString(36).slice(2, 10);
const PAD_SEND_MS = 33;
const TRIGGER_HELD = 0.5;
// Chrome's 'standard' mapping, by button index
const STANDARD = ['A', 'B', 'X', 'Y', 'LB', 'RB', 'LT', 'RT', 'Back', 'Start', 'LS', 'RS'];
const HOME_BUTTON = 16;
const canReadPads = typeof navigator.getGamepads === 'function';  // Firefox hides it on plain HTTP
let myPad = { seen: false, unknown: null, driving: false };
let padHeld = {};        // buttons held at the last frame, for press edges
let padPressed = new Set();  // pressed since the last send
let padLastSend = 0, padInFlight = false, padWasSending = false;

function findPad() {
  const pads = [...navigator.getGamepads()].filter(Boolean);
  myPad.seen = pads.length > 0;
  const gp = pads.find(g => g.mapping === 'standard');
  myPad.unknown = !gp && pads.length ? pads[0].id : null;
  return gp || null;
}

function padMessage(gp) {
  const buttons = {};
  STANDARD.forEach((name, i) => {
    const b = gp.buttons[i];
    buttons[name] = !!b && (name === 'LT' || name === 'RT' ? b.value > TRIGGER_HELD : b.pressed);
  });
  buttons.Home = !!(gp.buttons[HOME_BUTTON] && gp.buttons[HOME_BUTTON].pressed);
  const on = i => (gp.buttons[i] && gp.buttons[i].pressed) ? 1 : 0;
  for (const [name, held] of Object.entries(buttons)) if (held && !padHeld[name]) padPressed.add(name);
  padHeld = buttons;
  return { browser: BROWSER_ID, name: gp.id, axes: gp.axes.slice(0, 4), buttons,
           pressed: [...padPressed], dpad: [on(15) - on(14), on(12) - on(13)] };
}

async function sendPad(msg) {
  padInFlight = true;
  padPressed = new Set();
  try {
    const r = await fetch('/api/pad', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                        body: JSON.stringify(msg) });
    const reply = await r.json();
    myPad.driving = !!reply.driving;
    if (reply.buzz) rumble(reply.buzz);
  } catch (e) { myPad.driving = false; }
  padInFlight = false;
}

function padGone() {  // tell the station now rather than letting it time out
  if (!padWasSending) return;
  padWasSending = false;
  padHeld = {};
  padPressed = new Set();
  fetch('/api/pad', { method: 'POST', headers: { 'Content-Type': 'application/json' }, keepalive: true,
                      body: JSON.stringify({ browser: BROWSER_ID, connected: false }) }).catch(() => {});
}

function rumble(pulses) {
  const gp = findPad();
  const act = gp && gp.vibrationActuator;
  if (!act) return;
  for (let i = 0; i < pulses; i++)
    setTimeout(() => act.playEffect('dual-rumble', { duration: 250, strongMagnitude: .6, weakMagnitude: .6 })
      .catch(() => {}), i * 500);
}

function padFrame() {
  requestAnimationFrame(padFrame);  // animation frames stop while the page is hidden
  if (!canReadPads || document.hidden) return;
  const gp = findPad();
  if (!gp) { padGone(); return; }
  const msg = padMessage(gp);
  const edge = msg.pressed.length > 0;
  const now = performance.now();
  if (!padInFlight && (edge || now - padLastSend >= PAD_SEND_MS)) {
    padLastSend = now;
    padWasSending = true;
    sendPad(msg);
  }
}
if (canReadPads) {
  addEventListener('gamepaddisconnected', () => { if (!findPad()) padGone(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) padGone(); });
  addEventListener('pagehide', padGone);
  requestAnimationFrame(padFrame);
}

function renderPadWhere(p) {
  const w = $('pad-where');
  let text = '', wait = false;
  if (p && p.where === 'browser' && p.browser === BROWSER_ID) text = '· THIS BROWSER';
  else if (p && p.where === 'browser' && p.connected) text = `· IN USE ON ${p.host}`;
  else if (!canReadPads) { text = "· THIS BROWSER CAN'T READ PADS HERE: USE CHROME"; wait = true; }
  else if (myPad.unknown) { text = `· PAD NOT RECOGNISED: ${myPad.unknown}`; wait = true; }
  else if (!myPad.seen) { text = '· PRESS A BUTTON ON YOUR PAD'; wait = true; }
  w.textContent = text;
  w.className = wait ? 'wait' : '';
}

// ---- SPEAKER: marty's volume (main.py runs amixer on a thread, then beeps at the new level)

function showVolume(reply) {
  const ok = reply && reply.ok;
  $('volume').disabled = !ok;
  if (ok) { $('volume').value = reply.level; $('volume-value').textContent = reply.level + '%'; }
  $('volume-status').textContent = ok ? '' : (reply && reply.error) || 'marty not reachable';
  if (!ok) $('volume-value').textContent = '—';
}

async function refreshVolume() {
  try { showVolume(await (await fetch('/api/volume')).json()); }
  catch (e) { showVolume(null); }
}

$('volume').oninput = () => { $('volume-value').textContent = $('volume').value + '%'; };
$('volume').onchange = async () => {   // on release, not every step of the drag
  const level = parseInt($('volume').value, 10);
  try {
    showVolume(await (await fetch('/api/volume', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                    body: JSON.stringify({ level }) })).json());
  } catch (e) { showVolume(null); }
};
