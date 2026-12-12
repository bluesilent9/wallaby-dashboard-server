"""Cancellation and window-close paths use the durable Desktop workflow API."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import patch

from agent_hub import AgentHub
from desktop_workflow_v2 import JOBS, PATH, SIGN, canonical, deliverable, hash_bytes, prepare


class CancelAndReprepare(unittest.TestCase):
    def setUp(self):
        from test_wallet_server37 import Payday
        self.fixture = Payday()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.hub = self.fixture.hub
        self.call = self.fixture.call
        self.uri = self.fixture.uri
        self.new = {**self.fixture.intent, 'request_id': '8'*32}
        self.intent_hash = hash_bytes(canonical(self.fixture.intent))

    def reopen_ledger(self):
        registry = self.hub.registry
        registry.hub = self.hub = AgentHub(registry)

    def test_close_without_cancel_allows_exact_same_preview_only(self):
        original = self.fixture.offer()
        self.reopen_ledger()
        different = {**self.new, 'max_fee_sats': 3998}
        self.assertEqual(self.call(PATH, different)[1]['code'], 'inputs_reserved')
        self.assertEqual(self.call(PATH, self.new, session=self.fixture.other)[1]['code'], 'inputs_reserved')
        self.assertEqual(self.call(PATH, self.new)[1]['state'], 'prepared')
        _, history = self.call(self.uri)
        self.assertEqual(history['state'], 'cancelled')
        self.assertEqual(history['transaction_hash'], original['transaction_hash'])
        self.assertEqual(self.call(PATH, self.fixture.intent), (200, history))
        self.assertFalse(self.hub.read()['requests'])

    def test_explicit_cancel_undelivered_is_repeatable_and_releases_inputs(self):
        original = self.fixture.offer()
        signer = self.fixture.signers[0]
        bound = self.fixture.bindings(original)
        self.assertEqual(self.call(self.uri+'/sign', {
            **bound, 'wallet_id': self.fixture.sources[0], 'node_id': signer['id'],
            'signer_id': signer['signer_id']} )[0], 200)
        self.assertEqual(self.call(PATH, self.new)[1]['code'], 'inputs_reserved')
        self.call(self.uri+'/cancel', bound)  # Simulate a discarded acknowledgement.
        self.reopen_ledger()
        status, ack = self.call(self.uri+'/cancel', bound)
        self.assertEqual((status, ack['state']), (200, 'cancelled'))
        self.assertEqual(self.call(self.uri), (200, ack))
        self.assertEqual(self.call(PATH, {**self.new, 'max_fee_sats': 3998})[0], 200)
        state = self.hub.read()
        route = next(iter(state['requests'].values()))
        self.assertEqual(route['state'], 'cancelled')
        self.assertFalse(deliverable(self.hub,state,route,{SIGN,'partial_signing'}))

    def test_inflight_prepare_cannot_recreate_cancelled_id(self):
        started, release = Event(), Event()

        def wait_then_prepare(*args):
            started.set()
            self.assertTrue(release.wait(3))
            return prepare(*args)

        cancellation = {'intent_hash': self.intent_hash}
        with patch('desktop_workflow_v2.prepare', side_effect=wait_then_prepare):
            with ThreadPoolExecutor(max_workers=1) as worker:
                pending = worker.submit(self.call, PATH, self.fixture.intent)
                try:
                    self.assertTrue(started.wait(2))
                    status, ack = self.call(self.uri+'/cancel-unconfirmed', cancellation)
                    self.assertEqual((status,ack), (200,{
                        'state':'cancelled','request_id':self.fixture.intent['request_id'],
                        'intent_hash':self.intent_hash}))
                finally:
                    release.set()
                self.assertEqual(pending.result(3)[0],410)
        self.reopen_ledger()
        self.assertEqual(self.call(self.uri+'/cancel-unconfirmed', cancellation), (200,ack))
        self.assertEqual(self.call(self.uri+'/cancel-unconfirmed', {'intent_hash':'0'*64})[1]['code'],
                         'binding_changed')
        self.assertEqual(self.call(self.uri)[0],410)
        self.assertEqual(self.call(PATH,self.new)[0],200)

    def test_unconfirmed_prepare_with_lost_reply_can_cancel_committed_preview(self):
        original = self.fixture.offer()
        _, ack = self.call(self.uri+'/cancel-unconfirmed', {'intent_hash':self.intent_hash})
        self.assertEqual(ack['state'],'cancelled')
        self.assertEqual(self.call(self.uri)[1]['transaction_hash'],original['transaction_hash'])
        self.assertEqual(self.call(PATH,self.new)[0],200)

    def test_delivered_can_stop_retries_but_retains_reservation_even_after_decline(self):
        original = self.fixture.offer()
        ident, route = self.fixture.route(original,0)
        status, refusal = self.call(self.uri+'/cancel', self.fixture.bindings(original))
        self.assertEqual((status,refusal['code']),(409,'cancellation_uncertain'))
        self.reopen_ledger()
        state = self.hub.read()
        self.assertTrue(next(iter(state[JOBS].values()))['cancel_requested'])
        self.assertFalse(deliverable(self.hub,state,state['requests'][ident],{SIGN,'partial_signing'}))
        with self.hub.edit() as saved:
            self.hub.accept_result(saved,route['node_id'],'partial_sign_result',{'request_hash':ident,'status':'denied'})
        self.assertEqual(self.call(PATH,self.new)[1]['code'],'inputs_held_for_approval')

    def test_upgrade_does_not_release_older_cancelled_handoff_or_broadcast_denial(self):
        original = self.fixture.offer()
        ident,_ = self.fixture.route(original,0)
        with self.hub.edit() as saved:
            row=next(iter(saved[JOBS].values()))
            row['cancelled']=True
            saved['requests'][ident]['state']='cancelled'
        self.reopen_ledger()
        self.assertEqual(self.call(PATH,self.new)[1]['code'],'inputs_held_for_approval')
        with self.hub.edit() as saved:
            row=next(iter(saved[JOBS].values()))
            row['cancelled']=False
            row['broadcast']={'state':'denied','request_hash':ident}
        self.assertEqual(self.call(self.uri+'/cancel',self.fixture.bindings(original))[1]['code'],
                         'cancel_unavailable')
        self.assertEqual(self.call(PATH,self.new)[1]['code'],'inputs_held_for_approval')

    def agent_route(self):
        from agent_protocol import MINIMUM
        registration = self.hub.registry.register('02:00:00:00:00:06','fixture-node',
                                                    {'version':1,'methods':[]},MINIMUM)
        self.fixture.signers[0]['id'] = registration['node_id']
        original = self.fixture.offer()
        signer = self.fixture.signers[0]
        bound = self.fixture.bindings(original)
        self.assertEqual(self.call(self.uri+'/sign', {
            **bound, 'wallet_id': self.fixture.sources[0], 'node_id': signer['id'],
            'signer_id': signer['signer_id']})[0], 200)
        return bound, registration['connection_token']

    def test_response_limit_does_not_mark_omitted_approval_as_delivered(self):
        bound, token = self.agent_route()
        outbox = {'version':1,'outbox':[],'known_vaults':[], 'capabilities':[SIGN,'partial_signing']}
        with patch.object(self.hub.permissions, 'proposals', return_value=[{'kind':'node_identity'}]*16):
            reply = self.hub.exchange(token, outbox)
        self.assertFalse(any('desktop_workflow' in p for p in reply['proposals']))
        self.assertFalse(next(iter(self.hub.read()['requests'].values())).get('delivered'))
        self.assertEqual(self.call(self.uri+'/cancel',bound)[1]['state'],'cancelled')

    def test_cancellation_wins_before_response_handoff_and_blocks_late_delivery(self):
        bound, token = self.agent_route()
        outbox = {'version':1,'outbox':[],'known_vaults':[],
                  'capabilities':[SIGN,'partial_signing','builder_cancellation_v1']}

        def cancel_while_building_response(*args):
            self.assertEqual(self.call(self.uri+'/cancel',bound)[1]['state'],'cancelled')
            return []

        with patch('builder_workspace.BuilderWorkspace.proposals', side_effect=cancel_while_building_response):
            reply = self.hub.exchange(token, outbox)
        self.assertFalse(any('desktop_workflow' in p for p in reply['proposals']))
        self.assertFalse(next(iter(self.hub.read()['requests'].values())).get('delivered'))

    def test_selected_approval_is_persisted_before_returning_from_exchange(self):
        bound, token = self.agent_route()
        reply = self.hub.exchange(token, {'version':1,'outbox':[],'known_vaults':[],
                                          'capabilities':[SIGN,'partial_signing']})
        self.assertTrue(any('desktop_workflow' in p for p in reply['proposals']))
        self.reopen_ledger()
        self.assertTrue(next(iter(self.hub.read()['requests'].values()))['delivered'])
        self.assertEqual(self.call(self.uri+'/cancel',bound)[1]['code'],'cancellation_uncertain')
