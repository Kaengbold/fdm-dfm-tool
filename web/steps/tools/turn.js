// Turning the part in the Tools mode (T-729): "Which way up?" turns the part itself, so the check, the tools and
// every pick work on it as it will print, with up = +Z as before. Rotations are 3 × 3 rows: new point = R · old point
// (the engine's ``rotation`` from ``orientations`` has the same meaning: oriented = part @ rotation.T).

export const IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];

/** Quarter and half turns for the buttons: tip forward (about X, the top goes away from you), sideways (about Y),
 * upside down (half a turn about X). */
export const QUICK_TURNS = {
  forward: [[1, 0, 0], [0, 0, -1], [0, 1, 0]],
  side: [[0, 0, 1], [0, 1, 0], [-1, 0, 0]],
  flip: [[1, 0, 0], [0, -1, 0], [0, 0, -1]],
};

/** A · B (first B, then A). */
export function mul(a, b) {
  return a.map((row) => [0, 1, 2].map((j) => row[0] * b[0][j] + row[1] * b[1][j] + row[2] * b[2][j]));
}

export const transpose = (m) => [0, 1, 2].map((i) => [m[0][i], m[1][i], m[2][i]]);

export const isIdentity = (m) => !m || m.every((row, i) => row.every((v, j) => Math.abs(v - (i === j ? 1 : 0)) < 1e-6));

/** Snap values a hair off 0 / ±1 (float noise from the engine or a pick), so quarter turns stay exact. */
export const tidy = (m) => m.map((row) => row.map((v) => (Math.abs(v) < 1e-9 ? 0 : Math.abs(Math.abs(v) - 1) < 1e-9 ? Math.sign(v) : v)));

/** The turn that puts a face with outward ``normal`` flat on the bed (the normal pointing straight down). */
export function faceDown(normal) {
  const len = Math.hypot(...normal);
  const n = normal.map((v) => v / len);
  const c = -n[2]; // n · (0, 0, −1)
  if (c > 1 - 1e-9) return IDENTITY;
  if (c < -1 + 1e-9) return QUICK_TURNS.flip; // facing straight up: half a turn
  const v = [-n[1], n[0], 0]; // n × (0, 0, −1)
  const k = 1 / (1 + c);
  const vx = [[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]];
  const vx2 = mul(vx, vx);
  return tidy(IDENTITY.map((row, i) => row.map((x, j) => x + vx[i][j] + vx2[i][j] * k)));
}

/** ``soup`` (flat Float32Array of triangle corners) turned by ``r``; a proper rotation keeps every triangle's winding. */
export function turnSoup(soup, r) {
  const out = new Float32Array(soup.length);
  for (let i = 0; i < soup.length; i += 3) {
    const x = soup[i], y = soup[i + 1], z = soup[i + 2];
    out[i] = r[0][0] * x + r[0][1] * y + r[0][2] * z;
    out[i + 1] = r[1][0] * x + r[1][1] * y + r[1][2] * z;
    out[i + 2] = r[2][0] * x + r[2][1] * y + r[2][2] * z;
  }
  return out;
}
