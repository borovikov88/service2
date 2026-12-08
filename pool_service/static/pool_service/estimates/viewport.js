// Keep the comparison at the same visible row, even when quote layouts differ.
export function capturePosition(root) {
 const win = root.ownerDocument.defaultView;
 const rows = [...root.querySelectorAll('[data-order-row]')].map(el => ({
  id: el.dataset.orderRow, top: el.getBoundingClientRect().top,
  bottom: el.getBoundingClientRect().bottom,
 })).filter(row => row.bottom > 0 && row.top < win.innerHeight);
 const tables = [...root.querySelectorAll('[data-view-table]')].map(el => ({
  id: el.dataset.viewTable, top: el.getBoundingClientRect().top,
  bottom: el.getBoundingClientRect().bottom,
 })).filter(table => table.bottom > 0 && table.top < win.innerHeight);
 return {x: win.scrollX, y: win.scrollY, rows, tables};
}

export function restorePosition(root, position, anchor = true) {
 const win = root.ownerDocument.defaultView;
 let top = position.y;
 if (anchor) {
  const rows = [...root.querySelectorAll('[data-order-row]')];
  const tables = [...root.querySelectorAll('[data-view-table]')];
  const match = position.rows.map(row => ({saved: row, el: rows.find(el => el.dataset.orderRow === row.id)})).find(item => item.el)
   || position.tables.map(table => ({saved: table, el: tables.find(el => el.dataset.viewTable === table.id)})).find(item => item.el);
  if (match) top = win.scrollY + match.el.getBoundingClientRect().top - match.saved.top;
 }
 win.scrollTo({left: position.x, top, behavior: 'instant'});
}

export function installQuickVariants(root) {
 const win = root.ownerDocument.defaultView;
 const original = root.querySelector('#pe-variants');
 const quick = root.querySelector('#pe-quick-variants');
 const update = () => {
  const bounds = original.getBoundingClientRect();
  quick.hidden = !original.children.length || bounds.bottom > 0 || root.getBoundingClientRect().bottom < 0;
 };
 win.addEventListener('scroll', update, {passive: true});
 win.addEventListener('resize', update, {passive: true});
 root.addEventListener('pointerdown', event => {
  if (!event.target.closest('[data-field]')) return;
  const position = capturePosition(root);
  // Selecting the exact input value must not centre its row in the viewport.
  win.requestAnimationFrame(() => restorePosition(root, position, false));
 }, true);
 return {refresh: update};
}
