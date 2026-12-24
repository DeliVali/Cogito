'use strict';

/**
 * Draws a GLB (glTF 2.0) in a canvas, for the card of a 3D model in the thread: meshes with
 * their colours and base textures under a soft light, turned by hand, solid or as its mesh.
 * It is enough to judge what a service made; a scene is opened in Blender.
 *
 * Written here instead of shipping three.js (2.1 MB in 0.188, more than the rest of the page):
 * WebGL reads a GLB's buffers as they are, so there is little left to do. It draws only when
 * something changes, never in a loop, keeps textures at 1024 pixels at most, and gives the
 * graphics card back on `close`. A model packed with Draco, Meshopt or KTX2 needs a decoder
 * that is not here: `openModel` rejects with `unsupported`.
 */

const MAX_TEXTURE = 1024;
const COMPONENTS = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 };
const PACKED = ['KHR_draco_mesh_compression', 'EXT_meshopt_compression', 'KHR_texture_basisu'];

const VERTEX = `#version 300 es
in vec3 position; in vec3 normal; in vec2 uv; in vec4 tint;
uniform mat4 model; uniform mat4 view; uniform mat4 lens;
out vec3 at; out vec3 facing; out vec2 texel; out vec4 paint;
void main() {
  vec4 seen = view * model * vec4(position, 1.0);
  at = seen.xyz; facing = mat3(view * model) * normal; texel = uv; paint = tint;
  gl_Position = lens * seen;
}`;
const FRAGMENT = `#version 300 es
precision highp float;
in vec3 at; in vec3 facing; in vec2 texel; in vec4 paint;
uniform vec4 colour; uniform sampler2D picture; uniform bool textured; uniform bool flatShaded; uniform bool lines;
out vec4 drawn;
void main() {
  vec4 base = colour * paint * (textured ? texture(picture, texel) : vec4(1.0));
  if (lines) { drawn = vec4(base.rgb * 0.75 + 0.1, 1.0); return; }
  vec3 n = flatShaded ? cross(dFdx(at), dFdy(at)) : facing;
  n = normalize(n);
  if (dot(n, at) > 0.0) n = -n;
  float key = max(dot(n, normalize(vec3(0.5, 0.8, 0.9))), 0.0);
  float sky = 0.5 + 0.5 * n.y;
  drawn = vec4(base.rgb * (0.34 + 0.22 * sky + 0.62 * key), 1.0);
}`;

// -- 4x4 matrices, by columns ----------------------------------------------------------------

const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
function times(a, b) {
  const out = new Array(16).fill(0);
  for (let c = 0; c < 4; c += 1) for (let r = 0; r < 4; r += 1) for (let k = 0; k < 4; k += 1) out[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k];
  return out;
}
function placed({ matrix, translation: t = [0, 0, 0], rotation: q = [0, 0, 0, 1], scale: s = [1, 1, 1] }) {
  if (matrix) return matrix;
  const [x, y, z, w] = q;
  return [
    (1 - 2 * (y * y + z * z)) * s[0], 2 * (x * y + z * w) * s[0], 2 * (x * z - y * w) * s[0], 0,
    2 * (x * y - z * w) * s[1], (1 - 2 * (x * x + z * z)) * s[1], 2 * (y * z + x * w) * s[1], 0,
    2 * (x * z + y * w) * s[2], 2 * (y * z - x * w) * s[2], (1 - 2 * (x * x + y * y)) * s[2], 0,
    t[0], t[1], t[2], 1,
  ];
}
const lensOf = (wide, near, far) => {
  const f = 1 / Math.tan(0.35);
  return [f / wide, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, (2 * far * near) / (near - far), 0];
};

// -- the file ---------------------------------------------------------------------------------

/** A GLB's JSON and its binary part. */
function readGlb(buffer) {
  const view = new DataView(buffer);
  if (buffer.byteLength < 20 || view.getUint32(0, true) !== 0x46546c67) throw new Error('not a GLB');
  const length = view.getUint32(12, true);
  const scene = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 20, length)));
  const at = 20 + length;
  const bin = at + 8 <= buffer.byteLength ? new Uint8Array(buffer, at + 8, Math.min(view.getUint32(at, true), buffer.byteLength - at - 8)) : new Uint8Array();
  if ((scene.extensionsRequired || []).some((name) => PACKED.includes(name))) throw new Error('unsupported');
  return { scene, bin };
}

const slice = (scene, bin, index) => {
  const { byteOffset = 0, byteLength } = scene.bufferViews[index];
  return bin.subarray(byteOffset, byteOffset + byteLength);
};

/** Every primitive of the scene with where it stands. */
function* primitives(scene) {
  const walk = function* walk(index, parent, depth) {
    const node = scene.nodes[index];
    const here = times(parent, placed(node));
    if (node.mesh !== undefined) for (const part of scene.meshes[node.mesh].primitives) if ((part.mode ?? 4) === 4) yield { part, here };
    if (depth < 64) for (const child of node.children || []) yield* walk(child, here, depth + 1);
  };
  const roots = (scene.scenes?.[scene.scene || 0] || {}).nodes || (scene.nodes || []).map((_, index) => index);
  for (const root of roots) yield* walk(root, IDENTITY, 0);
}

// -- drawing ----------------------------------------------------------------------------------

function programOf(gl) {
  const program = gl.createProgram();
  for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program) || 'no program');
  return program;
}

async function textureOf(gl, scene, bin, index) {
  const chosen = scene.textures[index];
  const source = chosen.extensions?.EXT_texture_webp?.source ?? chosen.source;
  const image = scene.images[source];
  if (image.bufferView === undefined) return null; // never an address: nothing is fetched for a model
  const blob = new Blob([slice(scene, bin, image.bufferView)], { type: image.mimeType });
  let bitmap = await createImageBitmap(blob);
  const most = Math.max(bitmap.width, bitmap.height);
  if (most > MAX_TEXTURE) {
    const smaller = await createImageBitmap(bitmap, {
      resizeWidth: Math.max(1, Math.round((bitmap.width * MAX_TEXTURE) / most)),
      resizeHeight: Math.max(1, Math.round((bitmap.height * MAX_TEXTURE) / most)),
      resizeQuality: 'medium',
    });
    bitmap.close();
    bitmap = smaller;
  }
  const texture = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bitmap);
  bitmap.close();
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  return texture;
}

/** The edges of a primitive's triangles, as pairs of vertices. */
function edgesOf(scene, bin, part) {
  const count = part.indices === undefined ? scene.accessors[part.attributes.POSITION].count : scene.accessors[part.indices].count;
  let index = (i) => i;
  if (part.indices !== undefined) {
    const { bufferView, byteOffset = 0, componentType } = scene.accessors[part.indices];
    const bytes = slice(scene, bin, bufferView).slice(byteOffset);
    const Kind = { 5121: Uint8Array, 5123: Uint16Array, 5125: Uint32Array }[componentType];
    const list = new Kind(bytes.buffer, 0, count);
    index = (i) => list[i];
  }
  const edges = new Uint32Array(Math.floor(count / 3) * 6);
  for (let i = 0, to = 0; i + 2 < count; i += 3) {
    const [a, b, c] = [index(i), index(i + 1), index(i + 2)];
    edges.set([a, b, b, c, c, a], to);
    to += 6;
  }
  return edges;
}

/** The views «Cambiar vista» goes through: how far turned, and from how high. */
const VIEWS = [[0.6, 0.35], [0, 0], [Math.PI / 2, 0], [Math.PI, 0], [0, 1.45]];

/**
 * `{turn(x, y), next(), mesh(on), draw(), close(), triangles}` for the GLB in `buffer`, drawn
 * in `canvas` at its size on screen. Rejects when it cannot be drawn here.
 */
async function openModel(canvas, buffer) {
  const { scene, bin } = readGlb(buffer);
  const gl = canvas.getContext('webgl2', { antialias: true, alpha: true, preserveDrawingBuffer: true, powerPreference: 'low-power' });
  if (!gl) throw new Error('no graphics');
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    gl.getExtension('WEBGL_lose_context')?.loseContext();
  };
  try {
    const program = programOf(gl);
    gl.useProgram(program);
    const uniform = Object.fromEntries(['model', 'view', 'lens', 'colour', 'textured', 'flatShaded', 'lines'].map((name) => [name, gl.getUniformLocation(program, name)]));
    const attribute = Object.fromEntries(['position', 'normal', 'uv', 'tint'].map((name) => [name, gl.getAttribLocation(program, name)]));
    const buffers = new Map();
    const held = (index, target) => {
      const key = `${index}:${target}`;
      if (!buffers.has(key)) {
        buffers.set(key, gl.createBuffer());
        gl.bindBuffer(target, buffers.get(key));
        gl.bufferData(target, slice(scene, bin, index), gl.STATIC_DRAW);
      }
      return buffers.get(key);
    };
    const textures = new Map();
    const low = [Infinity, Infinity, Infinity];
    const high = [-Infinity, -Infinity, -Infinity];
    const parts = [];
    let triangles = 0;
    for (const { part, here } of primitives(scene)) {
      const position = scene.accessors[part.attributes.POSITION];
      if (!position || position.bufferView === undefined) continue;
      for (let corner = 0; corner < 8; corner += 1) {
        const p = [0, 1, 2].map((axis) => ((corner >> axis) & 1 ? position.max : position.min)[axis]);
        for (let axis = 0; axis < 3; axis += 1) {
          const value = here[axis] * p[0] + here[4 + axis] * p[1] + here[8 + axis] * p[2] + here[12 + axis];
          low[axis] = Math.min(low[axis], value);
          high[axis] = Math.max(high[axis], value);
        }
      }
      const array = gl.createVertexArray();
      gl.bindVertexArray(array);
      for (const [name, key] of [['position', 'POSITION'], ['normal', 'NORMAL'], ['uv', 'TEXCOORD_0'], ['tint', 'COLOR_0']]) {
        const accessor = scene.accessors[part.attributes[key]];
        if (!accessor || accessor.bufferView === undefined) continue;
        gl.bindBuffer(gl.ARRAY_BUFFER, held(accessor.bufferView, gl.ARRAY_BUFFER));
        gl.enableVertexAttribArray(attribute[name]);
        gl.vertexAttribPointer(attribute[name], COMPONENTS[accessor.type], accessor.componentType, accessor.normalized === true, scene.bufferViews[accessor.bufferView].byteStride || 0, accessor.byteOffset || 0);
      }
      const indices = part.indices === undefined ? null : scene.accessors[part.indices];
      if (indices) gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, held(indices.bufferView, gl.ELEMENT_ARRAY_BUFFER));
      gl.bindVertexArray(null);
      const look = (scene.materials?.[part.material] || {}).pbrMetallicRoughness || {};
      const wanted = look.baseColorTexture?.index;
      if (wanted !== undefined && !textures.has(wanted)) textures.set(wanted, await textureOf(gl, scene, bin, wanted));
      triangles += (indices || position).count / 3;
      parts.push({
        part, here, array, indices, count: (indices || position).count, texture: textures.get(wanted) || null,
        colour: look.baseColorFactor || [1, 1, 1, 1], flat: part.attributes.NORMAL === undefined, tinted: part.attributes.COLOR_0 !== undefined, edges: null,
      });
    }
    if (!parts.length) throw new Error('nothing to draw');
    const middle = low.map((value, axis) => (value + high[axis]) / 2);
    const radius = Math.max(1e-6, Math.hypot(...low.map((value, axis) => high[axis] - value)) / 2);
    let [turned, raised] = VIEWS[0];
    let shown = 0;
    let lines = false;
    gl.enable(gl.DEPTH_TEST);
    gl.clearColor(0, 0, 0, 0);

    const draw = () => {
      if (closed) return;
      const scale = Math.min(2, window.devicePixelRatio || 1);
      const width = Math.max(1, Math.round((canvas.clientWidth || canvas.width) * scale));
      const height = Math.max(1, Math.round((canvas.clientHeight || canvas.height) * scale));
      if (canvas.width !== width || canvas.height !== height) Object.assign(canvas, { width, height });
      gl.viewport(0, 0, width, height);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      const wide = width / height;
      const away = (radius / Math.sin(0.35)) * Math.max(1, 1 / wide) * 0.8; // inside its sphere: few models fill it
      const [cy, sy, cx, sx] = [Math.cos(turned), Math.sin(turned), Math.cos(raised), Math.sin(raised)];
      const spin = [cy, sx * sy, -cx * sy, 0, 0, cx, sx, 0, sy, -sx * cy, cx * cy, 0, 0, 0, 0, 1];
      const moved = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -middle[0], -middle[1], -middle[2], 1];
      const view = times(spin, moved);
      view[14] -= away;
      gl.uniformMatrix4fv(uniform.view, false, view);
      gl.uniformMatrix4fv(uniform.lens, false, lensOf(wide, Math.max(away - radius * 1.5, away / 100), away + radius * 1.5));
      gl.uniform1i(uniform.lines, lines ? 1 : 0);
      for (const one of parts) {
        gl.bindVertexArray(one.array);
        gl.vertexAttrib4f(attribute.tint, 1, 1, 1, 1);
        gl.uniformMatrix4fv(uniform.model, false, one.here);
        gl.uniform4fv(uniform.colour, one.colour);
        gl.uniform1i(uniform.textured, one.texture ? 1 : 0);
        gl.uniform1i(uniform.flatShaded, one.flat ? 1 : 0);
        gl.bindTexture(gl.TEXTURE_2D, one.texture);
        if (lines) {
          if (!one.edges) {
            const edges = edgesOf(scene, bin, one.part);
            one.edges = { buffer: gl.createBuffer(), count: edges.length };
            gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, one.edges.buffer);
            gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, edges, gl.STATIC_DRAW);
          }
          gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, one.edges.buffer);
          gl.drawElements(gl.LINES, one.edges.count, gl.UNSIGNED_INT, 0);
          if (one.indices) gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, buffers.get(`${one.indices.bufferView}:${gl.ELEMENT_ARRAY_BUFFER}`));
        } else if (one.indices) gl.drawElements(gl.TRIANGLES, one.count, one.indices.componentType, one.indices.byteOffset || 0);
        else gl.drawArrays(gl.TRIANGLES, 0, one.count);
      }
      gl.bindVertexArray(null);
    };
    draw();
    return {
      triangles: Math.round(triangles),
      draw,
      close,
      turn(x, y) {
        turned += x;
        raised = Math.max(-1.5, Math.min(1.5, raised + y));
        draw();
      },
      next() {
        shown = (shown + 1) % VIEWS.length;
        [turned, raised] = VIEWS[shown];
        draw();
      },
      mesh(on) {
        lines = on === true;
        draw();
      },
    };
  } catch (error) {
    close();
    throw error;
  }
}

export { openModel, readGlb };
