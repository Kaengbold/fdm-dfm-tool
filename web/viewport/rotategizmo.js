// Rotation rings for the Tools mode (T-756, owner 2026-12-10: "turn the part the way you do it in the slicer, by 3
// angles on the part, not by putting any numbers in"). Like OrcaSlicer's rotate tool: three rings round the part, red
// about X, green about Y, blue about Z. Drag a ring to turn the part about that axis; drag out over the ring's scale to
// turn in 15° steps. A read-only angle label follows the pointer. After each drag the part drops back onto the bed.
// Only the shown part turns here; the caller turns the real part with ``apply()`` (one engine load, not one per frame).
import * as THREE from "three";
import { IDENTITY, axisTurn, inPartFrame, mul, snapTurn } from "../steps/tools/turn.js";

const COLORS = ["#DC2626", "#16A34A", "#2563EB"]; // X, Y, Z: the slicers' axis colours
const SNAP_OUT = 1.04; // pointer beyond this share of the ring radius = over the scale: 15° steps

const rowsOf = (quat) => {
  const e = new THREE.Matrix4().makeRotationFromQuaternion(quat).elements; // column-major
  return [0, 1, 2].map((i) => [0, 1, 2].map((j) => e[j * 4 + i]));
};
const quatOf = (r) => new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().set(
  r[0][0], r[0][1], r[0][2], 0, r[1][0], r[1][1], r[1][2], 0, r[2][0], r[2][1], r[2][2], 0, 0, 0, 0, 1));
const turnVec = (r, v) => new THREE.Vector3(r[0][0] * v.x + r[0][1] * v.y + r[0][2] * v.z,
  r[1][0] * v.x + r[1][1] * v.y + r[1][2] * v.z, r[2][0] * v.x + r[2][1] * v.y + r[2][2] * v.z);
const wrap = (d) => ((((d + 180) % 360) + 360) % 360) - 180;

/** Lay a ring (drawn in the XY plane) round world axis ``axis``. */
function faceAxis(obj, axis) {
  if (axis === 0) obj.rotation.set(0, Math.PI / 2, 0);
  else if (axis === 1) obj.rotation.set(Math.PI / 2, 0, 0);
}

/**
 * Open the rings on ``stage``'s part. ``onChange()`` after each drag (the turn so far changed). Returns
 * {apply() → the turn as a 3 × 3 rotation of the part (new = R · old) or null when not turned, cancel(), close(),
 * turned(), alive() (false once another part is shown)}. ``apply`` and ``cancel`` both close the rings; ``cancel`` puts the shown part back as it was.
 */
export function openRotateGizmo(stage, { onChange = () => {}, onCancel = () => {} } = {}) {
  const part = stage.part;
  const g = part.group;
  const quat0 = g.quaternion.clone();
  const pos0 = g.position.clone();
  const q0 = rowsOf(quat0);
  let total = IDENTITY; // the turn so far, in world axes
  let base = { quat: quat0.clone(), pos: pos0.clone() }; // the pose the current drag starts from

  const box = new THREE.Box3().setFromObject(g);
  const centre = box.getCenter(new THREE.Vector3());
  const radius = Math.max(box.getSize(new THREE.Vector3()).length() / 2, 1) * 1.08;

  const group = new THREE.Group();
  group.name = "rotate-gizmo";
  group.position.copy(centre);
  group.renderOrder = 10;
  const ringGeo = new THREE.TorusGeometry(radius, radius * 0.016, 8, 160);
  const hitGeo = new THREE.TorusGeometry(radius, radius * 0.08, 6, 96);
  const rings = COLORS.map((hex, axis) => {
    const color = new THREE.Color(hex);
    const ring = new THREE.Mesh(ringGeo, new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.85, depthTest: false }));
    const hit = new THREE.Mesh(hitGeo, new THREE.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false, colorWrite: false }));
    ring.renderOrder = 10;
    hit.userData.axis = axis;
    faceAxis(ring, axis);
    faceAxis(hit, axis);
    group.add(ring, hit);
    return { ring, hit, color };
  });
  // The scale: a tick every 15°, longer every 45°, shown on the ring being dragged.
  const tickPts = [];
  for (let k = 0; k < 24; k++) {
    const a = (k * Math.PI) / 12, long = k % 3 === 0;
    const r0 = radius * 1.05, r1 = radius * (long ? 1.17 : 1.11);
    tickPts.push(new THREE.Vector3(Math.cos(a) * r0, Math.sin(a) * r0, 0), new THREE.Vector3(Math.cos(a) * r1, Math.sin(a) * r1, 0));
  }
  const tickGeo = new THREE.BufferGeometry().setFromPoints(tickPts);
  const ticks = new THREE.LineSegments(tickGeo, new THREE.LineBasicMaterial({ depthTest: false }));
  ticks.renderOrder = 11;
  ticks.visible = false;
  group.add(ticks);
  stage.scene.add(group);

  const label = document.createElement("div");
  label.className = "gizmo-angle";
  label.hidden = true;
  stage.el.append(label);

  const ray = new THREE.Raycaster();
  const ndc = (e) => {
    const r = stage.canvas.getBoundingClientRect();
    return new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  };
  /** The ring under the pointer. Rings are drawn through each other, so where two cross on the screen the nearer one
   * in depth isn't the one you aimed at: the ring whose circle the pointer lies closest to wins. */
  const ringAt = (e) => {
    ray.setFromCamera(ndc(e), stage.camera);
    const axes = new Set(ray.intersectObjects(rings.map((r) => r.hit), false).map((h) => h.object.userData.axis));
    let best = null, gap = Infinity;
    for (const axis of axes) {
      const at = onPlane(e, axis);
      const d = at ? Math.abs(at.dist - radius) : Infinity;
      if (d < gap) { gap = d; best = axis; }
    }
    return best ?? (axes.size ? [...axes][0] : null);
  };
  /** Where the pointer meets the ring's plane: its angle about the axis and its distance from the centre. */
  function onPlane(e, axis) {
    ray.setFromCamera(ndc(e), stage.camera);
    const n = new THREE.Vector3().setComponent(axis, 1);
    const p = ray.ray.intersectPlane(new THREE.Plane().setFromNormalAndCoplanarPoint(n, group.position), new THREE.Vector3());
    if (!p) return null;
    p.sub(group.position);
    const u = new THREE.Vector3().setComponent((axis + 1) % 3, 1);
    const w = new THREE.Vector3().crossVectors(n, u);
    return { deg: THREE.MathUtils.radToDeg(Math.atan2(p.dot(w), p.dot(u))), dist: p.length() };
  }

  let hover = null, drag = null;
  const paint = () => rings.forEach((r, axis) => {
    const on = axis === (drag?.axis ?? hover);
    r.ring.material.color.copy(r.color).lerp(new THREE.Color("#FFFFFF"), on ? 0.3 : 0);
    r.ring.material.opacity = drag && !on ? 0.25 : on ? 1 : 0.85;
  });
  /** Show the part turned by ``d`` (world axes) about the rings' centre, from the drag's start pose. */
  function pose(d) {
    g.quaternion.copy(quatOf(d)).multiply(base.quat);
    g.position.copy(turnVec(d, base.pos.clone().sub(group.position)).add(group.position));
    g.updateMatrixWorld(true);
  }
  /** Drop the turned part onto the bed (its lowest point at z = 0), the rings with it. */
  function drop() {
    const minZ = new THREE.Box3().setFromObject(g, true).min.z;
    g.position.z -= minZ;
    group.position.z -= minZ;
    g.updateMatrixWorld(true);
  }
  const alive = () => stage.part === part;

  function down(e) {
    if (!alive() || e.button !== 0) return;
    const axis = ringAt(e);
    if (axis == null) return;
    const at = onPlane(e, axis);
    if (!at) return;
    e.preventDefault();
    e.stopPropagation();
    base = { quat: g.quaternion.clone(), pos: g.position.clone() };
    drag = { axis, last: at.deg, sum: 0, deg: 0, turn: IDENTITY };
    stage.controls.enabled = false;
    stage.canvas.setPointerCapture?.(e.pointerId);
    stage.canvas.style.cursor = "grabbing";
    faceAxis(ticks, axis);
    ticks.material.color.copy(rings[axis].color);
    ticks.visible = true;
    paint();
  }
  function move(e) {
    if (!alive()) return;
    if (!drag) {
      const h = e.target === stage.canvas ? ringAt(e) : null;
      if (h !== hover) {
        hover = h;
        stage.canvas.style.cursor = h == null ? "" : "grab";
        paint();
        stage.render();
      }
      return;
    }
    const at = onPlane(e, drag.axis);
    if (!at) return;
    drag.sum += wrap(at.deg - drag.last);
    drag.last = at.deg;
    drag.deg = snapTurn(drag.sum, at.dist > radius * SNAP_OUT);
    drag.turn = axisTurn(drag.axis, drag.deg);
    pose(drag.turn);
    const r = stage.el.getBoundingClientRect();
    label.textContent = `${drag.deg > 0 ? "+" : ""}${drag.deg}°`;
    label.style.left = `${e.clientX - r.left + 14}px`;
    label.style.top = `${e.clientY - r.top + 14}px`;
    label.hidden = false;
    stage.render();
  }
  function up() {
    if (!drag) return;
    const d = drag;
    drag = null;
    stage.controls.enabled = true;
    stage.canvas.style.cursor = hover == null ? "" : "grab";
    ticks.visible = false;
    label.hidden = true;
    if (alive()) {
      total = mul(d.turn, total);
      drop();
    }
    paint();
    stage.render();
    if (d.deg !== 0) onChange();
  }
  function key(e) {
    if (e.key !== "Escape" || drag || e.target.closest?.("input, textarea, [contenteditable]")) return;
    e.preventDefault();
    e.stopPropagation();
    cancel();
    onCancel();
  }
  stage.canvas.addEventListener("pointerdown", down, true);
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up);
  window.addEventListener("keydown", key, true);

  let open = true;
  function close() {
    if (!open) return;
    open = false;
    stage.canvas.removeEventListener("pointerdown", down, true);
    window.removeEventListener("pointermove", move);
    window.removeEventListener("pointerup", up);
    window.removeEventListener("keydown", key, true);
    stage.controls.enabled = true;
    stage.canvas.style.cursor = "";
    stage.scene.remove(group);
    for (const r of rings) { r.ring.material.dispose(); r.hit.material.dispose(); }
    ringGeo.dispose(); hitGeo.dispose(); tickGeo.dispose(); ticks.material.dispose();
    label.remove();
    stage.render();
  }
  const turned = () => !total.every((row, i) => row.every((v, j) => Math.abs(v - (i === j ? 1 : 0)) < 1e-9));
  function cancel() {
    if (open && alive()) {
      g.quaternion.copy(quat0);
      g.position.copy(pos0);
      g.updateMatrixWorld(true);
    }
    close();
  }

  paint();
  stage.render();
  return {
    close,
    cancel,
    turned,
    alive,
    /** Close and hand back the turn in the part's own coordinates (null when the rings weren't turned). */
    apply() {
      const r = turned() ? inPartFrame(total, q0) : null;
      close();
      return r;
    },
    _debug: { rings, centre: group.position, radius, get total() { return total; } },
  };
}
