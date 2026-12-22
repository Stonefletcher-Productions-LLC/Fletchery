// What test-portal.cjs measures inside the page: contrast, text size, touch targets and sideways overflow. Each function
// runs in the browser, so it stands on its own, and answers with what is wrong (an empty list is good).
module.exports = {
  // WCAG contrast of every visible text (4.5:1) and of the icons that carry meaning (3:1), against what is really behind them.
  contrast() {
    const parse = c => { const n = (c.match(/[\d.]+/g) || []).map(Number); return c.startsWith('color(') ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : [n[0], n[1], n[2], n[3] ?? 1]; };
    const over = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
    const lum = c => { const [r, g, b] = c.slice(0, 3).map(v => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
    const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const behind = node => { const stack = []; for (let n = node; n; n = n.parentElement) { const c = parse(getComputedStyle(n).backgroundColor); if (c[3]) stack.push(c); if (c[3] === 1) break; } return stack.reverse().reduce((under, c) => over(c, under), [255, 255, 255, 1]); };
    const shown = n => n.checkVisibility({opacityProperty: true, visibilityProperty: true}) && !n.closest('.sr-only, :disabled, option') && n.getClientRects().length;
    const name = n => n.tagName.toLowerCase() + '.' + String(n.className.baseVal ?? n.className).trim().replace(/\s+/g, '.') + ' "' + (n.textContent || '').trim().slice(0, 30) + '"';
    const out = {text: [99], icon: [99], bad: []};
    const note = (kind, least, colour, node, back) => {
      let see = 1; for (let n = node; n; n = n.parentElement) see *= Number(getComputedStyle(n).opacity);
      const c = parse(colour), r = Math.round(100 * ratio(over([c[0], c[1], c[2], c[3] * see], back), back)) / 100;
      if (r < out[kind][0]) out[kind] = [r, name(node)];
      if (r < least) out.bad.push(r + ' ' + name(node));
    };
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      const node = walk.currentNode.parentElement;
      if (!walk.currentNode.data.trim() || /^(SCRIPT|STYLE)$/.test(node.tagName) || !shown(node)) continue;
      note('text', 4.5, getComputedStyle(node).color, node, behind(node));
    }
    for (const n of document.querySelectorAll('.dot, .sw, .bars i:not(.x), .hours i:not(.zero)')) if (shown(n)) {   // on the phone a switch is its ::before, inside a larger touch area
      const own = getComputedStyle(n).backgroundColor;
      note('icon', 3, parse(own)[3] ? own : getComputedStyle(n, '::before').backgroundColor, n, behind(n.parentElement));
    }
    for (const n of document.querySelectorAll('svg.i')) if (shown(n)) note('icon', 3, getComputedStyle(n).color, n, behind(n));
    for (const n of document.querySelectorAll('input:not([type="checkbox"]), select, button:not(.sw, .r, .icon-btn, .seg button, .primary), .button:not(.primary), .seg')) if (shown(n)) note('icon', 3, getComputedStyle(n).borderTopColor, n, behind(n.parentElement));
    return out;
  },
  small() {
    return [...document.querySelectorAll('body *')].filter(n => n.checkVisibility() && [...n.childNodes].some(k => k.nodeType === 3 && k.data.trim()) && parseFloat(getComputedStyle(n).fontSize) < 12)
      .map(n => n.className + ' ' + getComputedStyle(n).fontSize);
  },
  // Links inside a sentence are exempt, as in WCAG 2.5.8; a checkbox counts with its label.
  targets() {
    const top = document.querySelector('dialog[open]') || document.body;
    return [...top.querySelectorAll('button, select, input, summary, a[href], label.check')].filter(n => n.checkVisibility() && !n.disabled && !n.closest('[hidden]') &&
      !(n.tagName === 'A' && getComputedStyle(n).display === 'inline') && !(n.type === 'checkbox' && n.closest('label')))
      .map(n => [n, n.getBoundingClientRect()]).filter(([, r]) => r.width && (r.height < 43.5 || r.width < 43.5))
      .map(([n, r]) => n.tagName + '.' + n.className + ' "' + n.textContent.trim().slice(0, 24) + '" ' + Math.round(r.width) + 'x' + Math.round(r.height));
  },
  overflow() {
    const wide = document.documentElement.clientWidth;
    const out = document.documentElement.scrollWidth > wide ? ['the page is ' + document.documentElement.scrollWidth + ' wide, because of ' + [...document.querySelectorAll('body *')].filter(n => n.getBoundingClientRect().right > wide + 1 && n.checkVisibility()).slice(0, 3).map(n => n.tagName + '#' + n.id + '.' + (n.className.baseVal ?? n.className)).join(', ')] : [];
    for (const n of document.querySelectorAll('header *, main *')) {
      const r = n.getBoundingClientRect();
      if (r.width && r.right > wide + 1 && n.checkVisibility() && !n.closest('.tabs, .sc, pre')) out.push(n.tagName + '.' + n.className + ' "' + n.textContent.trim().slice(0, 24) + '" to ' + Math.round(r.right));
    }
    return out.slice(0, 8);
  },
};
