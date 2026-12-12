"""Desktop preparation with selected-wallet Core observations and no history index."""
import unittest
from unittest.mock import patch

from desktop_workflow_index import DELETE_PENDING
from desktop_workflow_v2 import JOBS, PATH
from node_chain import satoshis
from preferences import resource_id
from vendor.embit.transaction import Transaction, TransactionInput, TransactionOutput
import test_wallet_server37 as fixture


class FreshFunding(unittest.TestCase):
    offer = fixture.Payday.offer
    def setUp(self):
        fixture.Payday.setUp(self)
        self.evidence_patch.stop()
        self.nodes = [{'id': key*32, 'hostname': 'fixture node', 'rpc_ready': True, 'connected': True}
                      for key in ('a', 'd')]
        self.calls = []
        self.rows = {}
        self.tip = {node['id']: (500, 'e'*64) for node in self.nodes}
        self.offline = set()
        self.spent = set()
        self.mismatch = set()
        self.opaque_parent = set()
        self.monitors = {}
        store = {'wallets': []}
        for index, letter in enumerate(('b','c')):
            uid = letter*64
            desc = {'desc': 'wpkh(fixture-'+letter+')','internal': True,
                    'active': True,'next_index': 0,'range':[0,100]}
            raw = {'descriptors':[desc]}
            store['wallets'].append({'id':uid,'name':'Fixture','raw':raw,
                                     'node_sources':[{'node_id':node['id'],'wallet_name':'wallet-'+letter}
                                                     for node in self.nodes]})
            self.monitors['wallet-'+letter] = (desc, self.coins[resource_id('descriptor',uid)][0])
        self.enterContext(patch('unsigned_psbt.DescriptorStore.read',return_value=store))
        self.enterContext(patch('nodes.NodeRegistry.presence',return_value={'nodes':self.nodes}))
        self.enterContext(patch('builder_history.planning_history',side_effect=AssertionError('History required')))
        self.enterContext(patch('unsigned_psbt.planning_history',side_effect=AssertionError('History required')))
        self.enterContext(patch.object(self.hub.registry.rpc,'call',side_effect=self.core_call))

    def core_call(self, node, method, params, wallet=None, **options):
        self.calls.append((node,method,tuple(params),wallet))
        height, best = self.tip[node]
        if (node,method) in self.offline:
            return {'state':'failed','error':{'message':'private fixture text'}}
        if method == 'getblockchaininfo':
            return {'state':'succeeded','result':{'chain':'main','blocks':height,'headers':height,
                                                  'bestblockhash':best,'initialblockdownload':False}}
        if method == 'gettxout':
            ident, vout, include_mempool = params
            self.assertIs(include_mempool, True)
            coin = next(c for rows in self.coins.values() for c in rows if c['txid']==ident)
            output = None if (node,ident) in self.spent else {
                'bestblock':best,'value': '0.00100001' if node in self.mismatch else '0.001',
                'scriptPubKey':{'hex':coin['script']},'coinbase':False,'confirmations':3}
            return {'state':'succeeded','result':output}
        self.assertIn(wallet,self.monitors)
        desc, coin = self.monitors[wallet]
        if method == 'getwalletinfo':
            result={'scanning':False,'lastprocessedblock':{'height':height,'hash':best}}
        elif method == 'listdescriptors':
            self.assertEqual(params,[False])
            result={'descriptors':[desc]}
        elif method == 'listunspent':
            rows = self.coins[resource_id('descriptor',wallet[-1]*64)]
            result = [{'txid':c['txid'],'vout':0,'amount':str(c['value']/100000000),
                       'scriptPubKey':c['script'],'confirmations':3,'safe':True,'solvable':True}
                      for c in rows]
        elif method == 'gettransaction':
            if params[0] in self.opaque_parent:
                return {'state':'failed','error':{'message':'private fixture text'}}
            self.assertEqual(params[0],coin['txid'])
            result={'hex':coin['raw_tx'],'confirmations':3}
        else:
            raise AssertionError('Unnecessary Core call: '+method)
        return {'state':'succeeded','result':result}

    def test_delete_and_recreate_with_an_eligible_signer_and_stale_other_node(self):
        self.tip['d'*32] = (499,'f'*64)
        self.signers[0]['id']='a'*32
        original=self.offer()
        eligible = next(r for r in original['requirements'] if r['wallet_id']==self.sources[0])['signers']
        self.assertEqual([r['node_id'] for r in eligible],['a'*32])
        self.assertEqual(self.call(DELETE_PENDING,{'request_id':original['request_id']})[0],200)
        self.assertEqual(self.call(PATH,self.fixture_intent('8'))[0],200)
        self.assertEqual(self.call(PATH,self.intent)[0],410)
        self.assertFalse(any(n=='d'*32 and method!='getblockchaininfo' for n,method,_,_ in self.calls))

    def fixture_intent(self, letter):
        return {**self.intent,'request_id':letter*32}

    def test_gettxout_fails_over_without_using_missing_or_conflicting_facts(self):
        self.offline.add(('a'*32,'gettxout'))
        self.offline.add(('a'*32,'listdescriptors'))
        self.offer()
        self.assertTrue(any(n=='d'*32 and method=='gettxout' for n,method,_,_ in self.calls))
        self.assertEqual(self.call(DELETE_PENDING,{'request_id':self.intent['request_id']})[0],200)
        point=self.coins[self.sources[0]][0]['txid']
        self.offline.discard(('a'*32,'gettxout'))
        self.spent.add(('d'*32,point))
        self.assertEqual(self.call(PATH,self.fixture_intent('2'))[1]['code'],'funding_inputs_unavailable')
        self.spent.clear()
        self.mismatch.add('d'*32)
        self.assertEqual(self.call(PATH,self.fixture_intent('2'))[1]['code'],'funding_view_changed')
        self.assertEqual(len(self.hub.read()[JOBS]),1)

    def test_parent_reads_only_selected_inputs(self):
        coins=self.coins[self.sources[0]]
        original=coins[0]
        tx=Transaction(version=2,vin=[TransactionInput(b'j'*32,4)],
                       vout=[TransactionOutput(500,Transaction.parse(bytes.fromhex(original['raw_tx'])).vout[0].script_pubkey)])
        small=dict(original,txid=tx.txid().hex(),value=500,raw_tx=tx.serialize().hex())
        coins.append(small)
        self.opaque_parent.add(small['txid'])
        self.offer()
        self.assertFalse(any(small['txid'] in args for _,method,args,_ in self.calls if method=='gettransaction'))

    def test_required_parent_failure_is_specific_and_leaks_no_upstream_text(self):
        self.opaque_parent.add(self.coins[self.sources[0]][0]['txid'])
        # No node can provide getrawtransaction outside its wallet.
        for node in self.nodes:
            self.offline.add((node['id'],'getrawtransaction'))
        status,response=self.call(PATH,self.intent)
        self.assertEqual((status,response['code']),(409,'funding_parent_unavailable'))
        self.assertNotIn('private fixture text',response['error'])
        self.assertNotIn(JOBS,self.hub.read())
