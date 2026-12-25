document.querySelectorAll('input[data-autosubmit]').forEach(function (el) {
  el.addEventListener('change', function () { if (el.files.length) el.form.submit(); });
});

(function () {
  var box = document.getElementById('cerca-collegamento');
  if (!box) return;
  var out = document.getElementById('risultati-collegamento');
  var id = box.dataset.doc, t;
  box.addEventListener('input', function () {
    clearTimeout(t);
    t = setTimeout(async function () {
      var q = box.value.trim();
      out.textContent = '';
      if (!q) return;
      var r = await fetch('/api/docs?q=' + encodeURIComponent(q) + '&escludi=' + id);
      if (!r.ok) return;
      (await r.json()).forEach(function (d) {
        var f = document.createElement('form');
        f.method = 'post'; f.action = '/doc/' + id + '/link';
        var h = document.createElement('input');
        h.type = 'hidden'; h.name = 'altro'; h.value = d.id;
        var b = document.createElement('button');
        b.className = 'btn vuoto piccolo'; b.type = 'submit';
        b.textContent = d.title + (d.famiglia ? '  (' + d.famiglia + ')' : '');
        f.append(h, b); out.append(f);
      });
      if (!out.children.length) out.textContent = 'Nessun documento trovato.';
    }, 250);
  });
})();

document.querySelectorAll('[data-modifica]').forEach(function (b) {
  b.addEventListener('click', function () {
    document.getElementById('f-nome').value = b.dataset.nome;
    var fid = document.getElementById('f-id');
    if (fid) {
      fid.value = b.dataset.id || '';
      document.getElementById('f-vecchio').textContent = '«' + b.dataset.nome + '»';
      document.getElementById('f-modifica').hidden = false;
    }
    document.getElementById('f-campi').value = b.dataset.campi;
    document.getElementById('f-nome').focus();
    window.scrollTo({ top: 0 });
  });
});

// Etichette: i pulsanti "Già usate" aggiungono il nome al campo
document.querySelectorAll('[data-etichetta]').forEach(function (b) {
  b.addEventListener('click', function () {
    var inp = document.getElementById('etichette');
    var cur = inp.value.split(/[,;]+/).map(function (x) { return x.trim(); }).filter(Boolean);
    var nome = b.dataset.etichetta;
    if (!cur.some(function (x) { return x.toLowerCase() === nome.toLowerCase(); })) cur.push(nome);
    inp.value = cur.join(', ');
  });
});

// Lettura del testo in corso: controlla ogni 4 secondi e aggiorna la pagina a lettura finita
(function () {
  var el = document.getElementById('ocr-stato');
  if (!el) return;
  var modificato = false, giri = 0;
  document.querySelectorAll('.doc form input, .doc form textarea, .doc form select').forEach(function (i) {
    i.addEventListener('input', function () { modificato = true; });
  });
  var t = setInterval(async function () {
    if (++giri > 45) { clearInterval(t); return; }
    try {
      var r = await fetch('/api/doc/' + el.dataset.doc + '/stato');
      if (!r.ok) return;
      var j = await r.json();
      if (j.ocr !== 'todo' && j.ocr !== 'work') {
        clearInterval(t);
        if (!modificato) location.reload();
        else el.textContent = 'Lettura terminata. Salva le modifiche e ricarica la pagina per vedere la scadenza trovata.';
      }
    } catch (e) { /* riprova al prossimo giro */ }
  }, 4000);
})();

// Selezione dei documenti per esportare o stampare
(function () {
  var form = document.getElementById('selezione');
  if (!form) return;
  var caselle = Array.prototype.slice.call(form.querySelectorAll('input[name="ids"]'));
  var testo = document.getElementById('sel-n');
  var bottoni = form.querySelectorAll('[data-serve-sel]');
  function aggiorna() {
    var n = caselle.filter(function (c) { return c.checked; }).length;
    testo.textContent = n === 0 ? 'Nessun documento scelto'
      : n === 1 ? '1 documento scelto' : n + ' documenti scelti';
    bottoni.forEach(function (b) { b.disabled = n === 0; });
    caselle.forEach(function (c) { c.closest('.cella').classList.toggle('scelta', c.checked); });
  }
  caselle.forEach(function (c) { c.addEventListener('change', aggiorna); });
  // 3.4.3: cestino dei documenti scelti, con doppia conferma
  var cest = form.querySelector('[data-cestino]');
  if (cest) cest.addEventListener('click', function (e) {
    var n = caselle.filter(function (c) { return c.checked; }).length;
    var cosa = n === 1 ? 'il documento scelto' : 'i ' + n + ' documenti scelti';
    if (!confirm('Spostare nel cestino ' + cosa + '?') ||
        !confirm('Confermi? ' + (n === 1 ? 'Sparirà' : 'Spariranno') + ' dall\'elenco. ' +
                 'Si possono ripristinare dal Cestino finché non viene svuotato.')) e.preventDefault();
  });
  document.getElementById('sel-tutti').addEventListener('click', function () {
    caselle.forEach(function (c) { c.checked = true; }); aggiorna();
  });
  document.getElementById('sel-nessuno').addEventListener('click', function () {
    caselle.forEach(function (c) { c.checked = false; }); aggiorna();
  });
  aggiorna();
})();


// Visore immagini (3.0.1): zoom, adatta, rotazione della vista, schermo intero, trascinamento
document.querySelectorAll('[data-visore]').forEach(function (v) {
  var area = v.querySelector('.visore-area'), tela = v.querySelector('.visore-tela');
  var img = tela.querySelector('img'), etich = v.querySelector('.visore-zoom');
  var scala = 1, rot = 0, adatta = true;
  function base() {
    var w = img.naturalWidth, h = img.naturalHeight;
    if (rot % 180) { var t = w; w = h; h = t; }
    var aw = area.clientWidth - 24, ah = area.clientHeight - 24;
    return { w: w, h: h, f: Math.min(aw / w, ah / h, 1) };
  }
  function disegna() {
    if (!img.naturalWidth) return;
    var b = base();
    if (adatta) scala = b.f;
    var W = b.w * scala, H = b.h * scala;
    tela.style.width = W + 'px'; tela.style.height = H + 'px';
    img.style.width = img.naturalWidth * scala + 'px';
    img.style.height = img.naturalHeight * scala + 'px';
    img.style.transform = 'translate(-50%, -50%) rotate(' + rot + 'deg)';
    etich.textContent = Math.round(scala * 100) + '%';
  }
  function zoom(k) { adatta = false; scala = Math.min(Math.max(scala * k, 0.05), 8); disegna(); }
  v.querySelector('.visore-barra').addEventListener('click', function (e) {
    var a = e.target.closest('button'); if (!a) return;
    var az = a.dataset.az;
    if (az === 'piu') zoom(1.25);
    else if (az === 'meno') zoom(0.8);
    else if (az === 'adatta') { adatta = true; disegna(); }
    else if (az === 'ruota') { rot = (rot + 90) % 360; if (adatta) disegna(); else disegna(); }
    else if (az === 'schermo') {
      if (document.fullscreenElement) document.exitFullscreen();
      else if (v.requestFullscreen) v.requestFullscreen();
    }
  });
  area.addEventListener('dblclick', function () { if (adatta) zoom(2); else { adatta = true; disegna(); } });
  area.addEventListener('wheel', function (e) {
    if (!e.ctrlKey) return;
    e.preventDefault(); zoom(e.deltaY < 0 ? 1.1 : 0.9);
  }, { passive: false });
  var x0, y0, sx, sy, giu = false;
  area.addEventListener('pointerdown', function (e) {
    if (e.pointerType !== 'mouse') return;
    giu = true; x0 = e.clientX; y0 = e.clientY; sx = area.scrollLeft; sy = area.scrollTop;
    area.classList.add('trascina');
  });
  window.addEventListener('pointermove', function (e) {
    if (!giu) return;
    area.scrollLeft = sx - (e.clientX - x0); area.scrollTop = sy - (e.clientY - y0);
  });
  window.addEventListener('pointerup', function () { giu = false; area.classList.remove('trascina'); });
  img.addEventListener('dragstart', function (e) { e.preventDefault(); });
  if (img.complete) disegna(); else img.addEventListener('load', disegna);
  window.addEventListener('resize', function () { if (adatta) disegna(); });
  document.addEventListener('fullscreenchange', function () { setTimeout(function () { if (adatta) disegna(); }, 50); });
});

// v3.1: griglia o elenco (la scelta resta nel browser)
(function () {
  var lista = document.getElementById('documenti');
  var gruppo = document.querySelector('.vista');
  if (!lista || !gruppo) return;
  function imposta(v) {
    lista.classList.toggle('elenco', v === 'elenco');
    gruppo.querySelectorAll('button').forEach(function (b) {
      var on = b.dataset.vista === v;
      b.classList.toggle('on', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
  var salvata = 'griglia';
  try { salvata = localStorage.getItem('tab-vista') || 'griglia'; } catch (e) {}
  imposta(salvata);
  gruppo.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b) return;
    imposta(b.dataset.vista);
    try { localStorage.setItem('tab-vista', b.dataset.vista); } catch (e2) {}
  });
})();

// v3.2: scadenze ricorrenti - scegliendo un tipo noto propone l'intervallo giusto
(function () {
  var t = document.querySelector('input[list="tipi-ricorrenti"]');
  var sel = document.querySelector('.sel-mesi');
  if (!t || !sel) return;
  t.addEventListener('change', function () {
    var o = document.querySelector('#tipi-ricorrenti option[value="' + t.value.replace(/"/g, '') + '"]');
    if (o && o.dataset.mesi) { sel.value = o.dataset.mesi; sel.dispatchEvent(new Event('change')); }
  });
})();

// v3.3: sezioni della barra laterale che si aprono e chiudono (il browser ricorda la scelta)
(function () {
  var chiave = 'tab-sez-chiuse', chiuse = [];
  try { chiuse = JSON.parse(localStorage.getItem(chiave) || '[]'); } catch (e) { chiuse = []; }
  document.querySelectorAll('details.sez').forEach(function (d) {
    var nome = d.dataset.sez;
    if (chiuse.indexOf(nome) >= 0 && !d.querySelector('.voce.on')) d.open = false;
    d.addEventListener('toggle', function () {
      var i = chiuse.indexOf(nome);
      if (d.open && i >= 0) chiuse.splice(i, 1);
      if (!d.open && i < 0) chiuse.push(nome);
      try { localStorage.setItem(chiave, JSON.stringify(chiuse)); } catch (e) {}
    });
    var f = d.querySelector('.filtra');
    if (f) f.addEventListener('input', function () {
      var t = f.value.trim().toLowerCase();
      d.querySelectorAll('.voce').forEach(function (v) {
        v.style.display = !t || v.textContent.toLowerCase().indexOf(t) >= 0 ? '' : 'none';
      });
    });
  });
})();

// v3.3.2: pulsante «Copia» (per esempio il codice cliente)
document.querySelectorAll('[data-copia]').forEach(function (b) {
  b.addEventListener('click', function () {
    var campo = document.querySelector(b.dataset.copia);
    if (!campo) return;
    var fatto = function () { var t = b.textContent; b.textContent = 'Copiato'; setTimeout(function () { b.textContent = t; }, 1500); };
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(campo.value).then(fatto); }
    else { campo.select(); try { document.execCommand('copy'); fatto(); } catch (e) {} }
  });
});

// v3.4.5: selezionare un valore (o un'etichetta) nel testo della bolletta e assegnarlo a un dato
(function () {
  var MESI = ['gennaio','febbraio','marzo','aprile','maggio','giugno','luglio','agosto','settembre','ottobre','novembre','dicembre'];
  function inData(t) {
    var m = t.match(/(\d{1,2})\s*[\/.\-]\s*(\d{1,2})\s*[\/.\-]\s*(\d{2,4})/);
    var g, me, a;
    if (m) { g = +m[1]; me = +m[2]; a = +m[3]; if (a < 100) a += 2000; }
    else {
      m = t.toLowerCase().match(/(\d{1,2})\s+([a-zà-ù]+)\s+(\d{4})/);
      if (!m || MESI.indexOf(m[2]) < 0) return null;
      g = +m[1]; me = MESI.indexOf(m[2]) + 1; a = +m[3];
    }
    if (me < 1 || me > 12 || g < 1 || g > 31) return null;
    return a + '-' + (me < 10 ? '0' : '') + me + '-' + (g < 10 ? '0' : '') + g;
  }
  var menu = document.createElement('div');
  menu.className = 'menu-sel'; menu.hidden = true;
  document.body.appendChild(menu);
  var scelto = '';
  function chiudi() { menu.hidden = true; }
  function voci(pre) {
    var form = document.getElementById(pre.dataset.form);
    if (!form) return [];
    if (pre.dataset.modo === 'etichetta') {
      return Array.prototype.map.call(form.querySelectorAll('input[data-campo]'), function (inp) {
        return { nome: inp.closest('tr').cells[0].textContent.trim(), input: inp };
      });
    }
    return Array.prototype.map.call(form.querySelectorAll('label.campo'), function (l) {
      return { nome: l.firstChild.textContent.trim(), input: l.querySelector('input') };
    }).filter(function (v) { return v.input; });
  }
  function assegna(pre, v) {
    var t = scelto.replace(/\s+/g, ' ').trim();
    if (pre.dataset.modo === 'etichetta') {
      v.input.value = t.replace(/[^A-Za-zÀ-ÿ'’ ]+/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
    } else if (v.input.type === 'date') {
      var d = inData(t);
      if (!d) { alert('In «' + t + '» non trovo una data. Seleziona solo la data, per esempio 16/01/2027.'); return; }
      v.input.value = d;
    } else if (v.input.getAttribute('inputmode') === 'decimal') {
      var m = t.match(/-?\d{1,3}(?:[.\s]\d{3})*(?:,\d{1,2})?|-?\d+(?:[.,]\d{1,2})?/);
      if (!m) { alert('In «' + t + '» non trovo un importo.'); return; }
      v.input.value = m[0].replace(/\s/g, '');
    } else {
      v.input.value = t;
    }
    v.input.classList.remove('appena'); void v.input.offsetWidth; v.input.classList.add('appena');
    chiudi();
    window.getSelection().removeAllRanges();
  }
  function mostra(pre) {
    var sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return;
    if (!pre.contains(sel.anchorNode) || !pre.contains(sel.focusNode)) return;
    scelto = sel.toString();
    if (!scelto.trim() || scelto.length > 200) return;
    var r = sel.getRangeAt(0).getBoundingClientRect();
    menu.innerHTML = '';
    var tit = document.createElement('p');
    tit.textContent = (pre.dataset.modo === 'etichetta' ? 'Etichetta per:' : '«' + scelto.trim().slice(0, 40) + '» è:');
    menu.appendChild(tit);
    voci(pre).forEach(function (v) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'btn vuoto piccolo'; b.textContent = v.nome;
      b.addEventListener('click', function () { assegna(pre, v); });
      menu.appendChild(b);
    });
    var x = document.createElement('button');
    x.type = 'button'; x.className = 'link-btn'; x.textContent = 'annulla';
    x.addEventListener('click', chiudi);
    menu.appendChild(x);
    menu.hidden = false;
    var top = window.scrollY + r.bottom + 6, left = Math.max(8, Math.min(window.scrollX + r.left, window.scrollX + document.documentElement.clientWidth - menu.offsetWidth - 8));
    menu.style.top = top + 'px'; menu.style.left = left + 'px';
  }
  document.querySelectorAll('pre.testo-sel').forEach(function (pre) {
    pre.addEventListener('mouseup', function () { setTimeout(function () { mostra(pre); }, 10); });
    pre.addEventListener('touchend', function () { setTimeout(function () { mostra(pre); }, 350); });
  });
  document.addEventListener('selectionchange', function () {
    var sel = window.getSelection();
    if (!menu.hidden && sel && sel.isCollapsed) setTimeout(function () { if (window.getSelection().isCollapsed) chiudi(); }, 300);
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') chiudi(); });
})();

// v3.5: nel modulo «Conti e carte» i campi della carta di credito si vedono solo per le carte di credito
(function () {
  var tipo = document.getElementById('tipo-conto');
  if (!tipo) return;
  function aggiorna() {
    var cc = tipo.value === 'credito', carta = tipo.value !== 'conto';
    document.querySelectorAll('.campo-charge_day').forEach(function (e) { e.hidden = !cc; });
    document.querySelectorAll('.campo-linked_id').forEach(function (e) { e.hidden = !carta; });
    document.querySelectorAll('.campo-purpose').forEach(function (e) { e.hidden = carta; });
  }
  tipo.addEventListener('change', aggiorna); aggiorna();
})();

// v3.5.1: righe delle condizioni della ricerca avanzata
(function () {
  var dati = document.getElementById('q-dati');
  var box = document.getElementById('condizioni');
  if (!dati || !box) return;
  try { dati = JSON.parse(dati.textContent); } catch (e) { return; }
  function el(tag, attr) { var e = document.createElement(tag); for (var k in (attr || {})) e.setAttribute(k, attr[k]); return e; }
  function opzioni(sel, lista, val) {
    lista.forEach(function (x) { var o = el('option', { value: x[0] }); o.textContent = x[1]; if (String(x[0]) === String(val)) o.selected = true; sel.appendChild(o); });
  }
  function riga(div, c, o, v, v2) {
    div.innerHTML = '';
    var sc = el('select', { name: 'c', 'aria-label': 'Campo' });
    opzioni(sc, Object.keys(dati.campi).map(function (k) { return [k, dati.campi[k][0]]; }), c);
    var campo = sc.value, tipo = dati.campi[campo][1];
    var so = el('select', { name: 'o', 'aria-label': 'Confronto' });
    opzioni(so, dati.operatori[tipo], o);
    var vals = el('div', { 'class': 'valori' });
    var iv, multi = null, iv2 = el('input', { name: 'v2', placeholder: 'e …' });
    if (tipo === 'scelta' || tipo === 'etichetta') {
      // v3.5.2: si possono scegliere più valori (caselle da spuntare); il valore viaggia come "3,7,9"
      iv = el('input', { type: 'hidden', name: 'v' });
      iv.value = v || '';
      multi = el('div', { 'class': 'multi', role: 'group', 'aria-label': 'Valori' });
      var gia = String(v || '').split(',');
      var lista = dati.liste[campo] || [];
      var filtro = null;
      if (lista.length > 8) {
        filtro = el('input', { type: 'search', placeholder: 'filtra…', 'class': 'filtro-multi' });
        multi.appendChild(filtro);
      }
      var elenco = el('div', { 'class': 'voci-multi' });
      function aggiornaValore() {
        iv.value = Array.prototype.filter.call(elenco.querySelectorAll('input'), function (x) { return x.checked; })
          .map(function (x) { return x.value; }).join(',');
      }
      lista.forEach(function (x) {
        var lab = el('label'), cb = el('input', { type: 'checkbox', value: x[0] });
        if (gia.indexOf(String(x[0])) >= 0) cb.checked = true;
        cb.addEventListener('change', aggiornaValore);
        lab.appendChild(cb); lab.appendChild(document.createTextNode(' ' + x[1])); elenco.appendChild(lab);
      });
      if (!lista.length) elenco.textContent = 'Nessun valore disponibile';
      if (filtro) filtro.addEventListener('input', function () {
        var f = filtro.value.toLowerCase();
        Array.prototype.forEach.call(elenco.children, function (l) {
          l.style.display = (!f || l.textContent.toLowerCase().indexOf(f) >= 0 || l.querySelector('input').checked) ? '' : 'none';
        });
      });
      multi.appendChild(elenco);
      vals.appendChild(multi);
    } else {
      iv = el('input', { name: 'v' });
      iv.placeholder = tipo === 'data' ? 'gg/mm/aaaa o oggi+30' : tipo === 'numero' ? 'es. 100,50' : 'valore';
      iv.value = v || '';
    }
    iv2.value = v2 || '';
    vals.appendChild(iv); vals.appendChild(iv2);
    var tolgo = el('button', { type: 'button', 'class': 'link-btn', title: 'Togli questa condizione' });
    tolgo.textContent = '✕';
    tolgo.addEventListener('click', function () { if (box.children.length > 1) div.remove(); else riga(div, campo, '', '', ''); });
    function aggiorna() {
      var op = so.value;
      var senza = (op === 'vuoto' || op === 'pieno' || tipo === 'si_no');
      (multi || iv).style.visibility = senza ? 'hidden' : 'visible';
      iv2.style.display = op === 'tra' ? '' : 'none';
    }
    sc.addEventListener('change', function () { riga(div, sc.value, '', '', ''); });
    so.addEventListener('change', aggiorna);
    div.appendChild(sc); div.appendChild(so); div.appendChild(vals); div.appendChild(tolgo);
    aggiorna();
  }
  Array.prototype.forEach.call(box.querySelectorAll('.cond'), function (d) {
    var c = d.dataset.c in dati.campi ? d.dataset.c : Object.keys(dati.campi)[0];
    riga(d, c, d.dataset.o, d.dataset.v, d.dataset.v2);
  });
  document.getElementById('aggiungi-cond').addEventListener('click', function () {
    var d = el('div', { 'class': 'cond' }); box.appendChild(d); riga(d, 'doc_date', '>=', '', '');
  });
  var tutti = document.getElementById('tutti-q');
  if (tutti) tutti.addEventListener('change', function () {
    document.querySelectorAll('.sel-q').forEach(function (x) { x.checked = tutti.checked; });
  });
  var fr = document.getElementById('f-risultato');
  if (fr) fr.addEventListener('submit', function (e) {
    if (!fr.querySelector('.sel-q:checked')) { e.preventDefault(); alert('Scegli almeno un documento con la casella a sinistra.'); }
  });
})();

// v3.6: nella pagina Funzioni, spegnendo una funzione base quelle che la richiedono si mostrano ferme
(function () {
  var form = document.querySelector('.funzioni-form');
  if (!form) return;
  function aggiorna() {
    form.querySelectorAll('li[data-richiede]').forEach(function (li) {
      var req = li.getAttribute('data-richiede');
      if (!req) return;
      var ok = req.split(',').every(function (k) {
        var b = form.querySelector('input[name="' + k + '"]');
        return b && b.checked;
      });
      li.classList.toggle('in-attesa', !ok);
    });
  }
  form.addEventListener('change', aggiorna); aggiorna();
})();

// v3.6: «ogni … mesi (scrivi tu)» mostra il campo per il numero di mesi
(function () {
  document.querySelectorAll('.sel-mesi').forEach(function (sel) {
    var campo = sel.form && sel.form.querySelector('.campo-mesi-n');
    if (!campo) return;
    function aggiorna() { campo.hidden = sel.value !== '-1'; }
    sel.addEventListener('change', aggiorna); aggiorna();
  });
})();

// v3.6: pulsanti che aprono una riga nascosta (es. «Fatto» delle manutenzioni)
document.addEventListener('click', function (e) {
  var b = e.target.closest('[data-apri]');
  if (!b) return;
  var r = document.getElementById(b.getAttribute('data-apri'));
  if (r) { r.hidden = !r.hidden; if (!r.hidden) { var f = r.querySelector('input,select'); if (f) f.focus(); } }
});

// v3.7: pulsanti che riempiono un campo con un valore proposto (es. fine garanzia)
document.addEventListener('click', function (e) {
  var b = e.target.closest('[data-riempi]');
  if (!b) return;
  var f = b.form || b.closest('form') || document;
  var c = f.querySelector('[name="' + b.getAttribute('data-riempi') + '"]');
  if (c) { c.value = b.getAttribute('data-valore'); c.focus(); }
});

// v3.7: modelli delle tasse nella pagina delle uscite
document.addEventListener('click', function (e) {
  var b = e.target.closest('[data-modello-nome]');
  if (!b) return;
  var f = b.closest('form');
  f.querySelector('[name="name"]').value = b.getAttribute('data-modello-nome');
  var cat = f.querySelector('[name="category"]'); if (cat) cat.value = 'Tasse';
  var m = f.querySelector('[name="months"]'); if (m) { m.value = b.getAttribute('data-modello-mesi'); m.dispatchEvent(new Event('change')); }
  var d = b.getAttribute('data-modello-data');
  var nd = f.querySelector('[name="next_date"]'); if (nd) nd.value = d;
  var a = f.querySelector('[name="amount"]'); if (a) a.focus();
});
