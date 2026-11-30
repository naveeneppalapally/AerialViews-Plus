import unittest

from json import JSONDecodeError

from curation.cloud.gemma_model_pilot import same_request_implementation, requires_strict_schema_retry


class RetryIdentityTest(unittest.TestCase):
    def setUp(self):
        self.frozen = {'model':'gemma-test','revision':'r1','runner_sha256':'a'*64,
            'helper_sha256':'b'*64,'source_session_sha256':'c'*64,
            'nomination_module_sha256':'d'*64,'runtime_sha256':'e'*64,
            'candidate_plan_sha256':'f'*64}
        self.previous = {'attempt_runner_sha256':self.frozen['runner_sha256'],
            'request_identity':dict(self.frozen),
            'state':'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT','batch_attempt_count':1}

    def test_exact_same_request_stays_bounded_and_does_not_repeat_bad_output(self):
        self.assertTrue(same_request_implementation(self.previous,self.frozen))
        self.assertEqual(self.previous['batch_attempt_count'],1)

    def test_changed_helper_or_any_other_request_identity_can_retry_prior_invalid(self):
        for key in self.frozen:
            changed={**self.frozen,key:'changed'}
            with self.subTest(key=key):
                self.assertFalse(same_request_implementation(self.previous,changed))

    def test_missing_identity_never_claims_an_exact_retry(self):
        self.previous.pop('request_identity')
        self.assertFalse(same_request_implementation(self.previous,self.frozen))

    def test_strict_schema_retry_covers_malformed_json_and_prose_grammar(self):
        for message in ('Uncertainty differs from schema prose grammar',
                'Finding differs from schema prose grammar',
                'Summary/rationale differs from schema prose grammar'):
            self.assertTrue(requires_strict_schema_retry(ValueError(message)))
        self.assertTrue(requires_strict_schema_retry(JSONDecodeError("Expecting ',' delimiter", '{"key" "value"}', 7)))
        for message in ('Candidate identity differs','Invalid enum','Invalid observation interval',
                'Incomplete generation without EOS'):
            self.assertFalse(requires_strict_schema_retry(ValueError(message)))


if __name__ == '__main__':
    unittest.main()
