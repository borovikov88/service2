"""Per-snapshot table link settings never rewrite quote data on load."""
from copy import deepcopy
import json

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from pool_service.models import Organization, OrganizationAccess
from pool_service.services import pool_estimates as engine
from .test_pool_estimates import INPUTS


class TableLinksTests(SimpleTestCase):
    def test_new_and_legacy_snapshots_have_four_default_closed_tables_without_row_changes(self):
        s=engine.generate(INPUTS)
        self.assertEqual({key for key,linked in s['table_links'].items() if linked},
                         {'bowl_work','bowl_materials','installation_work','extra_work'})
        old=deepcopy(s);old.pop('table_links')
        loaded=engine.evaluate(old)
        self.assertEqual(loaded['table_links'],s['table_links'])
        self.assertEqual(loaded['variants'],s['variants'])
        self.assertNotIn('table_links',old)

    def test_partial_overrides_are_persisted_without_synchronizing_existing_quotes(self):
        s=engine.generate(INPUTS);before=deepcopy(s['variants'])
        s['table_links']={'bowl_work':False,'equipment':True}
        loaded=engine.evaluate(json.loads(json.dumps(s)))
        self.assertIs(loaded['table_links']['bowl_work'],False)
        self.assertIs(loaded['table_links']['equipment'],True)
        self.assertIs(loaded['table_links']['installation_work'],True)
        self.assertEqual(loaded['variants'],before)
        self.assertEqual(engine.recalculate(loaded,loaded['inputs'])['table_links'],loaded['table_links'])

    def test_unknown_table_or_non_boolean_setting_is_rejected(self):
        for value in (None,[],{'unknown':True},{'equipment':'false'},{'equipment':1}):
            s=engine.generate(INPUTS);s['table_links']=value
            with self.assertRaises(engine.EstimateInputError):engine.evaluate(s)


class TableLinksApiTests(TestCase):
    def test_save_and_historical_version_keep_their_own_table_links(self):
        org=Organization.objects.create(name='Synthetic table links tenant')
        user=User.objects.create_user('table-links-test-owner')
        OrganizationAccess.objects.create(user=user,organization=org,role='owner')
        self.client.force_login(user);url=reverse('pool_estimate_api')
        s=engine.generate(INPUTS);s['table_links']['equipment']=True
        def save(snapshot,**extra):
            response=self.client.post(url,json.dumps({'organization':org.pk,'action':'save','title':'Synthetic linked quotes',
                'snapshot':snapshot,**extra}),content_type='application/json')
            self.assertIn(response.status_code,(200,201),response.content[:500]);return response.json()
        first=save(s,expected_revision=0)
        s['table_links']['equipment']=False
        save(s,id=first['id'],expected_revision=1)
        current=self.client.get(url,{'organization':org.pk,'id':first['id']}).json()['snapshot']
        old=self.client.get(url,{'organization':org.pk,'id':first['id'],'version':1}).json()['snapshot']
        self.assertIs(current['table_links']['equipment'],False)
        self.assertIs(old['table_links']['equipment'],True)
        self.assertEqual(current['variants'],old['variants'])
