import {
  Box3, Color, DirectionalLight, HemisphereLight, Mesh, MeshStandardMaterial,
  PerspectiveCamera, Scene, SRGBColorSpace, Vector3, WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { STLLoader } from 'three/addons/loaders/STLLoader.js';

// Loaded only when a model is opened (StlViewer imports it dynamically), so three.js stays out of the main bundle.

/** A theme colour for three.js, which can't parse oklch(): paint one pixel and read it back. */
function cssColor(css: string): Color {
  const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  if (!ctx) return new Color('lightgray');
  ctx.fillStyle = css;
  ctx.fillRect(0, 0, 1, 1);
  const [r = 0, g = 0, b = 0] = ctx.getImageData(0, 0, 1, 1).data;
  return new Color().setRGB(r / 255, g / 255, b / 255, SRGBColorSpace);
}

export interface StlScene {
  dispose: () => void;
  /** The model as it is turned and zoomed now, as a PNG without a background. */
  snapshot: () => Promise<Blob>;
}

const SNAPSHOT_PX = 512;   // the long side

/** Draws the STL into `host` (rotate / zoom / pan). Throws on an unreadable file or no WebGL. */
export function mountStlScene(host: HTMLElement, data: ArrayBuffer): StlScene {
  const geometry = new STLLoader().parse(data);
  geometry.computeBoundingBox();
  const box = geometry.boundingBox ?? new Box3();
  const size = box.getSize(new Vector3());
  const radius = size.length() / 2;
  if (!geometry.getAttribute('position')?.count || !Number.isFinite(radius) || radius <= 0) {
    geometry.dispose();
    throw new Error('No triangles in this file');
  }
  geometry.center();
  geometry.computeVertexNormals();   // flat faces from the triangles: a file's own normals are often zero, which draws black

  const renderer = new WebGLRenderer({ antialias: true, alpha: true });   // the host's CSS background shows through
  const pixelRatio = Math.min(window.devicePixelRatio, 2);
  renderer.setPixelRatio(pixelRatio);
  const canvas = renderer.domElement;
  canvas.style.display = 'block';
  canvas.style.width = '100%';
  canvas.style.height = '100%';
  host.appendChild(canvas);

  const scene = new Scene();
  const material = new MeshStandardMaterial({ color: cssColor(getComputedStyle(host).color), roughness: 0.6, metalness: 0.05 });
  scene.add(new Mesh(geometry, material));
  const camera = new PerspectiveCamera(35, 1, radius / 100, radius * 100);
  camera.up.set(0, 0, 1);   // STL models are Z-up: the build plate is the floor
  const distance = radius / Math.sin((camera.fov / 2) * Math.PI / 180) * 1.05;
  camera.position.set(1, -1.4, 1).setLength(distance);
  const sky = new HemisphereLight('white', 'dimgray', 1.6);
  sky.position.set(0, 0, 1);
  scene.add(sky);
  const sun = new DirectionalLight('white', 1.4);
  sun.position.set(-1, -1, 2);
  scene.add(sun);

  const controls = new OrbitControls(camera, canvas);
  controls.minDistance = radius * 0.3;
  controls.maxDistance = distance * 4;
  // Drawn only when something changes: no animation loop to drain a phone's battery.
  const render = () => renderer.render(scene, camera);
  controls.addEventListener('change', render);
  // a phone may drop the context in the background; nothing else redraws a still model when it comes back
  canvas.addEventListener('webglcontextrestored', render);
  const resize = () => {
    const width = host.clientWidth || 1, height = host.clientHeight || 1;
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    render();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(host);
  resize();

  const snapshot = () => new Promise<Blob>((resolve, reject) => {
    if (renderer.getContext().isContextLost()) { reject(new Error('the 3D view was interrupted, open it again')); return; }
    // Same picture whatever the screen: redrawn at a fixed size, copied by toBlob, and back, all before the browser paints.
    const scale = SNAPSHOT_PX / Math.max(camera.aspect, 1);
    renderer.setPixelRatio(1);
    renderer.setSize(Math.round(scale * camera.aspect), Math.round(scale), false);
    render();
    canvas.toBlob(blob => { if (blob) resolve(blob); else reject(new Error('the picture could not be made')); }, 'image/png');
    renderer.setPixelRatio(pixelRatio);
    resize();
  });

  const dispose = () => {
    observer.disconnect();
    controls.dispose();
    geometry.dispose();
    material.dispose();
    renderer.dispose();
    renderer.forceContextLoss();   // browsers cap live WebGL contexts
    canvas.remove();
  };
  return { dispose, snapshot };
}
