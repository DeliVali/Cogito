// <liquid-orb state="idle|thinking|responding|working|approval|done|error" size="104">
// COGITO's liquid orb, canvas 2D, no dependencies: the design canvas' drawing (COGITO v2), moved
// by what the model really does. What the app tells it:
//
//   orb.state = 'thinking'      or the attribute
//   orb.role('implementer')     whose hue the liquid takes (roles.js's names), or null
//   orb.context(0.42)           share of the model's window in use: the water inside
//   orb.tokens(n)               n pieces of the reply arrived: its ripple of voice
//   orb.toolStart() orb.toolEnd(ok)    a soft ring when a call ends, a shiver when it failed
//   orb.key() orb.swallow()     a letter written; a file attached
//   orb.onTap orb.onHold        pressed; pressed and held while there is work (it draws a ring)
//
// - Outline = a polar path with slow harmonics (liquid) + a light ripple as words arrive.
// - Interior: 4 palette blobs drifting + a current of light; specular and shadow are fixed.
// - A role's palette is the blue one turned to the theme's hue for that role (themes.css:
//   --hp plan, --hb build, --ha audit, --hm media, --ht the theme's own), with the same light and
//   depth at every stop, so only the colour changes.
// - Pull (like Mario 64's face): a point is grabbed and dragged; on release it snaps back,
//   overshoots and wobbles.
// - What is blurred is blurred once and kept as a picture; a blur on every frame was most of
//   what the orb cost.
// - Draws only as often as it needs (`_tick`): each frame costs the machine that also runs the
//   model. prefers-reduced-motion = one still frame per change.
(function () {
  if (customElements.get('liquid-orb')) return;
  const TAU = Math.PI * 2, clamp = (x, a, b) => Math.max(a, Math.min(b, x)), BUSY = { thinking: 1, responding: 1, working: 1 };
  const rgb = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
  const BLUE = ['#ffffff', '#e4eefa', '#bcd0ec', '#8aa6d2', '#6582b4'];
  const S = {
    idle:       { pal: ['#ffffff', '#edf1f7', '#cfd9e7', '#a3b2c8', '#8293ad'], amp: .012, flow: .15, talk: 0, dash: 0, pulse: 0, ok: 0, sat: 0, err: 0, br: 6.5 },
    thinking:   { pal: BLUE, amp: .026, flow: .8, talk: 0, dash: 1, pulse: 0, ok: 0, sat: 0, err: 0, br: 3.4 },
    responding: { pal: BLUE, amp: .03, flow: 1.0, talk: 1, dash: 0, pulse: 0, ok: 0, sat: 0, err: 0, br: 3 },
    working:    { pal: BLUE, amp: .024, flow: .95, talk: 0, dash: 0, pulse: 0, ok: 0, sat: 1, err: 0, br: 4 },
    approval:   { pal: ['#ffffff', '#f8f0dc', '#ead5a0', '#c9a95a', '#a3843c'], amp: .02, flow: .35, talk: 0, dash: 0, pulse: 1, ok: 0, sat: 0, err: 0, br: 5 },
    done:       { pal: ['#ffffff', '#e6f6f0', '#bfe6d6', '#86c7ae', '#5fa68d'], amp: .012, flow: .22, talk: 0, dash: 0, pulse: 0, ok: 1, sat: 0, err: 0, br: 6 },
    error:      { pal: ['#ffffff', '#f9e8e5', '#ecbfb8', '#cf8a81', '#ad645b'], amp: .016, flow: .25, talk: 0, dash: 0, pulse: 0, ok: 0, sat: 0, err: 1, br: 5 },
  };
  // OKLCH to sRGB, giving up chroma until the colour exists: a hue at one light and depth.
  const cube = (x) => x * x * x, srgb = (x) => (x <= .0031308 ? x * 12.92 : 1.055 * Math.pow(x, 1 / 2.4) - .055);
  function oklch(L, C, h) {
    for (let k = 0; ; k++, C *= .95) {
      const a = C * Math.cos(h * Math.PI / 180), b = C * Math.sin(h * Math.PI / 180), l = cube(L + .3963377774 * a + .2158037573 * b), m = cube(L - .1055613458 * a - .0638541728 * b), s = cube(L - .0894841775 * a - 1.2914855480 * b);
      const o = [4.0767416621 * l - 3.3077115913 * m + .2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - .3413193965 * s, -.0041960863 * l - .7034186147 * m + 1.7076147010 * s];
      if (k > 40 || (Math.min.apply(null, o) > -1e-3 && Math.max.apply(null, o) < 1.001)) return o.map((x) => Math.round(clamp(srgb(clamp(x, 0, 1)), 0, 1) * 255));
    }
  }
  const BLUES = [[.9446, .0191, -6], [.8519, .0446, -2.200], [.7203, .0720, 0], [.6050, .0840, 1.700]], GREYS = [[.9574, .0091, 0], [.8823, .0222, -2], [.7594, .0357, -1], [.6594, .0443, 0]];
  const turn = (stops, h, k, dl) => [[255, 255, 255]].concat(stops.map((q, i) => oklch(q[0] + dl * [.25, .5, 1, 1][i], q[1] * k, h + q[2])));
  function palettes(v) {
    const m = turn(BLUES, v.hm, 1.15 * v.kc, .01);
    return {
      idle: turn(GREYS, v.ht, 1, 0), work: turn(BLUES, v.hp, v.kc, 0), architect: turn(BLUES, v.hp, v.kc, 0), implementer: turn(BLUES, v.hb, v.kc, .04),
      verifier: turn(BLUES, v.ha, 1.05 * v.kc, -.05), researcher: turn(BLUES, v.ht, .22, -.09), image: m, video: m, model3d: m, audio: m, voice: m,
    };
  }
  const PLATINO = { hp: 259.3, hb: 214, ha: 308, hm: 345, ht: 259, kc: 1 };
  const KEYS = ['amp', 'flow', 'talk', 'dash', 'pulse', 'ok', 'sat', 'err', 'br'];
  class Drawing {
    constructor(cv, size) {
      this.cv = cv; this.ctx = cv.getContext('2d'); this.size = size; this.dpr = 1; this.t = 20; this.env = 0; this.voice = 0; this.lvl = .22; this.lvlT = .22; this.cur = null; this.changedAt = 0;
      this.g = { lx: 0, ly: 0, lvx: 0, lvy: 0, ta: 0, held: false, a: 0, sw: .6, gx: 0, gy: 0, px: 0, py: 0, x: 0, y: 0, vx: 0, vy: 0, m2: 0, v2: 0, m3: 0, v3: 0, sx: 0, vs: 0, rip: [] };
      this.pals = palettes(PLATINO); this.aim('idle', null);
    }
    aim(state, role) {
      if (state === 'done' && this.was !== 'done') this.doneT = this.t; this.was = state;
      const T = S[state] || S.idle; this.target = T; this.changedAt = performance.now();
      this.role = role; this.tp = state === 'idle' || !S[state] ? this.pals.idle : T.pal === BLUE ? this.pals[role] || this.pals.work : T.pal.map(rgb);
      if (!this.cur) this.cur = Object.assign({}, T, { pal: this.tp.map((c) => c.slice()) });
    }
    lively(now) { const g = this.g, R = this.size * .34; return g.held || g.rip.some(r => !r.soft) || now - this.changedAt < 350 || Math.hypot(g.x, g.y) > R * .012 || Math.abs(g.m2) + Math.abs(g.m3) + Math.abs(g.sx) > .045; }
    down(p, R) { const d = Math.hypot(p.x, p.y), g = this.g; g.held = true; g.a = g.ta = Math.atan2(p.y, p.x); g.sw = .5 + .45 * (1 - Math.min(1, d / R)); g.gx = g.px = p.x; g.gy = g.py = p.y; g.vx += Math.cos(g.a) * R * .25; g.vy += Math.sin(g.a) * R * .25; g.v2 += .15; }
    move(p) { this.g.px = p.x; this.g.py = p.y; }
    up() { const g = this.g; if (!g.held) return; g.held = false; const R = this.size * .34, L = Math.hypot(g.x, g.y) / R; g.v2 -= .9 * L + .2; g.v3 += .4 * L; g.vs += .7 * L + .15; this.ring((g.gx + g.x) / R, (g.gy + g.y) / R); }
    ring(x, y, soft) { this.g.rip.push({ x: x, y: y, t: 0, soft: soft }); if (this.g.rip.length > 3) this.g.rip.shift(); }
    step(dt) { this.t += dt; this.lvl += (this.lvlT - this.lvl) * (1 - Math.pow(.03, dt)); }
    /** The cast shadow and the two currents of light: they only move and turn. */
    sprites(R) {
      const s = this.size, d = this.dpr, id = s + '/' + d; if (this.spr && this.spr.id === id) return this.spr;
      const make = (px, f) => { const cv = document.createElement('canvas'); cv.width = cv.height = Math.ceil(px * d); const x = cv.getContext('2d'); x.scale(d, d); x.translate(px / 2, px / 2); f(x); return cv; };
      const arc = (r, w, len) => make(2 * R, (x) => { x.filter = `blur(${Math.max(1, R * .07)}px)`; x.lineCap = 'round'; x.lineWidth = w; x.strokeStyle = '#fff'; x.beginPath(); x.arc(0, 0, r, 0, len); x.stroke(); });
      return (this.spr = { id: id, arcA: arc(R * .52, R * .16, 1.5), arcB: arc(R * .36, R * .12, 1.2),
        shadow: make(s, (x) => { x.shadowColor = 'rgba(40,60,110,.12)'; x.shadowBlur = s * .07 * d; x.shadowOffsetX = 2 * s * d; x.fillStyle = '#000'; x.beginPath(); x.arc(-2 * s, 0, R, 0, TAU); x.fill(); }) });
    }
    draw(dt) {
      const c = this.ctx, s = this.size, m = s / 2, R = s * .34, t = this.t, cur = this.cur;
      const k = dt ? 1 - Math.pow(.06, dt) : 1;
      KEYS.forEach(key => { cur[key] += (this.target[key] - cur[key]) * k; });
      cur.pal.forEach((p, i) => { for (let j = 0; j < 3; j++) p[j] += (this.tp[i][j] - p[j]) * k; });
      const col = (i, a) => `rgba(${cur.pal[i].map(Math.round).join(',')},${a == null ? 1 : a})`;

      // "speaking" envelope (light): fast attack, slow decay
      const raw = Math.min(1, this.voice);
      this.env += (raw - this.env) * (1 - Math.pow(raw > this.env ? 1e-5 : .16, dt)); this.voice *= Math.pow(.05, dt);
      const env = Math.max(0, Math.min(1, this.env));

      const d = this.dpr; c.setTransform(d, 0, 0, d, s * .3 * d, s * .3 * d);
      c.clearRect(-s * .3, -s * .3, s * 1.6, s * 1.6);
      c.save();
      const jz = this.g.sx * .06; c.translate(m, m + R); c.scale(1 + jz, 1 - jz); c.translate(-m, -m - R);
      if (cur.pulse > .01) {
        const gp = cur.pulse * (.28 + .22 * Math.sin(t * TAU / 1.6));
        const hg = c.createRadialGradient(m, m, R * .85, m, m, R * 1.42);
        hg.addColorStop(0, `rgba(226,184,72,${gp})`); hg.addColorStop(1, 'rgba(226,184,72,0)');
        c.fillStyle = hg; c.fillRect(-s * .3, -s * .3, s * 1.6, s * 1.6);
      }
      if (cur.err > .01) {
        const gl = cur.err * (.35 + .25 * Math.sin(t * TAU / 2.6));
        const hg = c.createRadialGradient(m, m, R * .8, m, m, R * 1.45);
        hg.addColorStop(0, `rgba(220,120,110,${gl})`); hg.addColorStop(1, 'rgba(220,120,110,0)');
        c.fillStyle = hg; c.fillRect(-s * .3, -s * .3, s * 1.6, s * 1.6);
      }

      // pull: follows the pointer while held; on release, a soft spring that overshoots and wobbles (jelly)
      const gs = this.g;
      for (let left = dt; left > 1e-6; left -= .034) {
        const dt = Math.min(left, .034);
        let tx = 0, ty = 0;
        if (gs.held) { tx = gs.px - gs.gx; ty = gs.py - gs.gy; const L = Math.hypot(tx, ty), mx = R * .3; if (L > 0) { const k2 = mx * Math.tanh(L / mx) / L; tx *= k2; ty *= k2; } }
        const kk = gs.held ? 55 : 70, cc = gs.held ? 11 : 3.4;
        gs.vx += (kk * (tx - gs.x) - cc * gs.vx) * dt; gs.x += gs.vx * dt;
        gs.vy += (kk * (ty - gs.y) - cc * gs.vy) * dt; gs.y += gs.vy * dt;
        gs.v2 += (-80 * gs.m2 - 2 * gs.v2) * dt; gs.m2 += gs.v2 * dt;
        gs.v3 += (-140 * gs.m3 - 2.6 * gs.v3) * dt; gs.m3 += gs.v3 * dt;
        gs.vs += (-55 * gs.sx - 2 * gs.vs) * dt; gs.sx += gs.vs * dt;
        if (gs.held && Math.hypot(tx, ty) > R * .03) { const da0 = Math.atan2(gs.gy + gs.y, gs.gx + gs.x); gs.ta = da0; }
        let dA = gs.ta - gs.a; dA = Math.atan2(Math.sin(dA), Math.cos(dA)); gs.a += dA * Math.min(1, dt * 4);
        gs.lvx += (30 * (gs.x - gs.lx) - 4 * gs.lvx) * dt; gs.lx += gs.lvx * dt;
        gs.lvy += (30 * (gs.y - gs.ly) - 4 * gs.lvy) * dt; gs.ly += gs.lvy * dt;
        gs.rip.forEach(r => r.t += dt); gs.rip = gs.rip.filter(r => r.t < 1.1);
      }
      const GL = Math.hypot(gs.x, gs.y), pw = 1.6 + 1.2 * (1 - gs.sw);
      const pull = a => { let df = a - gs.a; df = Math.atan2(Math.sin(df), Math.cos(df)); const w = Math.pow((1 + Math.cos(df)) / 2, pw); return { w, modes: gs.m2 * .05 * Math.cos(2 * df) + gs.m3 * .025 * Math.cos(3 * df + .6) }; };
      const breathe = .016 * Math.sin(t * TAU / cur.br) + cur.sat * .032 * Math.sin(t * TAU / 1.2);
      const N = 64, pts = [], X0 = m - R * 1.5, W0 = R * 3;
      const wp = .6 * Math.sin(t * .37), wq = .5 * Math.sin(t * .29 + 1.7);
      for (let i = 0; i < N; i++) {
        const a = i / N * TAU;
        const w = cur.amp * (.55 * Math.sin(3 * a + t * .9 + wp) + .35 * Math.sin(5 * a - t * 1.3 + 1.3 + wq) + .45 * Math.sin(2 * a + t * .55 + 2.1 - wp))
          + env * .045 * (.6 * Math.sin(4 * a + t * 3.1) + .4 * Math.sin(6 * a - t * 3.7 + .8));
        const pl = pull(a), r = R * (1 + breathe + w + pl.modes) - GL * .12 * (1 - pl.w);
        pts.push([m + Math.cos(a) * r + gs.x * pl.w, m + Math.sin(a) * r + gs.y * pl.w]);
      }
      const path = () => {
        c.beginPath();
        const L = pts.length, p0 = pts[L - 1], p1 = pts[0];
        c.moveTo((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2);
        for (let i = 0; i < L; i++) { const a = pts[i], b = pts[(i + 1) % L]; c.quadraticCurveTo(a[0], a[1], (a[0] + b[0]) / 2, (a[1] + b[1]) / 2); }
        c.closePath();
      };

      // cast shadow
      const S = this.sprites(R); c.drawImage(S.shadow, m - s * .5 + gs.x * .5, m - s * .5 + gs.y * .5 + s * .035, s, s);
      path(); c.fillStyle = col(2, .6); c.fill();

      // liquid interior
      c.save(); path(); c.clip();
      let g = c.createRadialGradient(m - R * .3, m - R * .42, R * .04, m, m, R * 1.2);
      [[0, 0, .95], [.26, 1, .85], [.58, 2, .78], [.86, 3, .82], [1, 4, .9]].forEach(([o, i, a]) => g.addColorStop(o, col(i, a)));
      c.fillStyle = g; c.fillRect(X0, X0, W0, W0);
      const F = t * cur.flow, pushX = gs.lx * .9, pushY = gs.ly * .9;
      [[1, .55, .9, 0], [4, .6, .8, 2.1], [2, .5, .7, 4.2], [0, .35, .55, 1.1]].forEach(([pi, al, rr, off], j) => {
        const a = F * (.55 + j * .17) + off;
        const x = m + Math.cos(a) * R * .42 + pushX * (1 - j * .18), y = m + Math.sin(a * 1.27 + j) * R * .38 + pushY * (1 - j * .18);
        const rad = R * rr * (1 + .12 * Math.sin(F * 1.3 + j));
        const bg = c.createRadialGradient(x, y, 0, x, y, rad);
        bg.addColorStop(0, col(pi, al * .7)); bg.addColorStop(1, col(pi, 0));
        c.fillStyle = bg; c.fillRect(X0, X0, W0, W0);
      });
      // water surface inside the glass
      const dt0 = this.t - (this.doneT || 0), ez = x => 1 - Math.pow(1 - Math.max(0, Math.min(1, x)), 3);
      const lvl = m + R * this.lvl, wa = R * (.03 + .035 * cur.flow);
      c.beginPath(); c.moveTo(m - R * 1.2, m + R * 1.2);
      for (let x = -1.2; x <= 1.21; x += .05) c.lineTo(m + x * R, lvl + Math.sin(x * 3.2 + t * 1.3 * (.4 + cur.flow)) * wa + Math.sin(x * 5.1 - t * .9) * wa * .4);
      c.lineTo(m + R * 1.2, m + R * 1.2); c.closePath();
      c.fillStyle = col(3, .14); c.fill();
      // currents of light (a second one appears while "working", and everything flows faster)
      const arc = (img, x, y, turn, al) => { c.save(); c.globalAlpha = al; c.translate(x, y); c.rotate(turn); c.drawImage(img, -R, -R, 2 * R, 2 * R); c.restore(); };
      arc(S.arcA, m + Math.sin(F * .7) * R * .1, m + R * .08, F * .9, .34);
      if (cur.sat > .01) arc(S.arcB, m - Math.sin(F * .6) * R * .08, m - R * .05, -F * 1.3, .28 * cur.sat);
      gs.rip.forEach(rp => { const p = rp.t / 1.1, rr = R * (.1 + 1.5 * p), al = .45 * (1 - p) * (1 - p), w = R * (.09 * (1 - p) + .02); [[w * 1.5, .4], [w * .8, .6]].forEach(([lw, k]) => { c.strokeStyle = 'rgba(255,255,255,' + al * k + ')'; c.lineWidth = lw; c.beginPath(); c.arc(m + rp.x * R, m + rp.y * R, rr, 0, TAU); c.stroke(); }); });
      if (GL > 1) { const nx = m + Math.cos(gs.a) * R * .7 + gs.x * .8, ny = m + Math.sin(gs.a) * R * .7 + gs.y * .8, ng = c.createRadialGradient(nx, ny, 0, nx, ny, R * .5); ng.addColorStop(0, 'rgba(255,255,255,' + Math.min(.4, GL / R * .5) + ')'); ng.addColorStop(1, 'rgba(255,255,255,0)'); c.fillStyle = ng; c.fillRect(X0, X0, W0, W0); }
      g = c.createRadialGradient(m - R * .1, m - R * .15, R * .55, m, m, R * 1.08);
      g.addColorStop(0, col(3, 0)); g.addColorStop(1, col(3, .38));
      c.fillStyle = g; c.fillRect(X0, X0, W0, W0);
      g = c.createRadialGradient(m + R * .2, m + R * .75, 0, m + R * .2, m + R * .75, R * .5);
      g.addColorStop(0, 'rgba(255,255,255,.55)'); g.addColorStop(1, 'rgba(255,255,255,0)');
      c.fillStyle = g; c.fillRect(X0, X0, W0, W0);
      // glass rim: lit on top, fading toward the bottom
      g = c.createLinearGradient(0, m - R, 0, m + R);
      g.addColorStop(0, 'rgba(255,255,255,.95)'); g.addColorStop(.5, 'rgba(255,255,255,.15)'); g.addColorStop(1, 'rgba(255,255,255,.5)');
      path(); c.strokeStyle = g; c.lineWidth = Math.max(1.5, R * .05); c.stroke();
      c.restore();

      // fixed specular highlight
      c.save(); c.translate(m - R * .33 + pushX * .35, m - R * .44 + pushY * .35); c.rotate(-.55); c.scale(1, .6);
      g = c.createRadialGradient(0, 0, 0, 0, 0, R * .38);
      g.addColorStop(0, 'rgba(255,255,255,.8)'); g.addColorStop(.45, 'rgba(255,255,255,.28)'); g.addColorStop(1, 'rgba(255,255,255,0)');
      c.fillStyle = g; c.beginPath(); c.arc(0, 0, R * .38, 0, TAU); c.fill(); c.restore();
      c.save(); c.translate(m - R * .4 + pushX * .35, m - R * .52 + pushY * .35); c.rotate(-.55); c.scale(1, .45);
      c.fillStyle = 'rgba(255,255,255,.92)'; c.beginPath(); c.arc(0, 0, R * .13, 0, TAU); c.fill(); c.restore();
      path(); c.strokeStyle = col(4, .28); c.lineWidth = 1; c.stroke();
      if (cur.pulse > .01) { path(); c.strokeStyle = `rgba(240,200,90,${(.45 + .4 * Math.sin(t * TAU / 1.6)) * cur.pulse})`; c.lineWidth = Math.max(1.5, R * .06); c.stroke(); }
      if (cur.err > .01) { path(); c.fillStyle = `rgba(255,236,232,${cur.err * (.12 + .12 * Math.sin(t * TAU / 2.6))})`; c.fill(); }

      // per-state overlays
      if (cur.dash > .01) {
        c.save(); c.setLineDash([s * .022, s * .03]); c.lineDashOffset = -t * s * .06;
        c.strokeStyle = `rgba(60,90,160,${.6 * cur.dash})`; c.lineWidth = 1.5;
        c.beginPath(); c.arc(m, m, R * 1.3, 0, TAU); c.stroke(); c.restore();
      }
      if (cur.ok > .01) {
        const p = (dt0 % 3.4) / 3.4;
        if (p < .3) {
          const sp = ez(p / .3);
          c.save(); path(); c.clip(); c.translate(m, m); c.rotate(-.75);
          const x = (-1.4 + 2.8 * sp) * R, lg = c.createLinearGradient(x - R * .28, 0, x + R * .28, 0);
          lg.addColorStop(0, 'rgba(255,255,255,0)'); lg.addColorStop(.5, `rgba(255,255,255,${.8 * cur.ok})`); lg.addColorStop(1, 'rgba(255,255,255,0)');
          c.fillStyle = lg; c.fillRect(-R * 1.6, -R * 1.6, R * 3.2, R * 3.2); c.restore();
        }
        [[.66, -.66, 0], [.95, -.18, .08], [.28, -1.0, .15]].forEach(([sx, sy, d]) => {
          const q = p - .2 - d; if (q <= 0 || q >= .32) return;
          const a = Math.sin(q / .32 * Math.PI) * cur.ok, x = m + sx * R * 1.1, y = m + sy * R * 1.1, r = R * .16 * a;
          c.save(); c.translate(x, y); c.rotate(q * 2); c.fillStyle = `rgba(255,255,255,${a})`;
          c.shadowColor = 'rgba(160,230,200,.9)'; c.shadowBlur = R * .12;
          c.beginPath(); c.moveTo(0, -r); c.quadraticCurveTo(0, 0, r, 0); c.quadraticCurveTo(0, 0, 0, r); c.quadraticCurveTo(0, 0, -r, 0); c.quadraticCurveTo(0, 0, 0, -r); c.fill();
          c.restore();
        });
      }
      c.restore();
    }
  }

  /** How long after its last change the orb goes on moving at rest, in ms. */
  const REST = 8000;
  /** A press this long starts drawing the ring, and this much later it stops the work. */
  const HOLD_AFTER = 220, HOLD_FOR = 700;

  class LiquidOrb extends HTMLElement {
    static get observedAttributes() { return ['state', 'size']; }
    constructor() {
      super();
      this.cv = document.createElement('canvas'); this.cv.style.display = 'block';
      this.attachShadow({ mode: 'open' }).appendChild(this.cv);
      this.d = new Drawing(this.cv, this.size); this.roleName = null; this.onTap = null; this.onHold = null;
      this.raf = 0; this.timer = 0; this.until = 0; this.seen = 0; this.last = 0; this.press = null; this.held = 0; this.off = [];
      this._tick = this._tick.bind(this);
    }
    get state() { return this.getAttribute('state') || 'idle'; }
    set state(name) { this.setAttribute('state', name); }
    get size() { return +this.getAttribute('size') || 104; }
    set size(px) { this.setAttribute('size', px); }
    attributeChangedCallback(name, before, now) {
      if (before === now) return;
      if (name === 'size') { if (this.isConnected) this._resize(); return; }
      this.d.aim(this.state, this.roleName);
      if (now === 'error') this.d.g.v3 += 1.2;
      this._wake(now === 'done' ? 2600 : 450);
    }
    connectedCallback() {
      this.style.display = 'inline-block';
      const m = matchMedia('(prefers-reduced-motion: reduce)'); this.reduced = m.matches;
      const on = (el, n, f) => { el.addEventListener(n, f); this.off.push(() => el.removeEventListener(n, f)); };
      on(m, 'change', () => { this.reduced = m.matches; this._wake(100); });
      on(window, 'focus', () => this._wake(200));
      on(document, 'visibilitychange', () => { if (!document.hidden) this._wake(200); });
      on(document, 'cogito-appearance', () => this._hues());
      this._touch(on); this._resize(); this._hues();
      this.d.cur.pal = this.d.tp.map((c) => c.slice()); this.d.lvl = this.d.lvlT; this.d.draw(0); this._wake(400);
    }
    disconnectedCallback() { cancelAnimationFrame(this.raf); clearTimeout(this.timer); this.raf = this.timer = 0; this.off.forEach((f) => f()); this.off = []; }

    // -- what the app tells it --------------------------------------------------------------
    role(name) { name = name || null; if (name === this.roleName) return; this.roleName = name; this.d.aim(this.state, name); if (name) this.d.g.vs += .3; this._wake(450); }
    context(part) { const y = .62 - 1.1 * clamp(part || 0, 0, 1); if (Math.abs(y - this.d.lvlT) < .002) return; this.d.lvlT = y; this._go(900); }
    tokens(n) { this.d.voice = Math.min(1.1, this.d.voice + .1 + (n || 1) * .05); this._go(0); }
    toolStart() { this._go(300); }
    toolEnd(ok) { if (ok === false) { this.d.g.v3 += 1.4; this.d.g.v2 -= 1; } else this.d.ring((Math.random() - .5) * .9, .25, true); this._go(300); }
    key() { this.d.g.vx -= this.d.size * .075; this._wake(300); }
    swallow() { this.d.g.vs += 1.3; this.d.ring(0, -.6); this._wake(600); }

    // -- when to draw -----------------------------------------------------------------------
    _resize() {
      const s = this.size, d = Math.min(window.devicePixelRatio || 1, 2), box = s * 1.6; this.d.size = s; this.d.dpr = d;
      this.cv.width = this.cv.height = Math.round(box * d); this.cv.style.width = this.cv.style.height = box + 'px'; this.cv.style.margin = -(s * .3) + 'px';
      this.style.width = this.style.height = s + 'px'; this.d.draw(0);
    }
    /** The roles' hues in the theme on the page. */
    _hues() {
      const css = getComputedStyle(this), v = {};
      for (const k in PLATINO) { const n = parseFloat(css.getPropertyValue('--' + k)); v[k] = isNaN(n) ? PLATINO[k] : n; }
      this.d.pals = palettes(v); this.d.aim(this.state, this.roleName); this._wake(900);
    }
    /** While it works its own pace already shows what arrives; only a still orb is woken. */
    _go(ms) { if (!(BUSY[this.state] && (this.raf || this.timer))) this._wake(ms); }
    _wake(ms) {
      if (!this.isConnected) return;
      const now = performance.now(); this.seen = now; this.until = Math.max(this.until, now + ms);
      if (this.reduced) { this.d.lvl = this.d.lvlT; this.d.draw(0); return; }
      // A resting orb waits up to 100 ms for its next frame: what just happened should not.
      if (this.timer && this.slow) { clearTimeout(this.timer); this.timer = 0; }
      if (!this.raf && !this.timer) { if (now - this.last > 200) this.last = now - 16; this.raf = requestAnimationFrame(this._tick); }
    }
    /** Frames a second: 60 under the finger, 30 while it springs, 20 in the change between two
     * states, 12 as it works (5 behind another window), 10 as it settles, and none `REST`
     * after the last thing that happened, at rest or waiting for the person. Through a timer
     * and not by skipping display frames: at 144 Hz that would still wake 144 times. */
    _tick(now) {
      this.raf = 0; if (document.hidden) return;
      const dt = clamp((now - this.last) / 1000, .001, .1); this.last = now;
      this._hold(); this.d.step(dt); this.d.draw(dt); if (this.held > 0) this._ring();
      if (this.press) { this.slow = false; this.raf = requestAnimationFrame(this._tick); return; }
      const busy = BUSY[this.state], live = this.d.lively(now), change = live || now < this.until; this.slow = !change;
      const gap = !document.hasFocus() ? (busy ? 200 : 0) : live ? 33 : change ? 50 : busy ? 83 : now - this.seen < REST ? 100 : 0;
      if (gap) this.timer = setTimeout(() => { this.timer = 0; this.raf = requestAnimationFrame(this._tick); }, gap - 9);
    }

    // -- touch ------------------------------------------------------------------------------
    _touch(on) {
      const cv = this.cv, R = () => this.d.size * .34, box = () => this.d.size * 1.6;
      const at = (e) => { const r = cv.getBoundingClientRect(), k = box() / (r.width || box()); return { x: (e.clientX - r.left) * k - box() / 2, y: (e.clientY - r.top) * k - box() / 2 }; };
      on(cv, 'pointerdown', (e) => {
        const p = at(e); if (e.button || Math.hypot(p.x, p.y) > R() * 1.12) return;
        // A finger trembles: it may move over the orb and still be a tap or a hold.
        this.press = { x: p.x, y: p.y, far: 0, most: e.pointerType === 'mouse' ? 7 : R() * .6, at: performance.now(), done: false };
        if (!this.reduced) this.d.down(p, R()); try { cv.setPointerCapture(e.pointerId); } catch (_) {} this._wake(500);
        this.dispatchEvent(new CustomEvent('orb-press', { detail: true }));
      });
      on(cv, 'pointermove', (e) => { const q = this.press; if (!q) return; const p = at(e); q.far = Math.max(q.far, Math.hypot(p.x - q.x, p.y - q.y)); this.d.move(p); });
      const up = (e) => {
        const q = this.press; if (!q) return; this.press = null; this.held = 0; this.d.up(); this._wake(900);
        this.dispatchEvent(new CustomEvent('orb-press', { detail: false }));
        if (e.type === 'pointerup' && !q.done && q.far < q.most && performance.now() - q.at < 450 && this.onTap) this.onTap();
      };
      ['pointerup', 'pointercancel', 'lostpointercapture'].forEach((n) => on(cv, n, up));
      on(cv, 'pointerenter', () => this._wake(0));
      on(cv, 'contextmenu', (e) => { if (e.pointerType !== 'mouse') e.preventDefault(); });
      cv.style.touchAction = 'none'; cv.style.userSelect = 'none';
    }
    _hold() {
      const q = this.press, can = q && !q.done && q.far < q.most && this.onHold && (BUSY[this.state] || this.state === 'approval');
      this.held = can ? clamp((performance.now() - q.at - HOLD_AFTER) / HOLD_FOR, 0, 1) : 0;
      if (this.held >= 1) { q.done = true; this.held = 0; this.onHold(); }
    }
    _ring() { const c = this.d.ctx, R = this.d.size * .34, m = this.d.size / 2; c.strokeStyle = 'rgba(178,70,58,.95)'; c.lineWidth = Math.max(2, R * .08); c.lineCap = 'round'; c.beginPath(); c.arc(m, m, R * 1.17, -Math.PI / 2, -Math.PI / 2 + TAU * this.held); c.stroke(); }
  }
  customElements.define('liquid-orb', LiquidOrb);
})();
