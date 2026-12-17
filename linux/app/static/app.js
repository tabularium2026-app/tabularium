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
  document.getElementById('sel-tutti').addEventListener('click', function () {
    caselle.forEach(function (c) { c.checked = true; }); aggiorna();
  });
  document.getElementById('sel-nessuno').addEventListener('click', function () {
    caselle.forEach(function (c) { c.checked = false; }); aggiorna();
  });
  aggiorna();
})();
