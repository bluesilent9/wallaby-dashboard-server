"""Preserve Desktop workflow bindings while releasing genuinely unused reservations."""
import time
import unittest
from unittest.mock import patch

from desktop_workflow_v2 import JOBS, PATH, SIGN, deliverable


class DesktopConflicts(unittest.TestCase):
    def setUp(self):
        from test_wallet_server37 import Payday
        self.fixture = Payday()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.hub = self.fixture.hub
        self.replacement = {**self.fixture.intent, 'request_id': '9' * 32}

    def expire_original(self, *, seconds=1):
        with self.hub.edit() as state:
            next(iter(state[JOBS].values()))['expires'] = time.time() - seconds

    def signer_request(self, original):
        return {**self.fixture.bindings(original), 'wallet_id': self.fixture.sources[0],
                'node_id': self.fixture.signers[0]['id'],
                'signer_id': self.fixture.signers[0]['signer_id']}

    def test_expired_review_releases_inputs_without_replacing_pinned_intent(self):
        original = self.fixture.offer()
        before = self.hub.read()
        changed = {**self.replacement, 'max_fee_sats': 3998}
        status, body = self.fixture.call(PATH, changed)
        self.assertEqual((status, body['code']), (409, 'inputs_reserved'))
        self.assertEqual(self.hub.read(), before)
        export = self.hub.registry.log_text()
        self.assertIn('prepare · status_intended=409', export)
        self.assertIn('reason=inputs_reserved', export)
        self.assertNotIn(self.fixture.intent['request_id'], export)
        self.assertNotIn(original['transaction_hash'], export)
        self.expire_original()
        status, body = self.fixture.call(PATH, self.replacement)
        self.assertEqual((status, body['state']), (200, 'prepared'))
        self.assertNotEqual(body['request_id'], original['request_id'])
        _, closed = self.fixture.call(self.fixture.uri)
        self.assertEqual(closed['state'], 'cancelled')
        self.assertEqual(closed['transaction_hash'], original['transaction_hash'])
        self.assertEqual(self.fixture.call(PATH, self.fixture.intent), (200, closed))
        self.assertEqual(self.fixture.call(PATH, {**self.fixture.intent, 'max_fee_sats': 3999})[1]['code'],
                         'review_id_conflict')
        self.assertFalse(self.hub.read()['requests'])

    def test_expired_queued_but_undelivered_request_is_cancelled_and_cannot_deliver(self):
        original = self.fixture.offer()
        status, _ = self.fixture.call(self.fixture.uri + '/sign', self.signer_request(original))
        self.assertEqual(status, 200)
        self.expire_original()
        self.assertEqual(self.fixture.call(PATH, self.replacement)[0], 200)
        state = self.hub.read()
        request = next(iter(state['requests'].values()))
        self.assertEqual(request['state'], 'cancelled')
        self.assertFalse(deliverable(self.hub, state, request, {SIGN, 'partial_signing'}))

    def test_expired_review_with_delivered_approval_still_reserves_inputs(self):
        original = self.fixture.offer()
        ident, _ = self.fixture.route(original, 0)
        self.expire_original(seconds=7200)
        before = self.hub.read()
        status, body = self.fixture.call(PATH, self.replacement)
        self.assertEqual((status, body['code']), (409, 'inputs_reserved'))
        self.assertEqual(self.hub.read(), before)
        self.assertTrue(before['requests'][ident]['delivered'])
        self.assertEqual(before['requests'][ident]['state'], 'pending')

    def test_expired_undelivered_review_at_capacity_keeps_replay_tombstone(self):
        self.fixture.offer()
        self.expire_original(seconds=7200)
        with patch('desktop_workflow_v2.MAX_JOBS', 1):
            self.assertEqual(self.fixture.call(PATH, self.replacement)[0], 200)
        self.assertEqual(self.fixture.call(self.fixture.uri)[0], 410)
        self.assertEqual(self.fixture.call(PATH, self.fixture.intent)[0], 410)

    def test_stale_signer_and_binding_remain_blocked_with_distinct_codes(self):
        original = self.fixture.offer()
        sign = self.signer_request(original)
        before = self.hub.read()
        status, body = self.fixture.call(self.fixture.uri + '/sign', {**sign, 'transaction_hash': '0' * 64})
        self.assertEqual((status, body['code']), (409, 'binding_changed'))
        with patch('desktop_workflow_v2.live_signers', return_value=[]):
            status, body = self.fixture.call(self.fixture.uri + '/sign', sign)
        self.assertEqual((status, body['code']), (409, 'signer_unavailable'))
        self.assertEqual(self.hub.read(), before)
        self.expire_original()
        status, body = self.fixture.call(self.fixture.uri + '/sign', sign)
        self.assertEqual((status, body['code']), (409, 'review_expired'))
        self.assertFalse(self.hub.read()['requests'])
