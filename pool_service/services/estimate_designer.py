"""Portable, geometry-only takeoff from the local pool designer."""
from decimal import Decimal, ROUND_CEILING

FORMAT = 'aqualine.pool-takeoff/1'
EDITABLE_FORMAT = 'aqualine.pool-takeoff/2'
LINER_FORMAT = 'aqualine.pool-takeoff/3'
EDITABLE_FORMATS = (EDITABLE_FORMAT, LINER_FORMAT)
LINER_BASES = ('liner_cut_area', 'liner_grip_area', 'liner_strip_length')
ROLE = {'skimmer': 'skimmer', 'wallReturn': 'inlet', 'drain': 'drain'}
LABELS = {'floorReturn': 'Донная форсунка возврата', 'suction': 'Сакшн (стеновой водозабор)', 'ladder': 'Навесная лестница'}
COMPONENTS = ('slab_concrete', 'wall_concrete', 'step_web', 'fill', 'stairs', 'pit', 'gutter_concrete', 'room_concrete')


def normalize(raw):
    from .pool_estimates import EstimateInputError, number, string

    def fail():
        raise EstimateInputError('Проверьте ведомость конструктора. Ожидается файл .takeoff.json.')

    if not isinstance(raw, dict) or raw.get('format') not in (FORMAT, *EDITABLE_FORMATS):
        fail()
    editable = raw['format'] in EDITABLE_FORMATS
    if raw.get('pool_type') not in ('overflow', 'skimmer') or raw.get('finish') not in ('film', 'tile', 'mosaic'):
        fail()

    def values(group, bounds):
        obj = raw.get(group)
        if not isinstance(obj, dict):
            fail()
        return {key: format(number(obj.get(key), 'Ведомость · '+key, minimum=lo, maximum=hi, places=7), 'f')
                for key, lo, hi in bounds}

    dims = values('dimensions', [('length', '.1', '1000'), ('width', '.1', '1000'), ('depth_min', '.0001', '100'),
                                 ('depth_max', '.0001', '100'), ('wall', '.001', '10'), ('slab', '.001', '10'),
                                 ('freeboard', '0', '10')])
    geom = values('geometry', [(k, '.0000001', '1000000000') for k in ('volume', 'surface', 'perimeter', 'finish_area', 'floor_area', 'side_area', 'concrete_total')]
                  + [(k, '0', '1000000000') for k in (*COMPONENTS, 'gutter_length', 'gutter_area')])
    hyd = values('hydraulics', [('hours', '.0000001', '1000000000'), ('flow', '.0000001', '1000000000'),
                                ('jet_flow', '3.5', '4'), ('skimmer_flow', '7', '8')])
    hyd['mode'] = raw['hydraulics'].get('mode')
    if hyd['mode'] not in ('specified', 'turnover'):
        fail()
    g = {k: Decimal(v) for k, v in geom.items()}
    flow, hours = Decimal(hyd['flow']), Decimal(hyd['hours'])
    precision = Decimal('.0000001')
    if abs(flow * hours - g['volume']) > precision * (1 + flow + hours):
        fail()
    if (Decimal(dims['depth_min']) > Decimal(dims['depth_max'])
            or abs(sum(g[k] for k in COMPONENTS)-g['concrete_total']) > Decimal('.00001')
            or abs(g['side_area'] + g['floor_area'] - g['finish_area']) > Decimal('.00001')):
        fail()
    fixtures = raw.get('fittings')
    if not isinstance(fixtures, list) or len(fixtures) > 18:
        fail()
    items, seen = [], set()
    kinds = set(ROLE) | set(LABELS)
    if editable:
        kinds.add('light')
    for f in fixtures:
        if not isinstance(f, dict) or f.get('kind') not in kinds:
            fail()
        kind, qty, steps = f['kind'], f.get('quantity'), f.get('steps')
        if type(qty) is not int or not 1 <= qty <= 1500:
            fail()
        item = {'kind': kind, 'quantity': qty}
        if kind == 'ladder':
            if type(steps) is not int or not 1 <= steps <= 12:
                fail()
            item['steps'] = steps
        elif steps is not None:
            fail()
        if (kind, steps) in seen:
            fail()
        seen.add((kind, steps))
        items.append(item)
    counts = {f['kind']: f['quantity'] for f in items}
    floor, wall, skim = (counts.get(k, 0) for k in ('floorReturn', 'wallReturn', 'skimmer'))
    if (raw['pool_type'] == 'overflow' and skim
            or not editable and (raw['pool_type'] == 'overflow' and (wall or floor % 2)
                                 or raw['pool_type'] == 'skimmer' and (floor or wall != 2 * skim))):
        fail()
    ht = raw.get('hatch')
    if ht is not None:
        if not isinstance(ht, dict) or type(ht.get('quantity')) is not int or ht['quantity'] != 1:
            fail()
        ht = {'quantity': 1, **values('hatch', [('length', '.001', '10'), ('width', '.001', '10')])}
    extra = {}
    if editable:
        extra['client'] = string(raw.get('client', ''), 'Клиент конструктора', 255)
        sump = raw.get('sump')
        if sump is not None:
            sump = values('sump', [(k, '.0000001', '10000') for k in ('length', 'width', 'depth', 'wall', 'slab', 'concrete')]
                          + [(k, '0', '10000') for k in ('along', 'across')])
            if Decimal(sump['concrete']) > g['room_concrete'] + precision:
                fail()
        extra['sump'] = sump
    if raw['format'] == LINER_FORMAT:
        cut = raw.get('liner')
        if raw['finish'] == 'film':
            extra['liner'] = normalized_liner(cut, g)
        elif cut is not None:
            fail()
    return {'format': raw['format'], **extra, 'title': string(raw.get('title'), 'Проект конструктора', 100, required=True),
            'pool_type': raw['pool_type'], 'finish': raw['finish'], 'dimensions': dims, 'geometry': geom,
            'hydraulics': hyd, 'fittings': items, 'hatch': ht}


def normalized_liner(cut, geometry):
    from .pool_estimates import EstimateInputError, number

    def fail():
        raise EstimateInputError('Проверьте раскрой плёнки и метраж профилей ПВХ в ведомости конструктора.')

    def measured(group, key):
        return number(group.get(key), 'Раскрой · '+key, minimum='0', maximum='1000000000', places=7)

    if not isinstance(cut, dict) or cut.get('direction') not in ('horizontal', 'vertical'):
        fail()
    result = {'direction': cut['direction']}
    tol = Decimal('.00001')
    for layer in ('base', 'grip'):
        raw = cut.get(layer)
        if not isinstance(raw, dict):
            fail()
        stock = {k: measured(raw, k) for k in ('width', 'roll_length', 'linear', 'area', 'net')}
        rolls = raw.get('rolls')
        if (type(rolls) is not int or rolls < 0 or stock['width'] not in map(Decimal, ('1.65', '1.8', '2.05'))
                or not Decimal(1) <= stock['roll_length'] <= 1000 or stock['linear'] > rolls * stock['roll_length'] + tol
                or bool(rolls) != bool(stock['linear']) or abs(stock['area'] - stock['width'] * stock['linear']) > tol
                or stock['area'] + tol < stock['net'] or (layer == 'base' and abs(stock['net'] - geometry['finish_area']) > tol)
                or (layer == 'grip' and stock['net'] > geometry['floor_area'] + tol)):
            fail()
        result[layer] = {k: format(v, 'f') for k, v in stock.items()}
        result[layer]['rolls'] = rolls
    raw = cut.get('angle')
    if not isinstance(raw, dict):
        fail()
    angle = {k: measured(raw, k) for k in ('rim', 'stair', 'levels', 'vertical', 'total')}
    sticks = raw.get('sticks')
    if (abs(angle['rim'] - geometry['perimeter']) > tol
            or abs(sum(angle[k] for k in ('rim', 'stair', 'levels', 'vertical')) - angle['total']) > tol
            or type(sticks) is not int or sticks != (angle['total']/2).to_integral_value(rounding=ROUND_CEILING)):
        fail()
    result['angle'] = {k: format(v, 'f') for k, v in angle.items()}
    result['angle']['sticks'] = sticks
    if 'strip_length' in cut:
        result['strip_length'] = format(measured(cut, 'strip_length'), 'f')
    return result


def parameters(takeoff):
    d, h = takeoff['dimensions'], takeoff['hydraulics']
    lighting = {}
    if takeoff['format'] in EDITABLE_FORMATS:
        count = next((f['quantity'] for f in takeoff['fittings'] if f['kind'] == 'light'), 0)
        lighting = {'lighting': 'yes' if count else 'no', 'light_count': str(count) if count else None}
    return {**lighting, 'length': d['length'], 'width': d['width'], 'depth_start': d['depth_min'], 'depth_end': d['depth_max'],
            'freeboard': d['freeboard'], 'bowl_height': str(Decimal(d['depth_max'])+Decimal(d['freeboard'])),
            'wall_thickness': d['wall'], 'slab_thickness': d['slab'], 'turnover_hours': h['hours'],
            'skimmer_flow': h['skimmer_flow'], 'inlet_flow': h['jet_flow']}


def metrics(takeoff):
    g = takeoff['geometry']
    area = Decimal(g['finish_area'])
    cut = takeoff.get('liner')
    liner = {}
    if cut:
        liner.update(liner_cut_area=cut['base']['area'], liner_grip_area=cut['grip']['area'])
        if 'strip_length' in cut:
            liner['liner_strip_length'] = cut['strip_length']
    return {**g, **liner, 'required_flow': takeoff['hydraulics']['flow'],
            'finish_net': str(area.to_integral_value(rounding=ROUND_CEILING)),
            'finish_stock': str((area * Decimal('1.15')).to_integral_value(rounding=ROUND_CEILING))}


def role_counts(takeoff):
    result = dict.fromkeys(('inlet', 'skimmer', 'drain', 'vacuum'), '0')
    for f in takeoff['fittings']:
        if f['kind'] in ROLE:
            result[ROLE[f['kind']]] = str(f['quantity'])
    result['embedded_work'] = str(sum(f['quantity'] for f in takeoff['fittings'] if f['kind'] not in ('ladder', 'light')))
    return result


def add_rows(snapshot):
    from .pool_estimates import make_row

    data = snapshot['inputs'].get('designer_takeoff')
    if not data:
        return
    for variant in snapshot['variants'].values():
        block = next(b for b in variant['blocks'] if b['id'] == 'embedded')
        for f in data['fittings']:
            kind = f['kind']
            if kind in ROLE or kind == 'light':
                continue
            key, label = 'designer_'+kind, LABELS[kind]
            if kind == 'ladder':
                key += '_'+str(f['steps'])
                label += ' · ступеней '+str(f['steps'])
            block['rows'].append(make_row(key, label, 'шт.', str(f['quantity'])))
        if data['hatch']:
            h = data['hatch']
            dims = ' × '.join(format((Decimal(h[k])*1000).normalize(), 'f') for k in ('length', 'width'))
            block['rows'].append(make_row('designer_hatch', 'Люк техпомещения '+dims+' мм', 'шт.', '1'))
