"""Irrecoverable deletion through the authenticated workflow HTTP route."""
from unittest.mock import patch
import json

from agent_hub import digest
from desktop_workflow_index import DELETE_PENDING, PENDING, WITHDRAWALS, WITHDRAW_CAP
from desktop_workflow_v2 import JOBS, PATH, SIGN
from vendor.embit.transaction import Transaction
import test_wallet_server40 as cancellation


class DeleteAttempt(cancellation.CancelAndReprepare):
    def exchange(self, token, *items, withdrawals=True):
        caps = [SIGN, 'partial_signing'] + ([WITHDRAW_CAP] if withdrawals else [])
        return self.hub.exchange(token, {
            'version': 1, 'outbox': [{'id':digest(item), **item} for item in items],
            'known_vaults': [], 'capabilities': caps,
        })

    def delivered_attempt(self):
        bound, token = self.agent_route()
        originals = self.exchange(token)['proposals']
        approval, = self.hub.read()['requests']
        self.assertIn(approval, [digest(p) for p in originals])
        return bound, token, approval

    def delete(self):
        return self.call(DELETE_PENDING, {'request_id': self.fixture.intent['request_id']})

    def test_legacy_generic_denial_can_be_erased_with_no_recoverable_payload(self):
        bound, token, approval = self.delivered_attempt()
        denied = {'kind':'partial_sign_result','payload':{'request_hash':approval,'status':'denied'}}
        self.assertIn(digest(denied), self.exchange(token, denied)['accepted'])
        before = self.call(self.uri)[1]
        self.assertFalse(self.call(PENDING)[1]['workflows'][0]['cancel_safe'])
        self.assertEqual(self.call(self.uri+'/cancel',bound)[1]['code'],'cancellation_uncertain')
        ident = self.fixture.intent['request_id']
        self.assertEqual(self.call(DELETE_PENDING, {'request_id':ident}, self.fixture.other)[0],404)
        self.assertEqual(self.call(DELETE_PENDING, {'request_id':ident}, False)[0],403)
        self.assertEqual(self.call(DELETE_PENDING, {'request_id':ident, 'confirmed':True})[0],400)
        self.assertEqual(self.call(DELETE_PENDING)[0],405)
        self.assertEqual(self.call(DELETE_PENDING+'?x=1', {'request_id':ident})[0],400)
        self.assertEqual(self.delete(),(200,{'version':1,'deleted':ident}))
        self.reopen_ledger()
        state = self.hub.read()
        self.assertEqual(list(state[JOBS].values()),[{'deleted':True,'compacted':True}])
        self.assertNotIn(before['psbt'],self.hub.path.read_text())
        self.assertNotIn(before['intent_hash'],self.hub.path.read_text())
        self.assertNotIn(approval,state['requests'])
        self.assertEqual(self.call(PENDING)[1]['workflows'],[])
        self.assertEqual(self.delete(),(200,{'version':1,'deleted':ident}))
        self.assertEqual(self.call(self.uri)[0],410)
        self.assertEqual(self.call(PATH,self.fixture.intent)[0],410)
        self.assertEqual(self.call(self.uri+'/send-automatic', {
            **bound,'node_id':'0'*32,'final_hash':'0'*64})[0],410)
        self.assertEqual(self.call(PATH,self.new)[1]['state'],'prepared')

    def test_offline_delivered_without_reply_is_deleted_and_withdrawn_after_rejoin(self):
        _, token, approval = self.delivered_attempt()
        registry = self.hub.registry
        node = registry.connections[token]['node_id']
        registry.heartbeat(token,disconnect=True)
        self.assertEqual(self.delete()[0],200)
        self.reopen_ledger()
        from agent_protocol import MINIMUM
        connection = registry.register('02:00:00:00:00:06','fixture-node',
                                       {'version':1,'methods':[]},MINIMUM)
        self.assertEqual(connection['node_id'],node)
        token = connection['connection_token']
        payload={'kind':'partial_sign_result','payload':{'request_hash':approval,'status':'signed',
                                                         'psbt':'discarded synthetic late bytes'}}
        self.assertFalse(any('desktop_workflow' in p or 'withdraw' in p['kind']
                             for p in self.exchange(token, withdrawals=False)['proposals']))
        receipt = self.exchange(token,payload)
        self.assertIn(digest(payload), receipt['accepted'])  # Transport drain, not an accepted signature.
        self.assertIn({'kind':'desktop_workflow_withdraw','version':1,'request_hash':approval},
                      receipt['proposals'])
        self.assertNotIn(payload['payload']['psbt'],self.hub.path.read_text())
        self.assertEqual(self.call(PATH,self.new)[0],200)
        ack = {'kind':'desktop_workflow_withdrawn','payload':{'request_hash':approval}}
        self.assertIn(digest(ack), self.exchange(token,ack)['accepted'])
        self.assertTrue(self.hub.read()[WITHDRAWALS][approval]['acknowledged'])
        self.assertFalse(any('withdraw' in p['kind'] for p in self.exchange(token,ack)['proposals']))
        with self.assertRaises(ValueError), self.hub.edit() as state:
            self.hub.accept_result(state,node,'partial_sign_result',payload['payload'])
        self.assertEqual(self.call(PATH+'/'+self.new['request_id'])[1]['state'],'prepared')

    def test_failed_atomic_write_and_verified_broadcast_history(self):
        _, _, approval = self.delivered_attempt()
        for coins in self.fixture.coins.values():
            coin = coins[0]
            tx = Transaction.parse(bytes.fromhex(coin['raw_tx']))
            tx.locktime += 1
            coin.update(txid=tx.txid().hex(),raw_tx=tx.serialize().hex())
        self.assertEqual(self.call(PATH,self.new)[0],200)
        auth_file=self.fixture.gateway.pool.auth.path
        auth_before=auth_file.read_bytes()
        before = self.hub.path.read_bytes()
        with patch('password_auth.durable_json',side_effect=OSError('Synthetic fixture write failure.')):
            self.assertEqual(self.delete()[0],503)
        self.assertEqual(self.hub.path.read_bytes(),before)
        with self.hub.edit() as state:
            history = next(row for row in state[JOBS].values() if row['intent']['request_id']==self.new['request_id'])
            history['broadcast']={'state':'complete','txid':'9'*64,
                                  'node_id':'c'*32,'request_hash':'c'*64}
        self.assertEqual(self.call(DELETE_PENDING,{'request_id':self.new['request_id']})[1]['code'],
                         'broadcast_complete')
        self.assertEqual(self.delete()[0],200)
        self.assertNotIn(approval,self.hub.read()['requests'])
        self.assertEqual(auth_file.read_bytes(),auth_before)
        self.assertEqual(self.call(PATH+'/'+self.new['request_id'])[1]['broadcast']['txid'],'9'*64)

    def test_portable_backup_contains_no_attempt_or_withdrawal_payload(self):
        self.delivered_attempt()
        self.assertEqual(self.delete()[0],200)
        from profile_archive import portable_state
        from agent_state import validate
        stage=self.fixture.gateway.root/'synthetic-profile'
        target=stage/'data/agent-hub.json'
        target.parent.mkdir(parents=True)
        target.write_bytes(self.hub.path.read_bytes())
        portable_state(stage)
        record=json.loads(target.read_text())
        self.assertNotIn(JOBS,record)
        self.assertNotIn(WITHDRAWALS,record)
        self.assertEqual(record['requests'],{})
        validate(record,set())
