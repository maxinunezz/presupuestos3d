/* Visor 3D de adjuntos STL / 3MF (three.js por CDN, versión fija). */
/* three.js se baja recién cuando hay un archivo 3D para mostrar. */
window.p3dVisor = async function (el) {
  const THREE = await import('three');
  const { OrbitControls } = await import('three/addons/controls/OrbitControls.js');
  const { STLLoader } = await import('three/addons/loaders/STLLoader.js');
  const { ThreeMFLoader } = await import('three/addons/loaders/3MFLoader.js');
  const url = el.dataset.visor3d, formato = (el.dataset.formato || '').toLowerCase();
  const escena = new THREE.Scene();
  const camara = new THREE.PerspectiveCamera(40, el.clientWidth / el.clientHeight, 0.1, 5000);
  let render;
  try { render = new THREE.WebGLRenderer({ antialias: true, alpha: true }); }
  catch (e) { el.querySelector('.ayuda').textContent = 'Este navegador no puede mostrar el modelo en 3D: bajalo para verlo.'; return; }
  render.setPixelRatio(Math.min(devicePixelRatio, 2));
  render.setSize(el.clientWidth, el.clientHeight);
  el.prepend(render.domElement);
  escena.add(new THREE.HemisphereLight(0xffffff, 0xd9d2c5, 2.2));
  const luz = new THREE.DirectionalLight(0xffffff, 1.6); luz.position.set(1, 2, 1.5); escena.add(luz);
  const material = new THREE.MeshStandardMaterial({ color: 0xb9a6ee, roughness: .55, metalness: .05 });
  const controles = new OrbitControls(camara, render.domElement); controles.enableDamping = true;

  function encuadrar(obj) {
    const caja = new THREE.Box3().setFromObject(obj), tam = caja.getSize(new THREE.Vector3()), centro = caja.getCenter(new THREE.Vector3());
    obj.position.sub(centro);
    const d = Math.max(tam.x, tam.y, tam.z) * 1.9;
    camara.position.set(d * .7, d * .55, d * .8); camara.near = d / 100; camara.far = d * 20; camara.updateProjectionMatrix();
    controles.target.set(0, 0, 0); controles.update();
  }
  const listo = (obj) => { obj.rotation.x = -Math.PI / 2; escena.add(obj); encuadrar(obj); };
  const error = () => { el.querySelector('.ayuda').textContent = 'No se pudo mostrar este archivo: bajalo para verlo.'; };
  if (formato === 'stl') new STLLoader().load(url, (g) => { g.computeVertexNormals(); listo(new THREE.Mesh(g, material)); }, undefined, error);
  else if (formato === '3mf') new ThreeMFLoader().load(url, (o) => { o.traverse((c) => { if (c.isMesh) c.material = material; }); listo(o); }, undefined, error);
  else error();
  (function anim() { requestAnimationFrame(anim); controles.update(); render.render(escena, camara); })();
  new ResizeObserver(() => { camara.aspect = el.clientWidth / el.clientHeight; camara.updateProjectionMatrix(); render.setSize(el.clientWidth, el.clientHeight); }).observe(el);
};
document.dispatchEvent(new Event('p3d:visor-listo'));
