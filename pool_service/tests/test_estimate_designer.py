from copy import deepcopy
from decimal import Decimal
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from pool_service.models import Organization, OrganizationAccess
from pool_service.services import estimate_designer, estimate_embedded, pool_estimates
from pool_service.services.estimate_catalog import CatalogUnavailable
from .test_pool_estimates import INPUTS


def takeoff(pool_type='overflow'):
    fixtures = ([{'kind': 'floorReturn', 'quantity': 4}] if pool_type == 'overflow' else
                [{'kind': 'skimmer', 'quantity': 2}, {'kind': 'wallReturn', 'quantity': 4}])
    return {'format': estimate_designer.FORMAT, 'title': 'Тестовый проект', 'finish': 'film', 'pool_type': pool_type,
            'dimensions': dict(length=6, width=4, depth_min=.5, depth_max=2, wall=.2, slab=.2, freeboard=0),
            'geometry': dict(volume=22.5, surface=15, perimeter=18, floor_area=16, side_area=23, finish_area=39,
                             slab_concrete=3, wall_concrete=4, step_web=.2, fill=.8, stairs=0, pit=0,
                             gutter_concrete=1, room_concrete=2, concrete_total=11, gutter_length=19, gutter_area=5),
            'hydraulics': dict(mode='specified', flow=15, hours=1.5, jet_flow=3.5, skimmer_flow=7),
            'fittings': [*fixtures, {'kind': 'suction', 'quantity': 1}, {'kind': 'ladder', 'steps': 3, 'quantity': 1},
                         {'kind': 'ladder', 'steps': 5, 'quantity': 2}],
            'hatch': dict(quantity=1, length=.7, width=.8)}


def rows(snap, tier='economy'):
    return [r for b in snap['variants'][tier]['blocks'] if b['id'] == 'embedded' for r in b['rows'] if not r['excluded']]


def liner_takeoff():
    return {**takeoff(), 'format': estimate_designer.LINER_FORMAT, 'liner': {
        'direction': 'vertical',
        'base': dict(width='1.8', roll_length=25, rolls=2, linear='27.456', area='49.4208', net=39),
        'grip': dict(width='1.65', roll_length=25, rolls=1, linear='1.752', area='2.8908', net='1.8125'),
        'angle': dict(rim=18, stair='4.25', levels=2, vertical='.5', total='24.75', sticks=13),
    }}


class DesignerModelTests(SimpleTestCase):
    def test_exact_metrics_and_imported_rows_survive_normal_actions(self):
        for kind in ('overflow', 'skimmer'):
            with self.subTest(kind=kind):
                source = takeoff(kind)
                s = pool_estimates.generate({**INPUTS, 'designer_takeoff': source, 'tech_plaster': 'walls_floor'})
                s = pool_estimates.recalculate(s, {**INPUTS, 'length': '70', 'tech_plaster': 'walls_floor'})
                s = estimate_embedded.change_profile(s, 'economy', 'steel304')
                for k, expected in {'volume':22.5, 'surface':15, 'perimeter':18, 'finish_area':39,
                                    'required_flow':15, 'concrete_total':11, 'tech_plaster_area':39}.items():
                    self.assertEqual(Decimal(s['geometry'][k]), expected)
                for tier in s['variants']:
                    active = rows(s, tier)
                    self.assertEqual(sum(Decimal(r['quantity']) for r in active if r['kind']=='inlet'), 4 if kind=='skimmer' else 0)
                    self.assertEqual(sum(Decimal(r['quantity']) for r in active if r['kind']=='skimmer'), 2 if kind=='skimmer' else 0)
                    self.assertFalse(any(r['kind'] in ('vacuum','drain','level_inlet') for r in active))
                    self.assertEqual(sum(Decimal(r['quantity']) for r in active if r['id']=='designer_floorReturn'), 4 if kind=='overflow' else 0)
                    self.assertEqual(sum(r['id']=='designer_suction' for r in active), 1)
                    self.assertEqual(sum(r['id']=='designer_hatch' for r in active), 1)
                    self.assertCountEqual([(r['id'],Decimal(r['quantity'])) for r in active if r['id'].startswith('designer_ladder')],
                                          [('designer_ladder_3',1),('designer_ladder_5',2)])

    def test_editable_takeoff_keeps_measured_lights_and_mixed_returns(self):
        for count in (0, 3):
            with self.subTest(lights=count):
                source = takeoff()
                source.update(format=estimate_designer.EDITABLE_FORMAT, client='Тест', sump=dict(
                    length=.5, width=.5, depth=.5, wall=.15, slab=.15, along=0, across=.1, concrete=.291))
                source['fittings'] = [{'kind': 'floorReturn', 'quantity': 2}, {'kind': 'wallReturn', 'quantity': 1}]
                if count:
                    source['fittings'].append({'kind': 'light', 'quantity': count})
                original = pool_estimates.generate({**INPUTS, 'designer_takeoff': source})
                updated = pool_estimates.recalculate(original, {**INPUTS, 'lighting': 'yes', 'light_count': '88'})
                for snapshot in (original, updated):
                    self.assertEqual(snapshot['inputs']['light_count'], str(count) if count else None)
                    self.assertEqual(snapshot['inputs']['designer_takeoff']['client'], 'Тест')
                    self.assertEqual(Decimal(snapshot['inputs']['designer_takeoff']['sump']['concrete']), Decimal('.291'))
                    for variant in snapshot['variants'].values():
                        active = [r for b in variant['blocks'] if not b['excluded'] for r in b['rows'] if not r['excluded']]
                        self.assertEqual(sum(Decimal(r['quantity']) for r in active if r['kind']=='pool_light'), count)
                        self.assertEqual(sum(Decimal(r['quantity']) for r in active if r['id']=='designer_floorReturn'), 2)
                        self.assertEqual(sum(Decimal(r['quantity']) for r in active if r['kind']=='inlet'), 1)

    def test_customer_documents_and_compatibility_use_the_imported_model(self):
        from django.template.loader import render_to_string
        from pool_service.services import estimate_compatibility
        data = takeoff('skimmer')
        data['fittings'][0]['quantity'], data['fittings'][1]['quantity'] = 1, 2
        s = pool_estimates.generate({**INPUTS, 'designer_takeoff':data})
        economy = s['variants']['economy']
        pump = next(r for b in economy['blocks'] for r in b['rows'] if r['kind']=='pump')
        pump['specs']['flow'] = '15'
        s = pool_estimates.evaluate(s)
        skimmer = next(r for r in rows(s) if r['kind']=='skimmer')
        for row in (skimmer, next(r for r in rows(s) if r['kind'] == 'inlet')):
            self.assertIn('15 м³/ч', row['compatibility']['message'])
            self.assertFalse(row['compatibility']['can_auto'])
        with self.assertRaises(pool_estimates.EstimateInputError):
            estimate_compatibility.repair(s,'economy','embedded',skimmer['id'])
        for typ, name in [('overflow','переливной'), ('skimmer','скиммерный')]:
            data = takeoff(typ)
            html = render_to_string('pool_service/estimates/document.html', {'estimate':{'title':'Тест'}, 'doc':{'options':{'proposal_number':'1'},'pool':{'designer_takeoff':data}}})
            self.assertIn('Бетонный '+name+' бассейн',html)
            self.assertNotIn('Прямоугольный бетонный',html)

    def test_liner_cut_keeps_both_materials_and_measured_edges_on_recalculation(self):
        data = liner_takeoff()
        legacy = estimate_designer.normalize(data)
        self.assertNotIn('strip_length', legacy['liner'])
        self.assertNotIn('liner_strip_length', estimate_designer.metrics(legacy))
        data['liner']['strip_length'] = '7.1234567'
        snap = pool_estimates.generate({**INPUTS, 'finish':'film', 'designer_takeoff':data})
        for result in (snap, pool_estimates.evaluate(snap), pool_estimates.recalculate(snap, INPUTS)):
            for tier in result['variants'].values():
                rows_by_id = {r['id']:r for b in tier['blocks'] for r in b['rows']}
                for key, quantity in [('finish_material','49.4208'),('finish_grip','2.8908'),
                                      ('finish_geotextile','45'),('finish_work','39'),('liner_corner_2m','13'),
                                      ('finish_fixing_strip','7.1234567')]:
                    self.assertEqual(Decimal(rows_by_id[key]['quantity']), Decimal(quantity))
                self.assertEqual(rows_by_id['finish_fixing_strip']['unit'], 'пог. м')
                self.assertIsNone(rows_by_id['finish_fixing_strip']['price'])
                self.assertIn('24.75', rows_by_id['liner_corner_2m']['construction_quantity_note'])
        from pool_service.services import estimate_catalog
        from .test_estimate_liner import film, stock
        catalog = stock()
        product = catalog['products']['1']
        product['liner'].update(width='1.65', length='25.2', area='41.58')
        selected, _ = estimate_catalog.auto_select(snap, catalog)
        base = film(selected)
        self.assertIsNone(base['price'])
        with self.assertRaisesMessage(pool_estimates.EstimateInputError, '1,8 × 25'):
            estimate_catalog.apply_product(base, product, catalog)
        product['liner'].update(width='1.8', length='25', area='45')
        selected, _ = estimate_catalog.auto_select(snap, catalog)
        self.assertEqual(film(selected)['catalog']['id'], product['id'])
        grip = next(r for b in selected['variants']['economy']['blocks'] for r in b['rows'] if r['id']=='finish_grip')
        product['liner'].update(width='1.65', length='25', area='41.25')
        with self.assertRaisesMessage(pool_estimates.EstimateInputError, 'противоскользящей'):
            estimate_catalog.apply_product(grip, product, catalog)
        refreshed, updated, skipped = estimate_catalog.refresh_prices(selected, catalog, 'economy')
        self.assertEqual((updated, skipped), (0, 1))
        self.assertIn('Прежняя цена сохранена', film(refreshed)['catalog_review_note'])
        self.assertEqual(film(refreshed)['catalog'], film(selected)['catalog'])
        base = film(selected)
        base.update(quantity='50', price='123', unit_price_manual=True)
        grip['quantity'] = '3'
        checked = pool_estimates.evaluate(selected)
        self.assertEqual(Decimal(film(checked)['quantity']), Decimal('49.4208'))
        checked_grip = next(r for b in checked['variants']['economy']['blocks'] for r in b['rows'] if r['id']=='finish_grip')
        self.assertEqual(Decimal(checked_grip['quantity']), Decimal('2.8908'))
        base.update(auto_quantity=False, quantity='51.15')
        self.assertEqual(Decimal(film(pool_estimates.evaluate(selected))['quantity']), Decimal('51.15'))
        bad = deepcopy(data)
        bad['liner']['base']['area'] = 999
        with self.assertRaises(pool_estimates.EstimateInputError):
            estimate_designer.normalize(bad)
        for value in (None, True, '-0.1', 'NaN'):
            with self.subTest(strip_length=value), self.assertRaises(pool_estimates.EstimateInputError):
                estimate_designer.normalize({**data, 'liner': {**data['liner'], 'strip_length': value}})

    def test_fixing_strip_catalogue_prices_and_automatic_quantities_have_matching_units(self):
        from .test_estimate_catalog import feed, offer
        from pool_service.services import estimate_catalog
        def strip(s):
            return next(r for b in s['variants']['economy']['blocks'] for r in b['rows'] if r['basis']=='liner_strip_length')

        data = liner_takeoff()
        data['liner']['strip_length'] = 4
        snap = pool_estimates.generate({**INPUTS, 'finish':'film', 'designer_takeoff':data})
        row = strip(snap)
        name = 'Крепёжная полоса ПВХ 2 м'
        unit = '<param name="Единица цены">{}</param></offer>'
        catalogue = estimate_catalog.parse_catalog(feed(offer(71,name,'900').replace('</offer>',unit.format('шт.')),
                                                       offer(72,name,'450').replace('</offer>',unit.format('пог. м')),
                                                       offer(73,name,'900')))
        for pid in ('71','73'):
            with self.assertRaisesMessage(pool_estimates.EstimateInputError, 'Единица цены'):
                estimate_catalog.apply_product(row,catalogue['products'][pid],catalogue)
        estimate_catalog.apply_product(row,catalogue['products']['72'],catalogue)
        row['quantity']='90'
        checked=strip(pool_estimates.evaluate(snap))
        self.assertEqual(Decimal(checked['quantity'])*Decimal(checked['price']),1800)
        catalogue['products']['72']['strip_sale_unit']='piece'
        refreshed, updated, skipped=estimate_catalog.refresh_prices(snap,catalogue,'economy')
        self.assertEqual((updated,skipped),(0,1))
        self.assertIn('Прежняя цена сохранена',strip(refreshed)['catalog_review_note'])
        row['unit']='шт.'
        with self.assertRaisesMessage(pool_estimates.EstimateInputError,'погонных метрах'):
            pool_estimates.evaluate(snap)
        row.update(auto_quantity=False,quantity='1.5')
        for alias in ('штука','отрезок','шт.'):
            row['unit']=alias
            with self.subTest(unit=alias), self.assertRaisesMessage(pool_estimates.EstimateInputError,'целое количество'):
                pool_estimates.evaluate(snap)
        row.update(unit='отрезок',quantity='2')
        estimate_catalog.apply_product(row,catalogue['products']['71'],catalogue)
        checked=strip(pool_estimates.recalculate(snap, INPUTS))
        self.assertEqual(checked['unit'],'шт.')
        self.assertEqual(Decimal(checked['quantity'])*Decimal(checked['price']),1800)

    def test_invalid_or_unrelated_data_rejected(self):
        for mut in [lambda d:d.update(format='legacy'), lambda d:d['geometry'].update(volume='NaN'),
                    lambda d:d['geometry'].update(finish_area=92), lambda d:d['hydraulics'].update(flow=20),
                    lambda d:d['fittings'][0].update(quantity=3), lambda d:d['fittings'][1].update(kind='vacuum'),
                    lambda d:d['fittings'][2].update(steps=16)]:
            data = takeoff()
            mut(data)
            with self.assertRaises(pool_estimates.EstimateInputError):
                estimate_designer.normalize(data)
        data = takeoff()
        data['fittings'][0].update(price='1', catalog={'id':1})
        self.assertNotIn('price', estimate_designer.normalize(data)['fittings'][0])

    def test_absent_equipment_stays_absent_after_recalculation(self):
        data = takeoff()
        data['fittings'] = []
        data['hatch'] = None
        s = pool_estimates.generate({**INPUTS, 'designer_takeoff':data})
        self.assertFalse(any(r.get('embedded_role') or r['id'].startswith('designer_') for r in rows(pool_estimates.recalculate(s,INPUTS))))


class DesignerEstimateViewsTests(TestCase):
    def test_new_draft_save_reopen_and_organization_access(self):
        owner = get_user_model().objects.create_user('local-designer-test')
        org = Organization.objects.create(name='Локальный тест')
        other = Organization.objects.create(name='Другая организация')
        OrganizationAccess.objects.create(user=owner, organization=org, role='owner')
        self.client.force_login(owner)
        url = reverse('pool_estimate_api')
        def post(**fields):
            return self.client.post(url, json.dumps({'organization':org.pk, **fields}), content_type='application/json')
        with patch('pool_service.estimate_views.get_catalog', side_effect=CatalogUnavailable('Локальная проверка')):
            generated = post(action='generate', inputs={**INPUTS, 'designer_takeoff':takeoff()})
            self.assertEqual(generated.status_code, 200)
            result = generated.json()['snapshot']
            saved = post(action='save',snapshot=result,expected_revision=0)
            self.assertEqual(saved.status_code,201)
            identifier = saved.json()['id']
            loaded = self.client.get(url,{'organization':org.pk,'id':identifier}).json()['snapshot']
            self.assertEqual(result['inputs']['designer_takeoff'],loaded['inputs']['designer_takeoff'])
            self.assertEqual(self.client.get(url,{'organization':other.pk,'id':identifier}).status_code,403)
            changed = post(action='recalculate',snapshot=loaded,inputs=deepcopy(INPUTS))
            self.assertEqual(changed.status_code,200)
            self.assertEqual(Decimal(changed.json()['snapshot']['geometry']['volume']),Decimal('22.5'))
