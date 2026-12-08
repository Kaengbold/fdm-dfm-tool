// Placement by edge distance on a planar face (T-685): dashed lines to the two measured edges, draggable handle on
// the face plane with snapping to the face centre, edge midpoints, existing holes' axes and a 1 mm grid (Shift = free),
// and floating distance pills. Pure math helpers at the top are unit-tested under Node without three.js.
import * as THREE from "three";

// ---------- pure math (unit-tested under Node) ----------

/** 2D face coordinates [u, v] -> 3D part coordinates [x, y, z]. */
export function toPart(frame, [pu, pv]) {
  const { origin: o, u, v } = frame;
  return [
    o[0] + pu * u[0] + pv * v[0],
    o[1] + pu * u[1] + pv * v[1],
    o[2] + pu * u[2] + pv * v[2],
  ];
}

/** 3D part coordinates [x, y, z] -> 2D face coordinates [u, v]. */
export function toLocal(frame, point) {
  const { origin: o, u, v } = frame;
  const rx = point[0] - o[0], ry = point[1] - o[1], rz = point[2] - o[2];
  return [rx * u[0] + ry * u[1] + rz * u[2], rx * v[0] + ry * v[1] + rz * v[2]];
}

/** Crossings of a closed 2D ring with a line at constant ``coord`` along ``1 - axis``. */
function lineIntervals(outline, axis, coord) {
  const other = 1 - axis;
  const xs = [];
  const n = outline?.length ?? 0;
  for (let i = 0; i < n; i++) {
    const a = outline[i], b = outline[(i + 1) % n];
    const c0 = a[other], c1 = b[other];
    if ((c0 <= coord && c1 > coord) || (c1 <= coord && c0 > coord)) {
      const t = (coord - c0) / (c1 - c0);
      xs.push(a[axis] + t * (b[axis] - a[axis]));
    }
  }
  xs.sort((p, q) => p - q);
  const intervals = [];
  for (let i = 0; i + 1 < xs.length; i += 2) intervals.push([xs[i], xs[i + 1]]);
  return intervals;
}

/** Span [lo, hi] of the face along ``axis`` (0 = u, 1 = v) through ``coord`` on the other axis, picking the interval
 * containing (or nearest to) ``ref``. Probes ±eps when ``coord`` sits right on a horizontal/vertical edge. */
export function axisSpan(outline, axis, coord, fallbackMax, ref = 0) {
  let intervals = lineIntervals(outline, axis, coord);
  if (!intervals.length) {
    for (const eps of [1e-3, -1e-3, 1e-2, -1e-2]) {
      intervals = lineIntervals(outline, axis, coord + eps);
      if (intervals.length) break;
    }
  }
  if (!intervals.length) return [0, Math.max(0, fallbackMax ?? 0)];
  let best = intervals[0], bestDist = Infinity;
  for (const [lo, hi] of intervals) {
    if (ref >= lo - 1e-6 && ref <= hi + 1e-6) return [lo, hi];
    const d = ref < lo ? lo - ref : ref - hi;
    if (d < bestDist) { bestDist = d; best = [lo, hi]; }
  }
  return best;
}

/** Distances from ``uv`` to the measured edges along u and v. When ``sides`` is null, picks the nearest edge on each
 * axis (-1 = low edge, +1 = high edge); otherwise keeps the user's chosen sides. */
export function edgeMeasures(frame, uv, sides = null) {
  const [pu, pv] = uv;
  const spanU = axisSpan(frame.outline, 0, pv, frame.size[0], pu);
  const spanV = axisSpan(frame.outline, 1, pu, frame.size[1], pv);
  const sU = sides ? sides[0] : (pu - spanU[0] <= spanU[1] - pu ? -1 : 1);
  const sV = sides ? sides[1] : (pv - spanV[0] <= spanV[1] - pv ? -1 : 1);
  const distU = Math.max(0, sU < 0 ? pu - spanU[0] : spanU[1] - pu);
  const distV = Math.max(0, sV < 0 ? pv - spanV[0] : spanV[1] - pv);
  return {
    sides: [sU, sV],
    dist: [distU, distV],
    span: [spanU, spanV],
    max: [Math.max(0, spanU[1] - spanU[0]), Math.max(0, spanV[1] - spanV[0])],
    edges: [[sU < 0 ? spanU[0] : spanU[1], pv], [pu, sV < 0 ? spanV[0] : spanV[1]]],
  };
}

/** Move ``uv`` along ``axis`` (0 = u, 1 = v) so its distance from ``sides[axis]`` equals ``distance``, clamped to the face. */
export function moveByEdgeDistance(frame, uv, sides, axis, distance) {
  const [lo, hi] = axisSpan(frame.outline, axis, uv[1 - axis], frame.size[axis], uv[axis]);
  const d = Math.max(0, Math.min(hi - lo, distance));
  const out = [uv[0], uv[1]];
  out[axis] = sides[axis] < 0 ? lo + d : hi - d;
  return out;
}

/** Ray-casting point-in-polygon check (with boundary tolerance). */
export function pointInPolygon(outline, [px, py], eps = 1e-4) {
  const n = outline?.length ?? 0;
  if (n < 3) return false;
  let inside = false;
  for (let i = 0, j = n - 1; i < n; j = i++) {
    const [xi, yi] = outline[i], [xj, yj] = outline[j];
    if (distToSegment([px, py], [xi, yi], [xj, yj]).dist <= eps) return true;
    if (((yi > py) !== (yj > py)) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function distToSegment([px, py], [ax, ay], [bx, by]) {
  const dx = bx - ax, dy = by - ay, l2 = dx * dx + dy * dy;
  const t = l2 > 1e-12 ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / l2)) : 0;
  const qx = ax + t * dx, qy = ay + t * dy;
  return { dist: Math.hypot(px - qx, py - qy), point: [qx, qy] };
}

/** Keep ``uv`` inside (or on the boundary of) the face outline. */
export function clampToFace(frame, uv) {
  const outline = frame.outline;
  if (!outline || outline.length < 3) {
    return [
      Math.max(0, Math.min(frame.size[0], uv[0])),
      Math.max(0, Math.min(frame.size[1], uv[1])),
    ];
  }
  if (pointInPolygon(outline, uv)) return [uv[0], uv[1]];
  let best = uv, bestD = Infinity;
  for (let i = 0; i < outline.length; i++) {
    const hit = distToSegment(uv, outline[i], outline[(i + 1) % outline.length]);
    if (hit.dist < bestD) { bestD = hit.dist; best = hit.point; }
  }
  return best;
}

const SNAP_RANK = { center: 0, hole: 1, midpoint: 2 };

/** Snap ``rawUv`` on ``frame``: direct snap to face centre / hole axes / edge midpoints, else 1D axis alignment to
 * those targets combined with a ``grid`` mm grid. Holding Shift (``free = true``) disables all snapping. */
export function snapPoint(frame, rawUv, { free = false, grid = 1.0, tol = 1.5 } = {}) {
  const clamped = clampToFace(frame, rawUv);
  if (free) return { uv: clamped, snapped: null, guides: [] };

  const snaps = frame.snaps ?? [];
  let bestPt = null, bestDist = Infinity;
  for (const s of snaps) {
    const d = Math.hypot(clamped[0] - s.point[0], clamped[1] - s.point[1]);
    if (d <= tol && (d < bestDist - 1e-6 || (Math.abs(d - bestDist) <= 1e-6 && (SNAP_RANK[s.kind] ?? 9) < (SNAP_RANK[bestPt?.kind] ?? 9)))) {
      bestDist = d;
      bestPt = s;
    }
  }
  if (bestPt) {
    return { uv: [bestPt.point[0], bestPt.point[1]], snapped: { kind: bestPt.kind, target: bestPt }, guides: [] };
  }

  const alignTol = tol * 0.75;
  let bestU = null, dU = Infinity;
  let bestV = null, dV = Infinity;
  for (const s of snaps) {
    const du = Math.abs(clamped[0] - s.point[0]);
    if (du <= alignTol && (du < dU - 1e-6 || (Math.abs(du - dU) <= 1e-6 && (SNAP_RANK[s.kind] ?? 9) < (SNAP_RANK[bestU?.kind] ?? 9)))) {
      dU = du;
      bestU = s;
    }
    const dv = Math.abs(clamped[1] - s.point[1]);
    if (dv <= alignTol && (dv < dV - 1e-6 || (Math.abs(dv - dV) <= 1e-6 && (SNAP_RANK[s.kind] ?? 9) < (SNAP_RANK[bestV?.kind] ?? 9)))) {
      dV = dv;
      bestV = s;
    }
  }

  let u = bestU ? bestU.point[0] : (grid > 0 ? Math.round(clamped[0] / grid) * grid : clamped[0]);
  let v = bestV ? bestV.point[1] : (grid > 0 ? Math.round(clamped[1] / grid) * grid : clamped[1]);
  let out = [u, v];
  if (!pointInPolygon(frame.outline, out, 1e-3)) out = clampToFace(frame, out);

  const guides = [];
  if (bestU) guides.push([bestU.point, out]);
  if (bestV) guides.push([bestV.point, out]);
  const primary = bestU && bestV
    ? ((SNAP_RANK[bestU.kind] ?? 9) <= (SNAP_RANK[bestV.kind] ?? 9) ? bestU : bestV)
    : (bestU ?? bestV);
  const snapped = primary ? { kind: primary.kind, target: primary } : (grid > 0 ? { kind: "grid" } : null);
  return { uv: out, snapped, guides };
}

/** Clean display number (up to 2 decimals, no trailing zeros). */
export function fmtDist(v) {
  const n = Math.round(v * 100) / 100;
  return Object.is(n, -0) ? "0" : String(n);
}

/**
 * Expand a placement ``pattern`` on ``frame`` around 2D point ``uv`` into ``[{ uv: [u, v], inside: boolean }]`` (T-686).
 * Mirrors ``core/fdmcore/faceframe.py:pattern_points`` so 3D preview dots match the engine's exact positions.
 */
export function patternPoints2d(frame, uv, pattern) {
  if (!pattern || !pattern.kind || pattern.kind === "single" || pattern.kind === "none") return [];
  const [u0, v0] = uv;
  const [W, H] = frame.size;
  const raw = [];
  if (pattern.kind === "row") {
    const count = Math.max(2, Math.min(32, Math.round(Number(pattern.count) || 3)));
    const spacing = Math.max(0.5, Number(pattern.spacing) || 12);
    const ang = pattern.angle != null ? Number(pattern.angle) : (pattern.axis === "v" ? 90 : 0);
    const rad = (ang * Math.PI) / 180;
    const du = Math.cos(rad), dv = Math.sin(rad);
    const centered = pattern.centered !== false;
    for (let k = 0; k < count; k++) {
      const off = (centered ? k - (count - 1) / 2 : k) * spacing;
      raw.push([u0 + off * du, v0 + off * dv]);
    }
  } else if (pattern.kind === "grid") {
    const cols = Math.max(1, Math.min(16, Math.round(Number(pattern.cols) || 2)));
    const rows = Math.max(1, Math.min(16, Math.round(Number(pattern.rows) || 2)));
    const su = Math.max(0.5, Number(pattern.spacing_u ?? pattern.spacing) || 12);
    const sv = Math.max(0.5, Number(pattern.spacing_v ?? pattern.spacing) || su);
    const centered = pattern.centered !== false;
    for (let r = 0; r < rows; r++) {
      const ov = (centered ? r - (rows - 1) / 2 : r) * sv;
      for (let c = 0; c < cols; c++) {
        const ou = (centered ? c - (cols - 1) / 2 : c) * su;
        raw.push([u0 + ou, v0 + ov]);
      }
    }
  } else if (pattern.kind === "corners") {
    const inset = Number(pattern.inset);
    if (Number.isFinite(inset) && inset > 0 && 2 * inset < Math.min(W, H)) {
      raw.push([inset, inset], [W - inset, inset], [W - inset, H - inset], [inset, H - inset]);
    }
  } else if (pattern.kind === "circle") {
    const count = Math.max(2, Math.min(36, Math.round(Number(pattern.count) || 6)));
    const radius = Math.max(0.5, Number(pattern.radius) || 10);
    const ang0 = ((Number(pattern.angle) || 0) * Math.PI) / 180;
    for (let k = 0; k < count; k++) {
      const a = ang0 + (2 * Math.PI * k) / count;
      raw.push([u0 + radius * Math.cos(a), v0 + radius * Math.sin(a)]);
    }
  }
  return raw.map((pt) => ({
    uv: pt,
    inside: !frame.outline?.length || pointInPolygon(frame.outline, pt, 0.05),
  }));
}

// ---------- 3D stage overlay ----------

const LIFT_MM = 0.15; // slight lift along face normal so lines never z-fight the mesh
const HANDLE_PX = 7;
const HIT_PX = 18;

/**
 * Draw edge-distance dashed lines, snap markers, floating distance pills and a draggable handle on ``stage``.
 * Calls ``onMove(uv, point3d, snapped)`` while dragging and ``onCommit(uv, point3d)`` on release.
 * Returns ``{ update(uv, sides), close() }``.
 */
export function openFaceOverlay(stage, { frame, uv, sides, pattern = null, labels = {}, onMove = () => {}, onCommit = () => {} }) {
  let curUv = [uv[0], uv[1]];
  let curSides = [sides[0], sides[1]];
  let curPattern = pattern;
  let curGuides = [];
  let curSnap = null;
  let closed = false;

  const off = stage.part?.offset ?? new THREE.Vector3();
  const css = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
  const colU = new THREE.Color(css("--accent", "#2563EB"));
  const colV = new THREE.Color(css("--ov-load", "#9333EA"));
  const colSnap = new THREE.Color(css("--warn", "#D97706"));
  const colBad = new THREE.Color(css("--bad", "#DC2626"));

  const normalVec = new THREE.Vector3(...frame.normal).normalize();
  const originScene = new THREE.Vector3(...frame.origin).add(off);
  const facePlane = new THREE.Plane().setFromNormalAndCoplanarPoint(normalVec, originScene);

  const toScene = (pt2d, lift = LIFT_MM) => {
    const p3 = toPart(frame, pt2d);
    return new THREE.Vector3(
      p3[0] + off.x + frame.normal[0] * lift,
      p3[1] + off.y + frame.normal[1] * lift,
      p3[2] + off.z + frame.normal[2] * lift,
    );
  };

  const dash = Math.max(0.8, Math.min(2.5, Math.max(frame.size[0], frame.size[1]) * 0.03));

  const group = new THREE.Group();
  group.renderOrder = 8;

  const makeDashed = (color, opacity = 0.95) => {
    const g = new THREE.BufferGeometry();
    const m = new THREE.LineDashedMaterial({ color, dashSize: dash, gapSize: dash * 0.55, depthTest: false, transparent: true, opacity });
    const line = new THREE.Line(g, m);
    line.renderOrder = 8;
    return line;
  };
  const makeTicks = (color) => {
    const g = new THREE.BufferGeometry();
    const m = new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true, opacity: 0.95 });
    const segs = new THREE.LineSegments(g, m);
    segs.renderOrder = 8;
    return segs;
  };

  const lineU = makeDashed(colU);
  const lineV = makeDashed(colV);
  const tickU = makeTicks(colU);
  const tickV = makeTicks(colV);
  const guideGroup = new THREE.Group();
  const snapDots = new THREE.Group();
  const patternDots = new THREE.Group();

  // Draggable centre handle (visual ring + dot + larger invisible hit sphere).
  const handle = new THREE.Group();
  const dotGeo = new THREE.SphereGeometry(1, 16, 12);
  const dotMat = new THREE.MeshBasicMaterial({ color: colU, depthTest: false });
  const dot = new THREE.Mesh(dotGeo, dotMat);
  dot.renderOrder = 10;
  const ringGeo = new THREE.RingGeometry(1.4, 1.9, 32);
  const ringMat = new THREE.MeshBasicMaterial({ color: 0xffffff, side: THREE.DoubleSide, depthTest: false });
  const ring = new THREE.Mesh(ringGeo, ringMat);
  ring.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), normalVec);
  ring.renderOrder = 9;
  const hitGeo = new THREE.SphereGeometry(1, 12, 8);
  const hitMat = new THREE.MeshBasicMaterial({ visible: false });
  const hitSphere = new THREE.Mesh(hitGeo, hitMat);
  handle.add(ring, dot, hitSphere);

  // Subtle markers for snap targets (face centre, edge midpoints, existing holes).
  const snapGeo = new THREE.SphereGeometry(1, 10, 8);
  const snapMeshes = (frame.snaps ?? []).map((s) => {
    const mat = new THREE.MeshBasicMaterial({
      color: s.kind === "hole" ? colV : colSnap,
      transparent: true,
      opacity: 0.55,
      depthTest: false,
    });
    const m = new THREE.Mesh(snapGeo, mat);
    m.position.copy(toScene(s.point, LIFT_MM * 0.8));
    m.userData.snap = s;
    m.renderOrder = 7;
    snapDots.add(m);
    return m;
  });

  group.add(lineU, lineV, tickU, tickV, guideGroup, snapDots, patternDots, handle);
  stage.scene.add(group);

  // Floating HTML distance pills on stage.el (pointer-events: none in CSS).
  const pillU = Object.assign(document.createElement("div"), { className: "place-pill place-pill--u" });
  const pillV = Object.assign(document.createElement("div"), { className: "place-pill place-pill--v" });
  const snapPill = Object.assign(document.createElement("div"), { className: "place-pill place-pill--snap", hidden: true });
  stage.el.append(pillU, pillV, snapPill);

  function screenScale(worldPos) {
    const dist = stage.camera.position.distanceTo(worldPos);
    const h = stage.canvas.getBoundingClientRect().height || 1;
    return (2 * dist * Math.tan(THREE.MathUtils.degToRad(stage.camera.fov / 2))) / h;
  }

  function toScreen(worldPos) {
    const r = stage.canvas.getBoundingClientRect();
    const host = stage.el.getBoundingClientRect();
    const p = worldPos.clone().project(stage.camera);
    return {
      x: ((p.x + 1) / 2) * r.width + (r.left - host.left),
      y: ((1 - p.y) / 2) * r.height + (r.top - host.top),
      behind: p.z > 1,
    };
  }

  function setLine(line, a, b) {
    line.geometry.dispose();
    line.geometry = new THREE.BufferGeometry().setFromPoints([a, b]);
    line.computeLineDistances();
  }

  function setTick(segs, edge2d, axisIdx, halfLen) {
    const a = [edge2d[0], edge2d[1]], b = [edge2d[0], edge2d[1]];
    a[1 - axisIdx] -= halfLen;
    b[1 - axisIdx] += halfLen;
    segs.geometry.dispose();
    segs.geometry = new THREE.BufferGeometry().setFromPoints([toScene(a), toScene(b)]);
  }

  function clearGuides() {
    for (const c of guideGroup.children) { c.geometry?.dispose(); c.material?.dispose(); }
    guideGroup.clear();
  }

  function clearPatternDots() {
    for (const c of patternDots.children) c.material?.dispose();
    patternDots.clear();
  }

  function layout() {
    if (closed) return;
    const m = edgeMeasures(frame, curUv, curSides);
    const pWorld = toScene(curUv);
    const eUWorld = toScene(m.edges[0]);
    const eVWorld = toScene(m.edges[1]);
    const k = screenScale(pWorld);
    const tickHalf = Math.max(0.8, Math.min(3.5, k * 6));

    setLine(lineU, pWorld, eUWorld);
    setLine(lineV, pWorld, eVWorld);
    setTick(tickU, m.edges[0], 0, tickHalf);
    setTick(tickV, m.edges[1], 1, tickHalf);

    handle.position.copy(pWorld);
    dot.scale.setScalar(HANDLE_PX * k * 0.55);
    ring.scale.setScalar(HANDLE_PX * k * 0.65);
    hitSphere.scale.setScalar(HIT_PX * k);

    for (const sm of snapMeshes) {
      const hit = curSnap?.target === sm.userData.snap;
      sm.scale.setScalar((hit ? 5.5 : 3.2) * k);
      sm.material.opacity = hit ? 1.0 : (drag ? 0.7 : 0.35);
    }

    clearPatternDots();
    for (const pt of patternPoints2d(frame, curUv, curPattern)) {
      const mat = new THREE.MeshBasicMaterial({
        color: pt.inside ? colU : colBad,
        transparent: true,
        opacity: 0.85,
        depthTest: false,
      });
      const m = new THREE.Mesh(snapGeo, mat);
      m.position.copy(toScene(pt.uv, LIFT_MM * 1.1));
      m.scale.setScalar(4.2 * k);
      m.renderOrder = 9;
      patternDots.add(m);
    }

    clearGuides();
    for (const [a2d, b2d] of curGuides) {
      const g = new THREE.BufferGeometry().setFromPoints([toScene(a2d), toScene(b2d)]);
      const mat = new THREE.LineDashedMaterial({ color: colSnap, dashSize: dash * 0.7, gapSize: dash * 0.5, depthTest: false, transparent: true, opacity: 0.8 });
      const l = new THREE.Line(g, mat);
      l.computeLineDistances();
      l.renderOrder = 8;
      guideGroup.add(l);
    }

    const placePill = (el, aWorld, bWorld, distMm) => {
      const mid = aWorld.clone().add(bWorld).multiplyScalar(0.5);
      const s = toScreen(mid);
      el.hidden = s.behind || distMm < 0.05;
      if (!el.hidden) {
        el.textContent = `${fmtDist(distMm)} mm`;
        el.style.left = `${Math.round(s.x)}px`;
        el.style.top = `${Math.round(s.y)}px`;
      }
    };
    placePill(pillU, pWorld, eUWorld, m.dist[0]);
    placePill(pillV, pWorld, eVWorld, m.dist[1]);

    if (drag) {
      const key = curSnap?.kind ?? "free";
      const text = labels[key] ?? "";
      const s = toScreen(pWorld);
      snapPill.hidden = !text || s.behind;
      if (!snapPill.hidden) {
        snapPill.textContent = text;
        snapPill.style.left = `${Math.round(s.x)}px`;
        snapPill.style.top = `${Math.round(s.y - 22)}px`;
      }
    } else {
      snapPill.hidden = true;
    }
    stage.render();
  }

  // Pointer dragging on the face plane.
  const ray = new THREE.Raycaster();
  let drag = false;
  let swallowClick = false;
  const ndc = (e) => {
    const r = stage.canvas.getBoundingClientRect();
    return new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  };
  const intersectFace = (e) => {
    ray.setFromCamera(ndc(e), stage.camera);
    const hit = ray.ray.intersectPlane(facePlane, new THREE.Vector3());
    if (!hit) return null;
    return toLocal(frame, [hit.x - off.x, hit.y - off.y, hit.z - off.z]);
  };

  function onDown(e) {
    if (closed || e.button !== 0) return;
    ray.setFromCamera(ndc(e), stage.camera);
    if (!ray.intersectObject(hitSphere, false).length) return;
    e.preventDefault();
    e.stopPropagation();
    drag = true;
    stage.controls.enabled = false;
    stage.canvas.setPointerCapture?.(e.pointerId);
    stage.canvas.style.cursor = "grabbing";
    layout();
  }

  function onMovePointer(e) {
    if (closed) return;
    if (!drag) {
      ray.setFromCamera(ndc(e), stage.camera);
      if (ray.intersectObject(hitSphere, false).length) stage.canvas.style.cursor = "grab";
      return;
    }
    const raw = intersectFace(e);
    if (!raw) return;
    const tol = Math.max(0.6, Math.min(2.5, screenScale(handle.position) * 12));
    const res = snapPoint(frame, raw, { free: e.shiftKey, grid: 1.0, tol });
    curUv = res.uv;
    curSnap = res.snapped;
    curGuides = res.guides;
    layout();
    onMove(curUv, toPart(frame, curUv), curSnap);
  }

  function onUp() {
    if (!drag) return;
    drag = false;
    swallowClick = true;
    setTimeout(() => { swallowClick = false; }, 0);
    curGuides = [];
    curSnap = null;
    stage.controls.enabled = true;
    stage.canvas.style.cursor = "";
    layout();
    onCommit(curUv, toPart(frame, curUv));
  }

  function onClickCapture(e) {
    if (swallowClick) { e.stopPropagation(); e.preventDefault(); swallowClick = false; }
  }

  stage.controls.addEventListener("change", layout);
  stage.canvas.addEventListener("pointerdown", onDown, true);
  stage.canvas.addEventListener("click", onClickCapture, true);
  window.addEventListener("pointermove", onMovePointer);
  window.addEventListener("pointerup", onUp);
  window.addEventListener("pointercancel", onUp);
  layout();

  return {
    update(newUv, newSides = curSides, newPattern = curPattern) {
      if (closed) return;
      curUv = [newUv[0], newUv[1]];
      curSides = [newSides[0], newSides[1]];
      curPattern = newPattern;
      layout();
    },
    close() {
      if (closed) return;
      closed = true;
      if (drag) { drag = false; stage.controls.enabled = true; }
      stage.controls.removeEventListener("change", layout);
      stage.canvas.removeEventListener("pointerdown", onDown, true);
      stage.canvas.removeEventListener("click", onClickCapture, true);
      window.removeEventListener("pointermove", onMovePointer);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      clearGuides();
      clearPatternDots();
      group.removeFromParent();
      for (const l of [lineU, lineV, tickU, tickV]) { l.geometry.dispose(); l.material.dispose(); }
      dotGeo.dispose(); dotMat.dispose();
      ringGeo.dispose(); ringMat.dispose();
      hitGeo.dispose(); hitMat.dispose();
      snapGeo.dispose();
      for (const sm of snapMeshes) sm.material.dispose();
      pillU.remove(); pillV.remove(); snapPill.remove();
      stage.canvas.style.cursor = "";
      stage.render();
    },
  };
}
