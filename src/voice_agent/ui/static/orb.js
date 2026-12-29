/**
 * Original real-time WebGL SDF raymarched 3D Electric-Blue AI Core.
 *
 * Visual direction inspired by "Reactive Orb" by vladkolokolnikov (CC BY 4.0)
 * on Spline Community (https://app.spline.design/community/file/306ca2a5-d1ab-46ac-a27c-198575c82db0).
 * Recolored strictly to Voice Agent Midnight Black / Deep Navy / Electric Blue (#155EEF) /
 * Bright Blue (#3B82F6) / Alert Red (#EF3340).
 *
 * Supports multiple mounted canvases (Landing Hero & Voice Simulator) and
 * workflow-linked states: idle | listening | processing | speaking | error.
 * Zero external dependencies, zero CDN fetch, Canvas 2D fallback, and
 * `prefers-reduced-motion: reduce` compliance.
 */
(function () {
  const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const MODES = {
    idle:       { c1: [0.082, 0.369, 0.937], c2: [0.035, 0.098, 0.255], rim: [0.231, 0.510, 0.965], speed: 0.48 },
    listening:  { c1: [0.231, 0.510, 0.965], c2: [0.055, 0.145, 0.365], rim: [0.920, 0.955, 1.000], speed: 1.05 },
    processing: { c1: [0.082, 0.369, 0.937], c2: [0.045, 0.130, 0.320], rim: [0.376, 0.647, 0.980], speed: 1.35 },
    speaking:   { c1: [0.231, 0.510, 0.965], c2: [0.060, 0.160, 0.380], rim: [0.859, 0.918, 0.996], speed: 0.85 },
    error:      { c1: [0.937, 0.200, 0.251], c2: [0.260, 0.035, 0.055], rim: [0.988, 0.647, 0.647], speed: 0.72 },
  };

  let targetMX = 0, targetMY = 0;
  let mx = 0, my = 0;
  const instances = [];

  if (!prefersReduced) {
    window.addEventListener("pointermove", (ev) => {
      targetMX = Math.max(-1, Math.min(1, (ev.clientX / window.innerWidth - 0.5) * 2));
      targetMY = Math.max(-1, Math.min(1, (ev.clientY / window.innerHeight - 0.5) * 2));
    });
  }

  function createOrbInstance(canvas) {
    const inst = {
      canvas,
      modeName: "idle",
      target: MODES.idle,
      c1: [...MODES.idle.c1],
      c2: [...MODES.idle.c2],
      rim: [...MODES.idle.rim],
      speed: MODES.idle.speed,
      t: 1.25,
      render: () => {},
    };

    const gl = canvas.getContext("webgl", { alpha: true, antialias: true, premultipliedAlpha: false });

    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const rect = canvas.getBoundingClientRect();
      const base = rect.width || parseFloat(canvas.getAttribute("width")) || 380;
      const size = Math.max(240, Math.round(base * dpr));
      if (canvas.width !== size || canvas.height !== size) {
        canvas.width = size;
        canvas.height = size;
      }
    }

    if (gl) {
      const vertSrc = `
        attribute vec2 aPos;
        void main() { gl_Position = vec4(aPos, 0.0, 1.0); }
      `;

      const fragSrc = `
        precision highp float;
        uniform vec2 uRes;
        uniform float uTime;
        uniform vec2 uMouse;
        uniform vec3 uC1;
        uniform vec3 uC2;
        uniform vec3 uRim;

        mat2 rot(float a) {
          float c = cos(a), s = sin(a);
          return mat2(c, -s, s, c);
        }

        float gyroid(vec3 p) { return dot(sin(p), cos(p.yzx)); }

        float fbmSculpt(vec3 p, float t) {
          vec3 q = p * 2.3;
          q.xz *= rot(t * 0.25);
          q.xy *= rot(t * 0.16);
          float d = 0.52 * gyroid(q + t * 0.34);
          q = q * 1.92 + vec3(1.5, -2.1, 0.8);
          d += 0.28 * gyroid(q - t * 0.40);
          return d;
        }

        float sdTorus(vec3 p, vec2 t) {
          vec2 q = vec2(length(p.xz) - t.x, p.y);
          return length(q) - t.y;
        }

        vec2 mapScene(vec3 p) {
          vec3 sp = p;
          sp.xz *= rot(uMouse.x * 0.40 + uTime * 0.14);
          sp.yz *= rot(uMouse.y * 0.28 + sin(uTime * 0.22) * 0.08);

          float wave = fbmSculpt(normalize(sp + 1e-4) * 1.32, uTime);
          float orbDist = length(sp) - (0.74 + wave * 0.082);

          vec3 r1 = sp;
          r1.xy *= rot(0.58 + uTime * 0.22);
          r1.yz *= rot(0.84);
          float ring1 = sdTorus(r1, vec2(1.10, 0.022));

          vec3 r2 = sp;
          r2.xz *= rot(-0.42 - uTime * 0.16);
          r2.xy *= rot(-0.90);
          float ring2 = sdTorus(r2, vec2(1.24, 0.015));

          vec2 res = vec2(orbDist, 1.0);
          if (ring1 < res.x) res = vec2(ring1, 2.0);
          if (ring2 < res.x) res = vec2(ring2, 3.0);
          return res;
        }

        vec3 calcNormal(vec3 p) {
          const vec2 e = vec2(0.0025, -0.0025);
          return normalize(
            e.xyy * mapScene(p + e.xyy).x +
            e.yyx * mapScene(p + e.yyx).x +
            e.yxy * mapScene(p + e.yxy).x +
            e.xxx * mapScene(p + e.xxx).x
          );
        }

        float calcAO(vec3 pos, vec3 nor) {
          float occ = 0.0;
          float sca = 1.0;
          for (int i = 0; i < 4; i++) {
            float h = 0.04 + 0.12 * float(i);
            occ += (h - mapScene(pos + h * nor).x) * sca;
            sca *= 0.72;
          }
          return clamp(1.0 - 1.8 * occ, 0.0, 1.0);
        }

        // Subtle orbiting star/energy particles
        float particles(vec2 uv, float t) {
          float acc = 0.0;
          for (int i = 0; i < 12; i++) {
            float fi = float(i);
            float ang = fi * 0.5236 + t * (0.18 + mod(fi, 3.0) * 0.05);
            float rad = 0.27 + 0.14 * sin(fi * 2.1 + t * 0.35);
            vec2 pos = vec2(cos(ang) * rad, sin(ang) * rad * 0.68);
            float d = length(uv - pos);
            acc += smoothstep(0.009, 0.0, d) * (0.35 + 0.35 * sin(t * 1.4 + fi));
          }
          return acc;
        }

        void main() {
          vec2 uv = (gl_FragCoord.xy - 0.5 * uRes) / min(uRes.x, uRes.y);
          vec3 ro = vec3(uMouse.x * 0.16, -uMouse.y * 0.12, 5.65);
          vec3 rd = normalize(vec3(uv, -1.72));

          float t = 0.0;
          float matId = 0.0;
          bool hit = false;
          for (int i = 0; i < 76; i++) {
            vec3 p = ro + rd * t;
            vec2 d = mapScene(p);
            if (d.x < 0.002) { hit = true; matId = d.y; break; }
            t += d.x * 0.85;
            if (t > 10.8) break;
          }

          float dist = length(uv);
          float edgeFade = 1.0 - smoothstep(0.32, 0.49, dist);
          float glow = exp(-dist * 2.9) * 0.38 * edgeFade;
          float pts = particles(uv, uTime) * edgeFade;

          vec3 col = uC1 * glow + uRim * pts * 0.85;
          float alpha = clamp(glow * 1.2 + pts * 0.7, 0.0, 1.0);

          if (hit) {
            vec3 p = ro + rd * t;
            vec3 n = calcNormal(p);
            vec3 v = normalize(ro - p);
            float ao = calcAO(p, n);

            vec3 lKey = normalize(vec3(2.4, 2.9, 3.2));
            vec3 lFill = normalize(vec3(-2.6, -1.0, 1.8));
            vec3 lRim = normalize(vec3(-0.7, 1.8, -2.5));

            float diffKey = max(dot(n, lKey), 0.0);
            float diffFill = max(dot(n, lFill), 0.0);
            float fresnel = pow(1.0 - max(dot(n, v), 0.0), 3.1);

            vec3 hKey = normalize(lKey + v);
            float specClear = pow(max(dot(n, hKey), 0.0), 92.0);
            float specBroad = pow(max(dot(n, hKey), 0.0), 18.0);
            vec3 hRim = normalize(lRim + v);
            float backLight = pow(max(dot(n, hRim), 0.0), 10.0);

            if (matId < 1.5) {
              float sculpt = fbmSculpt(normalize(p) * 1.32, uTime);
              vec3 base = mix(uC2, uC1, smoothstep(-0.72, 0.82, sculpt));
              float sss = pow(clamp(dot(v, -lKey + n * 0.55), 0.0, 1.0), 2.3);
              col = base * (0.26 * ao + 0.80 * diffKey + 0.28 * diffFill);
              col += uC1 * sss * 0.52;
              col += uRim * (fresnel * 1.05 + backLight * 0.36);
              col += vec3(0.95, 0.97, 1.0) * (specClear * 1.2 + specBroad * 0.24);
              alpha = 1.0;
            } else {
              vec3 ringBase = mix(uC2, uRim, matId > 2.5 ? 0.58 : 0.82);
              col = ringBase * (0.34 + 0.92 * diffKey + 0.30 * diffFill);
              col += uRim * fresnel * 0.78;
              col += vec3(0.96, 0.98, 1.0) * specClear * 0.95;
              alpha = 0.95;
            }

            col = col / (col + vec3(0.74));
            col = pow(max(col, 0.0), vec3(0.92));
          }

          gl_FragColor = vec4(col, alpha);
        }
      `;

      function compile(type, src) {
        const s = gl.createShader(type);
        gl.shaderSource(s, src);
        gl.compileShader(s);
        return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
      }

      const vs = compile(gl.VERTEX_SHADER, vertSrc);
      const fs = compile(gl.FRAGMENT_SHADER, fragSrc);

      if (vs && fs) {
        const prog = gl.createProgram();
        gl.attachShader(prog, vs);
        gl.attachShader(prog, fs);
        gl.linkProgram(prog);
        gl.useProgram(prog);

        const buf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, buf);
        gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
        const aPos = gl.getAttribLocation(prog, "aPos");
        gl.enableVertexAttribArray(aPos);
        gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);

        const uRes = gl.getUniformLocation(prog, "uRes");
        const uTime = gl.getUniformLocation(prog, "uTime");
        const uMouse = gl.getUniformLocation(prog, "uMouse");
        const uC1 = gl.getUniformLocation(prog, "uC1");
        const uC2 = gl.getUniformLocation(prog, "uC2");
        const uRim = gl.getUniformLocation(prog, "uRim");

        inst.render = () => {
          const rect = canvas.getBoundingClientRect();
          if (rect.width === 0 || rect.height === 0) return; // Skip hidden tabs
          resize();
          gl.useProgram(prog);
          gl.viewport(0, 0, canvas.width, canvas.height);
          gl.clearColor(0, 0, 0, 0);
          gl.clear(gl.COLOR_BUFFER_BIT);
          gl.uniform2f(uRes, canvas.width, canvas.height);
          gl.uniform1f(uTime, inst.t);
          gl.uniform2f(uMouse, mx, my);
          gl.uniform3fv(uC1, inst.c1);
          gl.uniform3fv(uC2, inst.c2);
          gl.uniform3fv(uRim, inst.rim);
          gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        };
        return inst;
      }
    }

    // Honest Canvas 2D fallback when WebGL is unavailable
    const ctx = canvas.getContext("2d");
    inst.render = () => {
      if (!ctx) return;
      resize();
      const w = canvas.width, h = canvas.height;
      const cx = w / 2, cy = h / 2, r = Math.min(w, h) * 0.34;
      ctx.clearRect(0, 0, w, h);
      const g = ctx.createRadialGradient(cx - r * 0.3, cy - r * 0.3, r * 0.1, cx, cy, r);
      g.addColorStop(0, "rgba(59, 130, 246, 0.95)");
      g.addColorStop(0.55, "rgba(21, 94, 239, 0.72)");
      g.addColorStop(1, "rgba(8, 11, 18, 0.98)");
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.fill();
    };
    return inst;
  }

  function lerp3(cur, tgt, k) {
    cur[0] += (tgt[0] - cur[0]) * k;
    cur[1] += (tgt[1] - cur[1]) * k;
    cur[2] += (tgt[2] - cur[2]) * k;
  }

  let lastTs = performance.now();
  function loop(now) {
    const dt = Math.min(0.05, (now - lastTs) / 1000);
    lastTs = now;
    mx += (targetMX - mx) * Math.min(1, dt * 4);
    my += (targetMY - my) * Math.min(1, dt * 4);
    for (const inst of instances) {
      inst.speed += (inst.target.speed - inst.speed) * Math.min(1, dt * 3);
      inst.t += dt * inst.speed;
      lerp3(inst.c1, inst.target.c1, Math.min(1, dt * 3));
      lerp3(inst.c2, inst.target.c2, Math.min(1, dt * 3));
      lerp3(inst.rim, inst.target.rim, Math.min(1, dt * 3));
      inst.render();
    }
    requestAnimationFrame(loop);
  }

  document.querySelectorAll("[data-orb]").forEach((el) => instances.push(createOrbInstance(el)));

  window.VoiceAgentOrb = {
    setMode(mode, label) {
      const m = MODES[mode] ? mode : "idle";
      for (const inst of instances) {
        inst.modeName = m;
        inst.target = MODES[m];
        if (prefersReduced) {
          inst.c1 = [...MODES[m].c1];
          inst.c2 = [...MODES[m].c2];
          inst.rim = [...MODES[m].rim];
          inst.render();
        }
      }
      document.querySelectorAll("[data-orb-label]").forEach((el) => {
        if (label) el.textContent = label;
      });
    },
    redraw() {
      for (const inst of instances) inst.render();
    },
  };

  for (const inst of instances) inst.render();
  if (!prefersReduced) requestAnimationFrame(loop);
})();
