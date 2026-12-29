/**
 * Restrained interactive polish for Landing Page glass cards & Voice Simulator.
 * Does NOT force 3D tilt onto operational SaaS tables or scheduling grids.
 * Respects `prefers-reduced-motion: reduce`.
 */
(function () {
  const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (prefersReduced) return;

  const TILT_SELECTOR = ".landing-card, .workflow-step";

  document.addEventListener("pointermove", (ev) => {
    const el = ev.target instanceof Element ? ev.target.closest(TILT_SELECTOR) : null;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const px = (ev.clientX - rect.left) / rect.width;
    const py = (ev.clientY - rect.top) / rect.height;
    const ry = (px - 0.5) * 7;
    const rx = -(py - 0.5) * 7;
    el.style.setProperty("--mx", `${(px * 100).toFixed(1)}%`);
    el.style.setProperty("--my", `${(py * 100).toFixed(1)}%`);
    el.style.setProperty("--rx", `${rx.toFixed(2)}deg`);
    el.style.setProperty("--ry", `${ry.toFixed(2)}deg`);
    el.style.setProperty("--spot", "1");
  });

  document.addEventListener(
    "pointerleave",
    (ev) => {
      const el = ev.target instanceof Element ? ev.target.closest(TILT_SELECTOR) : null;
      if (!el) return;
      el.style.setProperty("--rx", "0deg");
      el.style.setProperty("--ry", "0deg");
      el.style.setProperty("--spot", "0");
    },
    true
  );
})();
