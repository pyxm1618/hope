'use strict';

// Choose a face for an entire name, answer or letter. Only public font pages
// are fetched. Do not put private text in URLs, attributes, storage or logs.
window.HopeType = (() => {
  const families = {
    LongCang: ['LongCang', 'XiHand', 'XiSong'],
    XiHand: ['XiHand', 'XiSong'],
    XiSong: ['XiSong'],
  };
  const system = 'system-ui';
  const coverage = new Map();

  // Ranges are generated from each file's actual cmap. A wildcard default
  // in an older WebView is not evidence that a face contains every glyph.
  function addPoints(face, points) {
    for (const token of (face.unicodeRange || '').split(',')) {
      const match = /^U\+([0-9a-f]+)(?:-([0-9a-f]+))?$/i.exec(token.trim());
      if (!match) continue;
      const first = parseInt(match[1], 16), last = parseInt(match[2] || match[1], 16);
      if (first === 0 && last === 0x10ffff) continue;
      for (let cp = first; cp <= last; cp++) points.add(cp);
    }
  }

  const familyOf = name => name.replace(/["']/g, '').trim();
  function supports(family, text) {
    if (!document.fonts?.load || !document.fonts.check) return false;
    if (!coverage.has(family)) {
      const points = new Set();
      for (const face of document.fonts) {
        if (familyOf(face.family) === family) addPoints(face, points);
      }
      coverage.set(family, points);
    }
    const points = coverage.get(family);
    for (const char of text) {
      if (!points.has(char.codePointAt(0)) && !/[\r\n\t]/.test(char)) return false;
    }
    return true;
  }

  const spec = (family, weight) => weight + ' 20px ' + family;

  // Use the same selection order when warming the canvas and when editing.
  async function loadFamily(preferred, text, weight) {
    for (const family of families[preferred]) {
      if (!supports(family, text)) continue;
      const font = spec(family, weight);
      if (document.fonts.check(font, text)) return family;
      const loaded = await document.fonts.load(font, text).then(
        faces => faces.length > 0 && faces.every(face => face.status === 'loaded'),
        () => false // failed page: try the next family for the entire run
      );
      if (loaded) return family;
    }
    return system;
  }

  // Canvas paint is synchronous. The gift's existing preparation stage has
  // already requested the faces. A failed or late slice must not split a label.
  function readyFamily(preferred, text, weight) {
    return families[preferred].find(family =>
      supports(family, text) && document.fonts.check(spec(family, weight), text)
    ) || system;
  }

  const signature = '.hg-from textarea,.hg-sign input,.hg-signature input,.hg-signed,' +
    '.hg-facts>div:first-of-type,.fa-letter strong,.fa-letter-page>strong';
  const handwriting = '.ws-ink:not(.ws-travel),.ws-original p,.hg-who input,.hg-salute span,' +
    '.hg-18 textarea,.hg-24 textarea,.hg-letter p,.hg-pair section>p,' +
    '.fa-letter-page h2,.fa-letter-page p,#entry,#revisit-ans,[data-studio-tone="proof"] #sheet-note,' +
    '.hand.j-private-text,.note .j-private-text';
  const serif = '.ws-question,.ws-option>span,.ws-phrases button,.fc-question h2,.fa-wish h2,' +
    '.fa-compare p,.fa-letter-page small,[data-design="31"] h2,.hg-names span,.hg-pair h3,' +
    '.hg-facts b,.hg-who h4,.hg-40 #sheet-title,h3.j-private-text,h4.j-private-text,' +
    '[data-studio-tone="choose"] #sheet-note,.hg-view #sheet-note';
  const runs = [signature, handwriting, serif].join(',');
  const latest = new WeakMap();

  async function apply(node) {
    if (!node.isConnected) return;
    delete node.dataset.fontMissing;
    const preferred = node.matches(signature) ? 'LongCang' : node.matches(handwriting) ? 'XiHand' : 'XiSong';
    const text = node.matches('input,textarea') ? node.value : node.textContent;
    const ticket = {};
    latest.set(node, ticket);
    if (!text) {
      delete node.dataset.typeface;
      return;
    }
    const weight = preferred === 'XiSong' && Number(getComputedStyle(node).fontWeight) >= 600 ? 600 : 400;
    const current = () => latest.get(node) === ticket && node.isConnected && node.matches(runs);
    function show(family) {
      node.dataset.typeface = family;
      if (node.matches('.fa-letter strong')) {
        node.classList.toggle('fc-signature-face', family === 'LongCang');
        node.classList.toggle('fc-fine-signature', family === 'LongCang' && [...text].length <= 4);
      }
    }
    const ready = readyFamily(preferred, text, weight);
    // A pending first choice should not flash a mixture of partial faces.
    if (ready === preferred) return show(ready);
    show(ready);
    const loaded = await loadFamily(preferred, text, weight);
    if (current()) show(loaded);
  }

  // Fixed labels normally need no JS. A missing slice should not leave a
  // single system glyph inside a sentence, including on later navigation.
  const fixed = 'h1,h2,h3,h4,p,span,button,label,small,strong,summary,a,time,li,div';
  const unavailable = new Map();
  function checkLabel(node) {
    if (!node.isConnected || node.matches(runs)) return;
    delete node.dataset.fontMissing;
    const text = [...node.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('');
    if (!text.trim()) return;
    const style = getComputedStyle(node);
    const family = familyOf(style.fontFamily.split(',')[0]);
    const weight = family === 'XiSong' && Number(style.fontWeight) >= 600 ? 600 : 400;
    const missing = unavailable.get(spec(family, weight));
    if (missing && [...text].some(c => missing.has(c.codePointAt(0)))) node.dataset.fontMissing = '';
  }
  function checkFixedLabels() {
    for (const face of document.fonts) {
      if (face.status !== 'error') continue;
      const key = spec(familyOf(face.family), parseInt(face.weight, 10) >= 600 ? 600 : 400);
      if (!unavailable.has(key)) unavailable.set(key, new Set());
      addPoints(face, unavailable.get(key));
    }
    if (unavailable.size) document.querySelectorAll(fixed).forEach(checkLabel);
  }
  if (document.fonts?.check) {
    document.fonts.addEventListener('loadingerror', checkFixedLabels);
    checkFixedLabels();
  }

  // These views replace their children in place. Observe only text and new
  // elements, never style/class changes or animation frames.
  const observer = new MutationObserver(records => {
    const changed = new Set();
    for (const record of records) {
      const parent = record.target.nodeType === 1 ? record.target : record.target.parentElement;
      if (unavailable.size && parent?.matches(fixed)) checkLabel(parent);
      const owner = parent?.closest(runs);
      if (owner) changed.add(owner);
      for (const child of record.addedNodes) {
        if (child.nodeType !== 1) continue;
        if (unavailable.size) {
          if (child.matches(fixed)) checkLabel(child);
          child.querySelectorAll(fixed).forEach(checkLabel);
        }
        if (child.matches(runs)) changed.add(child);
        child.querySelectorAll(runs).forEach(node => changed.add(node));
      }
    }
    // A dialog reuses #sheet-title and #sheet-note for other roles.
    for (const record of records) {
      for (const node of record.removedNodes) {
        if (node.nodeType === 1 && node.hasAttribute('data-typeface') && !node.matches(runs)) {
          delete node.dataset.typeface;
        }
      }
    }
    changed.forEach(apply);
  });
  observer.observe(document.body, {childList: true, subtree: true, characterData: true});
  for (const event of ['input', 'compositionend']) {
    document.addEventListener(event, e => {
      if (!e.isComposing && e.target.matches(runs)) apply(e.target);
    });
  }
  return {readyFamily, loadFamily};
})();
