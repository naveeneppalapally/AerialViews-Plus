"""Transport cooldown survives model changes, without content blacklisting."""
import copy
import unittest
from curation.cloud import source_admission as admission


class SourceAdmissionTest(unittest.TestCase):
    def history(self):
        return {'policy':admission.POLICY,'origin_receipt_sha256':'a'*64,
            'sources':{'3ao0MWDfOSM':{'consecutive_failures':1,'retry_not_before':1000}}}

    def test_merge_is_conservative_and_scoped_across_changed_processing_identities(self):
        existing={'3ao0MWDfOSM':{'consecutive_failures':2,'retry_not_before':500}}
        states=admission.merge(existing,self.history(),['3ao0MWDfOSM'])
        self.assertEqual(states['3ao0MWDfOSM'],{'consecutive_failures':2,'retry_not_before':1000})
        self.assertEqual(existing['3ao0MWDfOSM']['retry_not_before'],500)
        self.assertFalse(admission.eligible(states,'3ao0MWDfOSM',999))
        self.assertTrue(admission.eligible(states,'3ao0MWDfOSM',1000))
        self.assertEqual(admission.merge({},self.history(),['EColTNIbOko']),{})

    def test_attempts_latch_at_three_without_inventing_rejection_and_clock_cannot_regress_cooldown(self):
        state=admission.failed(self.history()['sources'],'3ao0MWDfOSM',500)
        self.assertEqual(state['3ao0MWDfOSM']['retry_not_before'],1400)
        state=admission.failed(state,'3ao0MWDfOSM',1)
        self.assertEqual(state['3ao0MWDfOSM'],{'consecutive_failures':3,'retry_not_before':1400})
        self.assertFalse(admission.eligible(state,'3ao0MWDfOSM',10000))
        self.assertTrue(admission.eligible(state,'EColTNIbOko',10000))
        self.assertEqual(set(state['3ao0MWDfOSM']),{'consecutive_failures','retry_not_before'})

    def test_unbound_malformed_nonfinite_and_hidden_credentials_are_rejected(self):
        for modify in (lambda h:h.update(origin_receipt_sha256='bad'),lambda h:h.update(key='secret'),
                lambda h:h['sources']['3ao0MWDfOSM'].update(retry_not_before=float('nan')),
                lambda h:h['sources']['3ao0MWDfOSM'].update(consecutive_failures=True),
                lambda h:h['sources']['3ao0MWDfOSM'].update(url='https://private.invalid'),
                lambda h:h['sources']['3ao0MWDfOSM'].update(consecutive_failures=4)):
            history=copy.deepcopy(self.history());modify(history)
            with self.assertRaises(ValueError):admission.validate(history)
        for now in (-1,True,float('inf')):
            with self.assertRaises(ValueError):admission.eligible({},'3ao0MWDfOSM',now)


if __name__=='__main__':unittest.main()
