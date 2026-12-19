import json
import unittest
from mission_brief import checked_brief


class BriefGateTest(unittest.TestCase):
    def valid(self):
        return {'title':'Act without clinging', 'cards':[
            {'kind':'interpretation','text':'Review your effort after an interview instead of treating the result as your self-worth.','sources':['gita_2_47']},
            {'kind':'copy','text':'A steady mind still does the work, in success and failure.','sources':['gita_2_48']},
            {'kind':'visual','text':'Calm orange tones and large lettering.','sources':[]},
        ]}

    def test_sources_constructed_from_local_registry_and_publish_closed(self):
        d=checked_brief(json.dumps(self.valid()),'gita_action')
        self.assertEqual(d['checks']['registered_citations'],2)
        self.assertEqual(d['status'],'draft_for_review')
        self.assertIn('Not published',d['publication'])
        self.assertTrue(all(x['url'].startswith('https://heritage.iitk.ac.in/') for x in d['sources'].values()))

    def test_invalid_citation_urls_and_release_fields_rejected(self):
        for mode in ('disallowed_verse','unverified_link','publish','missing_verse'):
            item=self.valid()
            if mode=='disallowed_verse':item['cards'][0]['sources']=['gita_99_99']
            if mode=='unverified_link':item['cards'][2]['text']='See www.example.com'
            if mode=='publish':item['publication']='published!'
            if mode=='missing_verse':item['cards'][1]['sources']=['gita_2_47']
            with self.subTest(mode=mode),self.assertRaises(ValueError):
                checked_brief(json.dumps(item),'gita_action')
