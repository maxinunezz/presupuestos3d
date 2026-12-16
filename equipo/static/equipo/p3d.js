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
          htmx.ajax('POST', `/taller/${e.item.id}/area/${e.to.dataset.area}/`, { source: e.item, target: e.item, swap: 'outerHTML' }); } });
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
  // Roque IA: el chat se vuelve a pedir cada 4 s. 16/12/2026: antes cada recarga bajaba al último mensaje y no dejaba
  // leer lo de arriba. Ahora baja solo si ya estabas abajo, o si mandaste algo, tocaste un botón o recién abrís el chat;
  // si estabas leyendo más arriba, queda donde estabas.
  let chatPegado = true, chatPos = 0;
  document.addEventListener('htmx:beforeSwap', (e) => {
    const m = document.getElementById('mensajes');
    if (!m || e.detail.target !== m) return;
    const elt = e.detail.requestConfig && e.detail.requestConfig.elt;
    chatPegado = (elt && elt !== m) || m.scrollHeight - m.scrollTop - m.clientHeight < 80;
    chatPos = m.scrollTop;
  });
  function chatAbajo(root) {
    const m = document.getElementById('mensajes');
    if (!m || !(root === m || root.contains(m))) return;
    m.scrollTop = chatPegado ? m.scrollHeight : chatPos;
  }
  // Roque AI (08/12/2026): el chat ocupa justo lo que queda de pantalla debajo del título y las pestañas, así el cuadro
  // para escribir se ve sin bajar. Antes era «alto de pantalla − 200 px» fijo y el encabezado ocupaba más.
  function altoChat() {
    const c = document.querySelector('.chat'); if (!c) return;
    const abajo = document.querySelector('.abajo');
    const pie = abajo && getComputedStyle(abajo).position === 'fixed' ? abajo.offsetHeight : 0;
    const arriba = c.getBoundingClientRect().top + window.scrollY;
    c.style.height = Math.max(340, Math.floor(window.innerHeight - arriba - pie - 14)) + 'px';
  }
  window.addEventListener('resize', altoChat);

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
  // Listados con campos editables (list_editable): cada cambio se guarda solo, sin el botón «Guardar» (04/12).
  // Se manda el mismo formulario que mandaba el botón (mismos controles, permisos, stock, avisos e historial); Django
  // guarda solo las filas que cambiaron. Desplegables y casillas: al elegir. Números, textos y fechas: al salir del
  // campo o con Enter; Escape vuelve al valor anterior. Los cambios que mueven stock o plata piden confirmación
  // (cada admin lo declara en `autoguardado_confirmar`). Después se recarga la fila con lo que quedó en la base.
  function avisar(texto, error, deshacer) {
    const caja = document.getElementById('avisos'); if (!caja) return;
    const a = document.createElement('div'); a.className = 'aviso' + (error ? ' aviso--error' : '');
    a.innerHTML = `<i data-lucide="${error ? 'circle-alert' : 'check'}"></i><span></span>`;
    a.querySelector('span').textContent = texto;
    if (deshacer) {
      const b = document.createElement('button'); b.type = 'button'; b.textContent = html.lang.startsWith('en') ? 'Undo' : 'Deshacer';
      b.addEventListener('click', () => { cerrarAviso(a); deshacer(); }); a.appendChild(b);
    }
    caja.appendChild(a); window.lucide && lucide.createIcons();
    setTimeout(() => cerrarAviso(a), deshacer ? 8000 : 5000);
  }
  function preguntar(titulo, texto) {
    const d = document.getElementById('confirmar');
    if (!d) return Promise.resolve(window.confirm(texto));
    return new Promise((ok) => {
      d.querySelector('[data-titulo]').textContent = titulo;
      d.querySelector('[data-texto]').textContent = texto;
      const si = d.querySelector('[data-si]'); si.textContent = html.lang.startsWith('en') ? 'Yes, save' : 'Sí, guardar';
      let respondio = false;
      si.onclick = () => { respondio = true; d.close(); ok(true); };
      d.addEventListener('close', () => { if (!respondio) ok(false); }, { once: true });
      d.showModal();
    });
  }
  function autoguardado() {
    const form = document.getElementById('changelist-form');
    const boton = form && form.querySelector('input[name="_save"], button[name="_save"]');
    if (!boton || form.dataset.auto) return; form.dataset.auto = '1';
    document.body.classList.add('autoguardado');
    const en = html.lang.startsWith('en');
    let confirmar = {};
    try { confirmar = JSON.parse(document.getElementById('autoguardado-confirmar')?.textContent || '{}') || {}; } catch (e) { /* nada */ }
    const campo = (el) => (el.name || '').replace(/^form-\d+-/, '');
    const editable = (el) => /^form-\d+-/.test(el.name || '') && !/-id$/.test(el.name) && el.type !== 'hidden';
    const valor = (el) => (el.type === 'checkbox' ? el.checked : el.value);
    const poner = (el, v) => { if (el.type === 'checkbox') el.checked = v; else el.value = v; };
    const textoDe = (el, v) => (el.tagName === 'SELECT' ? ([...el.options].find((o) => o.value === v)?.textContent || v) : v);
    const guardado = new WeakMap();  // último valor que quedó en la base, por campo
    form.querySelectorAll('#result_list input, #result_list select, #result_list textarea').forEach((el) => { if (editable(el)) guardado.set(el, valor(el)); });
    let cola = Promise.resolve();

    const enviar = (el, anterior, conDeshacer) => {
      const tr = el.closest('tr'), td = el.closest('td');
      td.classList.remove('autoguardado--ok', 'autoguardado--error'); td.classList.add('autoguardado--guardando');
      td.removeAttribute('title');
      const datos = new FormData(form);
      datos.delete('action'); datos.delete('index'); datos.delete('_selected_action'); datos.delete('select_across');
      datos.set('_save', boton.value || 'Guardar');
      cola = cola.then(() => fetch(form.getAttribute('action') || location.href, { method: 'POST', body: datos, credentials: 'same-origin',
                                                                    headers: { 'X-Requested-With': 'XMLHttpRequest' } })
        .then((r) => r.text().then((t) => ({ r, doc: new DOMParser().parseFromString(t, 'text/html') })))
        .then(({ r, doc }) => {
          td.classList.remove('autoguardado--guardando');
          // Django deja el id oculto de cada fila después de la tabla (no adentro de la fila): se busca la fila de la
          // respuesta por el id del objeto, por si el orden cambió con lo que se guardó.
          const n = (el.name.match(/^form-(\d+)-/) || [])[1];
          const pk = form.querySelector(`input[name="form-${n}-id"]`)?.value;
          const idNuevo = pk && [...doc.querySelectorAll('input[name$="-id"]')].find((i) => /^form-\d+-id$/.test(i.name) && i.value === pk);
          const m = idNuevo && idNuevo.name.match(/^form-(\d+)-id$/)[1];
          const nueva = m != null ? doc.querySelector(`#result_list [name^="form-${m}-"]`)?.closest('tr') : null;
          const errores = nueva && nueva.querySelector('.errorlist');
          const avisos = [...doc.querySelectorAll('.messagelist li.warning, .messagelist li.error')].map((li) => li.textContent.trim());
          if (!r.ok || errores || doc.querySelector('.errornote')) {
            poner(el, anterior); guardado.set(el, anterior);
            const msg = (errores && errores.textContent.trim()) || doc.querySelector('.errornote')?.textContent.trim()
              || (en ? 'It was not saved.' : 'No se guardó.');
            td.classList.add('autoguardado--error'); td.title = msg;
            avisar(msg, true);
            return;
          }
          if (nueva) {  // la fila como quedó en la base (puede haber cambiado algo más, o un control dejó el valor viejo)
            const nombres = new Map([...nueva.querySelectorAll('input, select, textarea')].map((i) => [campo(i), i]));
            [...tr.cells].forEach((celda, n) => {
              const otra = nueva.cells[n]; if (!otra || celda.classList.contains('fila-acciones') || celda.querySelector('input.action-select')) return;
              const propio = celda.querySelector('input, select, textarea');
              if (propio && editable(propio)) {
                const de = nombres.get(campo(propio)); if (de) { poner(propio, valor(de)); guardado.set(propio, valor(de)); }
              } else if (!propio) { celda.innerHTML = otra.innerHTML; }
            });
          }
          const quedo = guardado.get(el);
          avisos.forEach((m) => avisar(m, true));
          if (String(quedo) !== String(valor(el))) return;
          td.classList.add('autoguardado--ok'); setTimeout(() => td.classList.remove('autoguardado--ok'), 1600);
          if (!avisos.length) {
            avisar(en ? 'Saved' : 'Guardado', false, conDeshacer && String(anterior) !== String(quedo) ? () => {
              poner(el, anterior); cambio(el, true);
            } : null);
          }
          window.lucide && lucide.createIcons();
        })
        .catch(() => {
          td.classList.remove('autoguardado--guardando'); td.classList.add('autoguardado--error');
          poner(el, anterior); guardado.set(el, anterior);
          avisar(en ? 'It was not saved. Check the connection and try again.' : 'No se guardó. Revisá la conexión y probá de nuevo.', true);
        }));
    };

    const cambio = async (el, esDeshacer) => {
      const anterior = guardado.get(el), ahora = valor(el);
      if (String(anterior) === String(ahora)) return;
      const pide = (confirmar[campo(el)] || {})[String(ahora)];
      if (pide) {
        const fila = el.closest('tr')?.querySelector('th')?.textContent.trim() || '';
        const ok = await preguntar((en ? 'Change to «' : '¿Pasar a «') + textoDe(el, ahora) + (en ? '»?' : '»?'),
                                   (fila ? fila + ': ' : '') + pide);
        if (!ok) { poner(el, anterior); return; }
      }
      guardado.set(el, ahora);
      enviar(el, anterior, !pide && !esDeshacer);
    };

    form.addEventListener('change', (e) => { const el = e.target; if (editable(el)) cambio(el); });
    form.addEventListener('keydown', (e) => {
      const el = e.target; if (!editable(el) || el.tagName === 'SELECT' || el.type === 'checkbox') return;
      if (e.key === 'Enter') { e.preventDefault(); el.blur(); }
      if (e.key === 'Escape') { poner(el, guardado.get(el)); el.blur(); }
    });
    // Que Enter en un campo no mande el formulario entero
    form.addEventListener('submit', (e) => { if (e.submitter && e.submitter.name === '_save') e.preventDefault(); });
  }
  // Campanita: queda abierta un momento al sacar el mouse, para poder llegar a cada aviso
  function campana() {
    document.querySelectorAll('.campana:not([data-ok])').forEach((c) => {
      c.dataset.ok = '1';
      let t = null;
      c.addEventListener('mouseenter', () => {
        clearTimeout(t); document.querySelectorAll('.campana.abierta').forEach((o) => o !== c && o.classList.remove('abierta'));
        c.classList.add('abierta');
      });
      c.addEventListener('mouseleave', () => { t = setTimeout(() => c.classList.remove('abierta'), 450); });
    });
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
    ojos(root);
    kanban(root); taller(); indicador(); subida(root); altoChat(); chatAbajo(root); filtros(); campana(); acciones(); autoguardado();
    if (window.p3dVisor) root.querySelectorAll('[data-visor3d]:not([data-ok])').forEach((el) => { el.dataset.ok = '1'; window.p3dVisor(el); });
  }
  // Ojito en los campos de contraseña (08/12/2026): muestra u oculta lo que se escribe. En todas las pantallas que cargan
  // este script (entrar, contraseña nueva, admin). Íconos dibujados acá porque la pantalla de entrar no carga lucide.
  const OJO = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  const OJO_NO = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.7 5.1A10.9 10.9 0 0 1 12 5c6.5 0 10 7 10 7a17.6 17.6 0 0 1-3.2 4.2M6.6 6.6C3.9 8.4 2 12 2 12s3.5 7 10 7c1.9 0 3.6-.6 5-1.5"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/><path d="M2 2l20 20"/></svg>';
  function ojos(root) {
    root.querySelectorAll('input[type="password"]:not([data-ojo])').forEach((i) => {
      i.dataset.ojo = '1';
      const caja = document.createElement('span'); caja.className = 'con-ojo';
      i.parentNode.insertBefore(caja, i); caja.appendChild(i);
      const b = document.createElement('button'); b.type = 'button'; b.className = 'ojo';
      b.title = 'Mostrar contraseña'; b.setAttribute('aria-label', b.title); b.innerHTML = OJO;
      b.addEventListener('click', () => {
        const ver = i.type === 'password'; i.type = ver ? 'text' : 'password';
        b.innerHTML = ver ? OJO_NO : OJO; b.title = ver ? 'Ocultar contraseña' : 'Mostrar contraseña';
        b.setAttribute('aria-label', b.title); i.focus();
      });
      caja.appendChild(b);
    });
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
