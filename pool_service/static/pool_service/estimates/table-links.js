import {groups, groupFor} from './layout.js?v=7';
import {addRow, isWork, setExcluded} from './state.js?v=19';

const views = new Set(groups.flatMap(stage => stage.blocks.map(([id]) => id)));
export const DEFAULT_TABLE_LINKS = Object.freeze(Object.fromEntries([...views].map(id =>
  [id, ['bowl_work', 'bowl_materials', 'installation_work', 'extra_work'].includes(id)])));
const editable = new Set(['name', 'unit', 'brand', 'model', 'kind', 'quantity', 'price', 'excluded', 'reason',
  'existing', 'basis', 'auto_quantity', 'specs', 'catalog', 'selection_locked', 'unit_price_manual',
  'quantity_stale', 'quantity_edited', 'filter_parent', 'heating_parent', 'heating_type', 'heating_unbound',
  'work_code', 'finish_type', 'handling_mode', 'handling_mass', 'level_status', 'level_evidence', 'level_managed',
  'construction_price', 'construction_price_suspended', 'pvc_price_suspended', 'consumables_price_suspended',
  'electrical_managed', 'electrical_price_suspended', 'material_price_suspended', 'media_sand_mass_fallback']);
const productFields = ['name', 'unit', 'brand', 'model', 'kind', 'price', 'specs', 'catalog',
  'unit_price_manual', 'construction_price', 'construction_price_suspended', 'pvc_price_suspended',
  'consumables_price_suspended', 'electrical_price_suspended', 'material_price_suspended',
  'level_status', 'level_evidence', 'heating_type', 'media_sand_mass_fallback'];
const numeric = new Set(['quantity', 'price', 'flow', 'head', 'filter_flow', 'backwash_flow', 'handling_mass', 'retail', 'markup', 'divisor']);
function numericText(value) {
  if (value === null || value === undefined || value === '') return '?';
  if (!['string', 'number'].includes(typeof value)) return undefined;
  const match = /^([+-]?)(\d+)(?:\.(\d*))?$/.exec(String(value).replace(',', '.'));
  if (!match) return undefined;
  const integer = match[2].replace(/^0+(?=\d)/, ''), fraction = (match[3] || '').replace(/0+$/, '');
  return (match[1] === '-' && (integer !== '0' || fraction) ? '-' : '') + integer + (fraction ? '.' + fraction : '');
}
function same(a, b, field) {
  if (numeric.has(field)) {
    const first = numericText(a), second = numericText(b);
    if (first !== undefined && second !== undefined) return first === second;
  }
  return JSON.stringify(a) === JSON.stringify(b);
}
function changed(before, after, field) {
  if (same(before, after, field)) return false;
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  if (object(before) && object(after)) return [...new Set([...Object.keys(before), ...Object.keys(after)])]
    .some(key => changed(before[key], after[key], key));
  return true;
}
const clone = value => value === undefined ? undefined : structuredClone(value);

function validView(viewId) {
  if (!views.has(viewId)) throw Error('Неизвестная таблица сметы.');
}
export function tableLinked(snapshot, viewId) {
  validView(viewId);
  return typeof snapshot.table_links?.[viewId] === 'boolean' ? snapshot.table_links[viewId] : DEFAULT_TABLE_LINKS[viewId];
}
export function setTableLinked(snapshot, viewId, linked) {
  validView(viewId);
  if (typeof linked !== 'boolean') throw Error('Укажите состояние связи КП.');
  snapshot.table_links ??= {};
  snapshot.table_links[viewId] = linked;
  return snapshot;
}
function sourceAt(snapshot, variant, blockId, rowId, override) {
  const block = snapshot.variants[variant]?.blocks.find(b => b.id === blockId);
  const row = override || block?.rows.find(r => r.id === rowId);
  if (!block || !row) throw Error('Позиция не найдена в выбранном КП.');
  return {block, row, viewId: groupFor(block, row)};
}
function targetsFor(snapshot, variantKey, blockId, source) {
  const viewId = groupFor({id: blockId}, source);
  if (!tableLinked(snapshot, viewId)) return [];
  return Object.entries(snapshot.variants).filter(([key]) => key !== variantKey).map(([variant, value]) => {
    const candidates = value.blocks.flatMap(block => block.rows.filter(row => groupFor(block, row) === viewId)
      .map(row => ({block, row})));
    let matches;
    if (source.embedded_role) {
      matches = candidates.filter(({row}) => row.embedded_role === source.embedded_role &&
        (row.embedded_profile || '') === (value.embedded_profile || ''));
    } else {
      const exact = candidates.find(({row}) => row.id === source.id);
      matches = exact ? [exact] : isWork(source) && source.work_code ? candidates.filter(({row}) =>
        isWork(row) && row.work_code === source.work_code && (row.finish_type || '') === (source.finish_type || '')) : [];
    }
    if (matches.length > 1) {
      const exact = matches.find(({row}) => row.id === source.id);
      if (exact) matches = [exact];
      else throw Error('В одном из КП несколько подходящих позиций. Уточните связь строк.');
    }
    const target = matches[0];
    const block = target?.block || value.blocks.find(b => b.id === blockId);
    if (!block) throw Error('В одном из КП нет подходящего блока для связанной строки.');
    return {variant, blockId: block.id, block, row: target?.row || null, viewId};
  });
}
export function linkedRowTargets(snapshot, sourceVariant, blockId, rowId) {
  const {row} = sourceAt(snapshot, sourceVariant, blockId, rowId);
  return targetsFor(snapshot, sourceVariant, blockId, row);
}
function patchObject(target, before, after) {
  if (same(before, after)) return clone(target);
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  if (!object(before) || !object(after)) return clone(after);
  const result = object(target) ? clone(target) : {};
  for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) {
    if (same(before[key], after[key], key)) continue;
    if (!(key in after)) delete result[key];
    else result[key] = patchObject(result[key], before[key], after[key]);
  }
  return result;
}
function manualCopy(row, variant) {
  const result = {id: row.id};
  for (const key of editable) if (key in row) result[key] = clone(row[key]);
  if (row.embedded_role) {
    result.embedded_role = row.embedded_role;
    result.embedded_profile = variant.embedded_profile || '';
  }
  result.auto_quantity = false;
  result.selection_locked = true;
  result.unit_price_manual = true;
  if (result.catalog) result.catalog.selection = 'manual';
  return result;
}
function applyDelta(target, before, after) {
  const newProduct = after.catalog?.id && after.catalog.id !== before.catalog?.id;
  for (const key of editable) {
    if (same(before[key], after[key], key)) continue;
    if (key === 'catalog' && before.catalog?.id === after.catalog?.id && target.catalog?.id !== after.catalog?.id) {
      // Editing quantity marks a source selection manual; its product facts and
      // frozen price do not belong to another quote's different catalogue SKU.
      if (target.catalog && before.catalog?.selection !== after.catalog?.selection) target.catalog.selection = after.catalog?.selection;
      continue;
    }
    if (!(key in after)) delete target[key];
    else target[key] = patchObject(target[key], before[key], after[key]);
  }
  if (newProduct) for (const key of productFields) {
    if (key in after) target[key] = clone(after[key]);
    else delete target[key];
  }
}

// The source is already changed. Return an isolated candidate: failure while
// adding a missing counterpart never partially mutates the other quotes.
export function applyLinkedRowChange(snapshot, variant, blockId, before, after) {
  sourceAt(snapshot, variant, blockId, before.id, before);
  if (before.id !== after.id) throw Error('Идентификатор позиции не меняется при редактировании.');
  if (![...editable].some(key => changed(before[key], after[key], key))) return snapshot;
  const targets = targetsFor(snapshot, variant, blockId, before);
  const result = structuredClone(snapshot);
  for (const target of targets) {
    if (target.row) {
      const row = result.variants[target.variant].blocks.find(b => b.id === target.blockId).rows.find(r => r.id === target.row.id);
      applyDelta(row, before, after);
    } else {
      const variantValue = result.variants[target.variant];
      if (variantValue.blocks.some(b => b.rows.some(r => r.id === after.id))) throw Error('Идентификатор позиции уже используется в другой таблице КП.');
      const block = variantValue.blocks.find(b => b.id === target.blockId);
      if (block.rows.length >= 100) throw Error('В одном из КП нет места для связанной строки (максимум 100).');
      block.rows.push(manualCopy(after, variantValue));
    }
  }
  return result;
}
export function applyLinkedAdd(snapshot, variant, blockId, row) {
  const source = sourceAt(snapshot, variant, blockId, row.id, row);
  const keys = tableLinked(snapshot, source.viewId) ? Object.keys(snapshot.variants) : [variant];
  let result = snapshot;
  for (const key of keys) {
    const addition = key === variant ? row : manualCopy(row, result.variants[key]);
    result = addRow(result, key, blockId, addition);
  }
  return result;
}
export function applyLinkedRowExcluded(snapshot, variant, blockId, rowId, excluded) {
  const targets = linkedRowTargets(snapshot, variant, blockId, rowId);
  const result = structuredClone(snapshot);
  setExcluded(result, variant, blockId, rowId, excluded);
  // Absence already excludes a purchase; a scope toggle does not recreate a
  // deleted row. An explicit row edit/add is the action that creates it.
  for (const target of targets) if (target.row) setExcluded(result, target.variant, target.blockId, target.row.id, excluded);
  return result;
}
export function applyLinkedTableExcluded(snapshot, variant, viewId, excluded) {
  validView(viewId);
  if (!snapshot.variants[variant]) throw Error('Выберите смету.');
  const result = structuredClone(snapshot), reason = 'Исключено вместе с таблицей ' + viewId;
  for (const [key, value] of Object.entries(result.variants)) {
    if (key !== variant && !tableLinked(snapshot, viewId)) continue;
    for (const block of value.blocks) for (const row of block.rows) {
      if (groupFor(block, row) !== viewId) continue;
      if (excluded && !block.excluded && !row.excluded) {
        setExcluded(result, key, block.id, row.id, true);
        row.reason = reason;
      } else if (!excluded && row.excluded && row.reason === reason) setExcluded(result, key, block.id, row.id, false);
    }
  }
  return result;
}
