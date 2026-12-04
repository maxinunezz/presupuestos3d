/* presupuestos3d — JS chico: tema, diálogos, avisos, kanban (SortableJS), subida de archivos, Roque IA. */
(function () {
  const html = document.documentElement;
  let tema = null;
  try { tema = localStorage.getItem('p3d-tema'); } catch (e) { /* sin storage */ }
  html.classList.toggle('oscuro', (tema || (matchMedia('(prefers-color-scheme: dark)').matches ? 'oscuro' : 'claro')) === 'oscuro');

  document.addEventListener('click', (e) => {
    const t = e.target.closest('[data-accion]');
    if (!t) { if (e.target.tagName === 'DIALOG') e.target.close(); return; }
    const a = t.dataset.accion;
    if (a === 'tema') {
      const o = !html.classList.contains('oscuro'); html.classList.toggle('oscuro', o);
      try { localStorage.setItem('p3d-tema', o ? 'oscuro' : 'claro'); } catch (err) { /* nada */ }
    }
    if (a === 'abrir') document.getElementById(t.dataset.destino)?.showModal();
    if (a === 'cerrar') t.closest('dialog')?.close();
    if (a === 'cerrar-aviso') cerrarAviso(t.closest('.aviso'));
    if (a === 'cerrar-panel') { document.getElementById('panel').innerHTML = ''; history.replaceState(null, '', t.dataset.volver || location.pathname.replace(/T-\d+\/?$/, '')); }
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') document.querySelector('[data-accion="cerrar-panel"]')?.click(); });
  function cerrarAviso(el) { if (!el) return; el.classList.add('saliendo'); setTimeout(() => el.remove(), 300); }

  // Confirmación propia (en vez de window.confirm) para lo que no se puede deshacer
  document.addEventListener('htmx:confirm', (e) => {
    const q = e.detail.question; if (!q) return;
    e.preventDefault();
    const d = document.getElementById('confirmar');
    d.querySelector('[data-texto]').textContent = q;
    d.querySelector('[data-titulo]').textContent = e.detail.elt.dataset.titulo || '¿Seguro?';
    d.querySelector('[data-si]').textContent = e.detail.elt.dataset.si || 'Sí';
    d.querySelector('[data-si]').onclick = () => { d.close(); e.detail.issueRequest(true); };
    d.showModal();
  });

  // Kanban: solo se puede soltar en la columna siguiente, y solo si te toca (data-puede="1")
  function kanban(root) {
    const tablero = document.querySelector('.kanban');
    if (!tablero || !window.Sortable || !matchMedia('(pointer: fine)').matches) return;
    const cols = [...tablero.querySelectorAll('.columna')];
    tablero.querySelectorAll('.columna__lista:not([data-ok])').forEach((lista) => {
      lista.dataset.ok = '1';
      Sortable.create(lista, {
        group: { name: 'kanban', pull: (to, from, el) => el.dataset.puede === '1', put: true },
        animation: 160, sort: false, filter: 'a, button, input', preventOnFilter: false,
        onStart: (e) => {
          const i = cols.indexOf(lista.closest('.columna')), sig = cols[i + 1];
          tablero.classList.add('arrastrando'); cols[i].classList.add('columna--origen');
          if (sig && e.item.dataset.puede === '1') sig.classList.add('columna--valida');
        },
        onMove: (e) => e.to === e.from || e.to.closest('.columna').classList.contains('columna--valida'),
        onEnd: (e) => {
          tablero.classList.remove('arrastrando'); cols.forEach((c) => c.classList.remove('columna--valida', 'columna--origen'));
          if (e.from === e.to) return;
          const boton = e.item.querySelector('[data-avanzar]');
          if (boton) { boton.click(); } else { e.from.appendChild(e.item); }
        },
      });
    });
  }
  function taller() {
    const t = document.querySelector('.kanban[data-taller]');
    if (!t || !window.Sortable) return;
    t.querySelectorAll('.columna__lista:not([data-ok])').forEach((lista) => {
      lista.dataset.ok = '1';
      Sortable.create(lista, { group: 'taller', animation: 160, sort: false, filter: 'a, button, input', preventOnFilter: false,
        onEnd: (e) => { if (e.from === e.to) return;
          htmx.ajax('POST', `/taller/${e.item.id}/mover/${e.to.dataset.estado}/`, { source: e.item, target: e.item, swap: 'outerHTML' }); } });
    });
  }
  // Indicador de columnas en el celular
  function indicador() {
    // Celular: las pestañas eligen qué columna se ve (una por vez, sin deslizar de costado)
    const t = document.querySelector('.kanban'), bs = [...document.querySelectorAll('.indicador [data-col]')];
    if (!t || !bs.length) return;
    let elegida = null;
    try { elegida = sessionStorage.getItem('p3d-col'); } catch (e) { /* nada */ }
    const mostrar = (id) => {
      if (!document.getElementById(id)) id = bs[0].dataset.col;
      t.querySelectorAll('.columna').forEach((c) => c.classList.toggle('columna--vista', c.id === id));
      bs.forEach((b) => b.setAttribute('aria-selected', String(b.dataset.col === id)));
      try { sessionStorage.setItem('p3d-col', id); } catch (e) { /* nada */ }
    };
    bs.forEach((b) => { if (!b.dataset.ok) { b.dataset.ok = '1'; b.addEventListener('click', () => mostrar(b.dataset.col)); } });
    mostrar(elegida || bs[0].dataset.col);
  }

  // Subida: arrastrar y soltar archivos sobre la zona
  function subida(root) {
    root.querySelectorAll('.subida:not([data-ok])').forEach((z) => {
      z.dataset.ok = '1';
      const input = z.querySelector('input[type=file]');
      ['dragenter', 'dragover'].forEach((ev) => z.addEventListener(ev, (e) => { e.preventDefault(); z.classList.add('encima'); }));
      ['dragleave', 'drop'].forEach((ev) => z.addEventListener(ev, (e) => { e.preventDefault(); z.classList.remove('encima'); }));
      z.addEventListener('drop', (e) => { input.files = e.dataTransfer.files; input.dispatchEvent(new Event('change', { bubbles: true })); });
    });
  }
  // Roque IA: siempre mostrar lo último
  function chatAbajo() { const m = document.getElementById('mensajes'); if (m) m.scrollTop = m.scrollHeight; }

  // Admin: los filtros de los listados son botones con desplegable arriba de la tabla (uno abierto por vez)
  function filtros() {
    // Buscador y filtros en una sola fila: los filtros pasan al lado del buscador (si el listado tiene buscador)
    const barra = document.getElementById('toolbar'), fl = document.getElementById('changelist-filter');
    if (barra && fl && fl.parentElement !== barra) { barra.appendChild(fl); barra.classList.add('con-filtros'); }
    const sb = document.getElementById('searchbar');
    if (sb && !sb.placeholder) sb.placeholder = html.lang.startsWith('en') ? 'Search…' : 'Buscar…';
    const ds = [...document.querySelectorAll('#changelist-filter details:not([data-ok])')];
    ds.forEach((d) => {
      d.dataset.ok = '1'; d.open = false;
      const s = d.querySelector('summary'), lis = [...d.querySelectorAll('li')];
      const titulo = (d.dataset.filterTitle || s.textContent).trim().replace(/^[^\p{L}\p{N}]+/u, '');
      const sel = d.querySelector('li.selected');
      const activo = sel && lis.indexOf(sel) > 0;
      s.textContent = (titulo.charAt(0).toUpperCase() + titulo.slice(1)) + (activo ? ': ' + sel.textContent.trim() : '');
      d.classList.toggle('activo', !!activo);
      d.addEventListener('toggle', () => { if (d.open) ds.forEach((o) => { if (o !== d) o.open = false; }); });
    });
  }
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#changelist-filter details')) document.querySelectorAll('#changelist-filter details[open]').forEach((d) => { d.open = false; });
  });
  // Listados: la barra de acciones aparece flotando abajo cuando hay filas tildadas (no hace falta subir), y cada
  // fila tiene su menú «⋯» con las mismas acciones para esa fila sola.
  function acciones() {
    const form = document.getElementById('changelist-form');
    const bar = form && form.querySelector('.actions'), sel = bar && bar.querySelector('select[name=action]');
    if (!sel || form.dataset.ok) return; form.dataset.ok = '1';
    const en = html.lang.startsWith('en');
    const cajas = () => [...form.querySelectorAll('input.action-select')];
    const contar = () => {
      const n = cajas().filter((c) => c.checked).length;
      document.body.classList.toggle('con-seleccion', n > 0);
    };
    form.addEventListener('change', () => setTimeout(contar, 0));
    form.addEventListener('click', () => setTimeout(contar, 0));
    const quitar = document.createElement('button');
    quitar.type = 'button'; quitar.className = 'actions__quitar'; quitar.textContent = en ? 'Clear selection' : 'Quitar selección';
    quitar.addEventListener('click', () => {
      const t = document.getElementById('action-toggle');
      cajas().forEach((c) => { if (c.checked) c.click(); });
      if (t) t.checked = false;
      setTimeout(contar, 0);
    });
    bar.appendChild(quitar);
    contar();

    const opciones = [...sel.options].filter((o) => o.value);
    if (!opciones.length) return;
    const tabla = document.getElementById('result_list');
    const th = document.createElement('th'); th.className = 'fila-acciones'; th.setAttribute('aria-label', en ? 'Actions' : 'Acciones');
    tabla.tHead && tabla.tHead.rows[0].appendChild(th);
    [...tabla.tBodies].forEach((tb) => [...tb.rows].forEach((tr) => {
      const td = document.createElement('td'); td.className = 'fila-acciones';
      td.innerHTML = '<button type="button" class="fila-menu" aria-haspopup="menu"><i data-lucide="ellipsis"></i></button>';
      td.firstChild.setAttribute('aria-label', en ? 'Actions for this row' : 'Acciones de esta fila');
      tr.appendChild(td);
    }));
    window.lucide && lucide.createIcons();
    const menu = document.createElement('div'); menu.className = 'fila-menu__lista'; menu.setAttribute('role', 'menu');
    document.body.appendChild(menu);
    const cerrar = () => { menu.classList.remove('abierto'); };
    tabla.addEventListener('click', (e) => {
      const b = e.target.closest('.fila-menu'); if (!b) return;
      e.preventDefault(); e.stopPropagation();
      const tr = b.closest('tr'), caja = tr.querySelector('input.action-select'), ver = tr.querySelector('th a, td a[href*="/change/"]');
      menu.innerHTML = '';
      if (ver) { const a = document.createElement('a'); a.href = ver.href; a.textContent = en ? 'Open' : 'Abrir'; menu.appendChild(a); }
      opciones.forEach((o) => {
        const it = document.createElement('button'); it.type = 'button';
        it.textContent = o.textContent.trim().replace(/\s+(seleccionad[oa]s?(\/s)?|selected)\s*$/i, '');
        if (/delete|borrar|eliminar/i.test(o.value + o.textContent)) it.classList.add('peligro');
        it.addEventListener('click', () => {
          cajas().forEach((c) => { if (c.checked && c !== caja) c.click(); });
          if (caja && !caja.checked) caja.click();
          sel.value = o.value; cerrar();
          form.querySelector('button[name=index]').click();
        });
        menu.appendChild(it);
      });
      const r = b.getBoundingClientRect();
      menu.classList.add('abierto');
      const w = menu.offsetWidth, h = menu.offsetHeight;
      menu.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + 'px';
      menu.style.top = (r.bottom + h + 8 > innerHeight ? r.top - h - 6 : r.bottom + 6) + 'px';
    });
    document.addEventListener('click', (e) => { if (!e.target.closest('.fila-menu__lista')) cerrar(); });
    document.addEventListener('scroll', cerrar, { passive: true });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') cerrar(); });
  }
  // Campanita: queda abierta un momento al sacar el mouse, para poder llegar a cada aviso
  function campana() {
    const c = document.getElementById('stock-bell');
    if (!c || c.dataset.ok) return; c.dataset.ok = '1';
    let t = null;
    c.addEventListener('mouseenter', () => { clearTimeout(t); c.classList.add('abierta'); });
    c.addEventListener('mouseleave', () => { t = setTimeout(() => c.classList.remove('abierta'), 450); });
  }
  // Gráficos (Chart.js) con los colores del tema
  function graficos() {
    if (!window.Chart || !Chart.instances) return;
    const v = (n) => getComputedStyle(html).getPropertyValue(n).trim();
    const texto = v('--texto-2'), borde = v('--borde');
    Object.values(Chart.instances).forEach((g) => {
      const o = g.options; if (!o || g._p3d) return; g._p3d = true;
      Object.values(o.scales || {}).forEach((e) => { e.ticks = { ...(e.ticks || {}), color: texto }; e.grid = { ...(e.grid || {}), color: borde }; });
      if (o.plugins && o.plugins.legend) o.plugins.legend.labels = { ...(o.plugins.legend.labels || {}), color: texto };
      g.update('none');
    });
  }

  function iniciar(root) {
    window.lucide && lucide.createIcons();
    root.querySelectorAll('.aviso:not([data-ok])').forEach((el) => { el.dataset.ok = '1'; setTimeout(() => cerrarAviso(el), 6000); });
    kanban(root); taller(); indicador(); subida(root); chatAbajo(); filtros(); campana(); acciones();
    if (window.p3dVisor) root.querySelectorAll('[data-visor3d]:not([data-ok])').forEach((el) => { el.dataset.ok = '1'; window.p3dVisor(el); });
  }
  document.addEventListener('DOMContentLoaded', () => iniciar(document));
  window.addEventListener('load', graficos);
  document.addEventListener('htmx:afterSwap', (e) => iniciar(e.target));
  document.addEventListener('htmx:oobAfterSwap', (e) => iniciar(e.target));
  document.addEventListener('p3d:visor-listo', () => iniciar(document));
  document.addEventListener('htmx:responseError', () => {
    const a = document.createElement('div'); a.className = 'aviso aviso--error';
    a.innerHTML = '<span>No se guardó. Revisá la conexión y probá de nuevo.</span>';
    document.getElementById('avisos').appendChild(a); iniciar(document);
  });
})();
