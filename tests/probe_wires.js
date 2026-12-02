(() => {
  const svg = document.querySelector('#ppWires');
  const nodes = document.querySelector('#ppNodes');
  const p = svg && svg.querySelector('path');
  if (!svg) return {err: 'no svg'};
  const cs = getComputedStyle(svg);
  const ps = p ? getComputedStyle(p) : null;
  return {
    svg: svg.getBoundingClientRect().toJSON(),
    attrs: [svg.getAttribute('width'), svg.getAttribute('height')],
    css: {pos: cs.position, disp: cs.display, w: cs.width, h: cs.height,
          z: cs.zIndex, vis: cs.visibility, op: cs.opacity, of: cs.overflow},
    nodes: nodes.getBoundingClientRect().toJSON(),
    nodesBg: getComputedStyle(nodes).backgroundColor,
    nodesZ: getComputedStyle(nodes).zIndex,
    paths: svg.querySelectorAll('path').length,
    pathRect: p ? p.getBoundingClientRect().toJSON() : null,
    stroke: ps ? [ps.stroke, ps.strokeWidth, ps.opacity] : null,
  };
})()
