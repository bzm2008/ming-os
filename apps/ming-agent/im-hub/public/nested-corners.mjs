// Distances are between outer edges, so a parent's stroke is counted once.
export function nestedRadius(outer, distance, standalone, shortSide) {
  let radius;
  if (distance <= .5 * outer) radius = outer - distance;
  else if (distance <= 1.25 * outer) radius = .5 * outer;
  else if (distance < 2 * outer) {
    const progress = (distance - 1.25 * outer) / (.75 * outer);
    radius = .5 * outer + (standalone - .5 * outer) * progress;
  } else radius = standalone;
  return Math.max(0, Math.min(radius, shortSide / 2));
}

const corners = [
  ['border-top-left-radius', 'top', 'left'],
  ['border-top-right-radius', 'top', 'right'],
  ['border-bottom-right-radius', 'bottom', 'right'],
  ['border-bottom-left-radius', 'bottom', 'left'],
];

export function matchNestedCorners(root, scopes) {
  const applied = new Set();
  const observed = new Set();
  let frame;
  const schedule = () => { frame ??= requestAnimationFrame(update); };
  const settled = event => { if (event.target.matches(scopes)) schedule(); };
  const resize = new ResizeObserver(schedule);
  const mutations = new MutationObserver(records => {
    if (records.some(record => record.type === 'attributes' ||
        [...record.addedNodes, ...record.removedNodes].some(node => node.nodeType === 1))) schedule();
  });

  function update() {
    frame = undefined;
    // Temporarily disable our overrides to read the actual responsive CSS baseline.
    root.setAttribute('data-ming-corners-measuring', '');
    const parents = [...root.querySelectorAll(scopes)];
    const candidates = new Set(parents.flatMap(parent =>
      [...parent.querySelectorAll('button, input, textarea, select, summary, label, img, video, pre, [class]')]));
    const active = new Set([...parents, ...candidates]);
    for (const element of observed) if (!active.has(element)) { resize.unobserve(element); observed.delete(element); }
    for (const element of active) if (!observed.has(element)) { resize.observe(element); observed.add(element); }
    const changes = [];
    const matchedParents = new Map();
    for (const child of candidates) {
      if (!child.getClientRects().length || child.closest('[data-nested-corners="preserve"]')) continue;
      const style = getComputedStyle(child);
      const box = child.getBoundingClientRect();
      if (!box.width || !box.height || style.transform !== 'none') continue;
      const radii = corners.map(([name]) => style.getPropertyValue(name));
      // Circular controls and independent pills retain their own shape.
      if (radii.some(radius => radius.includes('%') || radius.trim().split(/\s+/).length !== 1) ||
          radii.every(radius => parseFloat(radius) >= Math.min(box.width, box.height) / 2)) continue;
      let parent = child.parentElement;
      while (parent && parent !== root && !parent.matches(scopes)) parent = parent.parentElement;
      if (!parent?.matches(scopes) || !parent.contains(child)) continue;
      const outer = getComputedStyle(parent);
      const parentBox = parent.getBoundingClientRect();
      if (outer.transform !== 'none') continue;
      const gaps = {top: box.top - parentBox.top, right: parentBox.right - box.right,
        bottom: parentBox.bottom - box.bottom, left: box.left - parentBox.left};
      for (let index = 0; index < corners.length; index++) {
        const [name, vertical, horizontal] = corners[index];
        const x = gaps[horizontal], y = gaps[vertical];
        // Subpixel layout rounding is allowed, while unequal insets stay independent.
        if (x < 0 || y < 0 || Math.abs(x - y) > .125) continue;
        const radius = outer.getPropertyValue(name);
        if (radius.includes('%') || radius.trim().split(/\s+/).length !== 1) continue;
        const R = matchedParents.get(parent)?.get(index) ??
          Math.min(parseFloat(radius), parentBox.width / 2, parentBox.height / 2);
        const B = parseFloat(radii[index]);
        if (!(R > 0) || !Number.isFinite(B)) continue;
        const r = nestedRadius(R, (x + y) / 2, B, Math.min(box.width, box.height));
        if ((x + y) / 2 < 2 * R) {
          changes.push([child, index, r]);
          if (!matchedParents.has(child)) matchedParents.set(child, new Map());
          matchedParents.get(child).set(index, r);
        }
      }
    }
    for (const element of applied) {
      for (let index = 0; index < 4; index++) element.removeAttribute('data-ming-radius-' + index);
    }
    applied.clear();
    root.removeAttribute('data-ming-corners-measuring');
    for (const [child, index, radius] of changes) {
      applied.add(child);
      child.style.setProperty('--ming-radius-' + index, radius + 'px');
      child.setAttribute('data-ming-radius-' + index, '');
    }
  }
  mutations.observe(root, {subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'hidden', 'open']});
  root.addEventListener('transitionend', settled);
  root.addEventListener('animationend', settled);
  schedule();
  return () => {
    resize.disconnect();
    mutations.disconnect();
    root.removeEventListener('transitionend', settled);
    root.removeEventListener('animationend', settled);
    if (frame !== undefined) cancelAnimationFrame(frame);
    for (const element of applied) {
      for (let index = 0; index < 4; index++) {
        element.removeAttribute('data-ming-radius-' + index);
        element.style.removeProperty('--ming-radius-' + index);
      }
    }
  };
}
