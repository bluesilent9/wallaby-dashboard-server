"""Private diagram previews use read-only, bounded and authenticated data."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import time
import unittest

from desktop_preview_inputs import PATH, PreviewRPC, wallet_inputs
from node_chain import NodeDataUnavailable
from vendor.embit.script import Script


class PreviewHTTP(unittest.TestCase):
    def setUp(self):
        from test_wallet_server36 import PreparationHTTP
        self.fixture = PreparationHTTP()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.call = self.fixture.call
        self.registry = self.fixture.pool.nodes
        self.registry.ready_for_builders = lambda **kwargs: True

    def test_scope_limits_and_no_persisted_state_changes(self):
        uid = '["descriptor","'+'a'*64+'"]'
        wallet = dict(wallet_id=uid,status='ready',available_sats=0,locked_sats=0,
                      change_script_bytes=22,change_dust_sats=294,coins=[])
        config = Path(self.fixture.owner.preferences_path)
        initial = {p:p.read_bytes() for p in config.parent.rglob('*') if p.is_file()}
        with patch('desktop_preview_inputs.collect',return_value=({'height':100,'hash':'c'*64},[wallet])) as collect:
            self.assertEqual(self.call(PATH,session=False)[0],403)
            self.assertEqual(self.call(PATH+'?wallet_id=private')[0],400)
            self.assertEqual(self.call(PATH,{})[0],405)
            self.assertEqual(self.call(PATH,headers={'Content-Length':'1'})[0],400)
            self.assertFalse(collect.called)
            status, response = self.call(PATH)
            self.assertEqual((status,response['state']),(200,'checking'))
            for _ in range(50):
                status,response = self.call(PATH)
                if response['state']=='ready':break
                time.sleep(.01)
            self.assertEqual((status,response['state']),(200,'ready'))
            self.assertEqual(response['wallets'],[wallet])
            self.assertEqual(self.call(PATH,session=self.fixture.other)[1]['wallets'],[wallet])
            self.assertEqual(collect.call_count,1)
            self.assertEqual({p:p.read_bytes() for p in initial},initial)
            self.assertFalse(self.fixture.hub.path.exists())
            self.assertFalse((config.parent/'data/builder-workspaces.json').exists())
            self.registry.ready_for_builders = lambda **kwargs: False
            self.assertEqual(self.call(PATH)[1]['wallets'],[])

    def test_live_session_credential_binding_is_required_for_cached_data(self):
        self.fixture.pool.auth.logins[self.fixture.owner.token]['binding'] = 'wrong credential'
        with patch('desktop_preview_inputs.collect') as collect:
            self.assertEqual(self.call(PATH)[0],401)
            self.assertFalse(collect.called)


class PublicCoinProjection(unittest.TestCase):
    def test_opaque_ids_deterministic_order_and_unavailable(self):
        wallet = {'id':'a'*64}
        coins = [{'txid':char*64,'vout':0,'value':amount,'weight':273,'witness':True}
                 for char,amount in (('b',100),('a',100),('c',200))]
        salt = b'synthetic snapshot salt'
        seen = {}
        script = Script(bytes.fromhex('0014'+'aa'*20))
        with patch('desktop_preview_inputs.checked_coins',return_value=(coins,1000)), \
             patch('desktop_preview_inputs.public_change_candidate',return_value=(script,)):
            result = wallet_inputs({}, {}, None, wallet, salt, seen)
            other = wallet_inputs({}, {}, None, {'id':'f'*64}, salt, seen)
            fresh = wallet_inputs({}, {}, None, wallet, b'new snapshot', seen)
        self.assertEqual(result['available_sats'],400)
        self.assertEqual(result['locked_sats'],1000)
        self.assertEqual(result['change_script_bytes'],22)
        self.assertEqual(result['change_dust_sats'],294)
        self.assertEqual([coin['sats'] for coin in result['coins']],[200,100,100])
        self.assertEqual(other['coins'],result['coins'])
        self.assertNotEqual(fresh['coins'],result['coins'])
        self.assertNotIn('txid',str(result))
        changed = [{**coins[0],'value':500}]
        with patch('desktop_preview_inputs.checked_coins',return_value=(changed,0)):
            with self.assertRaises(NodeDataUnavailable):
                wallet_inputs({}, {}, None, wallet, salt, seen)
        with patch('desktop_preview_inputs.checked_coins',side_effect=NodeDataUnavailable()):
            failed=wallet_inputs({}, {}, None, wallet, salt, seen)
        self.assertEqual(failed['status'],'unavailable')
        self.assertIsNone(failed['available_sats'])

    def test_disagreeing_tips_refuse_the_snapshot(self):
        ready = {'chain':'main','blocks':100,'headers':100,'bestblockhash':'a'*64}
        def call(node,*args,**kwargs):
            return {'state':'succeeded','result':{**ready,'bestblockhash':node*64}}
        registry=SimpleNamespace(rpc=SimpleNamespace(call=call))
        rpc=PreviewRPC(registry,[{'id':'a'},{'id':'b'}],time.monotonic()+10)
        with self.assertRaises(NodeDataUnavailable):
            rpc.tip()

    def test_collection_excludes_external_unassigned_and_extinct_sources(self):
        from desktop_preview_inputs import collect
        from preferences import resource_id
        config = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'config.cfg'
        active, external, unassigned, retired = ['abcd'[i]*64 for i in range(4)]
        catalogue = {'wallets':[{'id':uid,'node_sources':[{'node_id':'node'}]}
                               for uid in (active,external,unassigned,retired)]}
        owners = [{ 'id':resource_id('descriptor',uid),'kind':'descriptor','confirmed':True,
                    'external':uid==external,'owner_id':'fixture'}
                  for uid in (active,external,retired)]
        family = {'users':[{'id':'fixture'}], 'ownership':owners}
        def rpc(node,method,*args,**kwargs):
            self.assertEqual(method,'getblockchaininfo')
            return {'state':'succeeded','result':{'chain':'main','blocks':100,'headers':100,
                                                 'bestblockhash':'e'*64}}
        presence = {'nodes':[{'id':'node','rpc_ready':True,'blockchain':{'state':'ready'}}]}
        registry = SimpleNamespace(rpc=SimpleNamespace(call=rpc), presence=lambda:presence)
        session = SimpleNamespace(preferences_path=config,node_registry=registry)
        def project(store,history,client,wallet,salt,seen):
            self.assertEqual(wallet['id'],active)
            return {'wallet_id':resource_id('descriptor',active),'coins':[]}
        with patch('desktop_preview_inputs.DescriptorStore.read',return_value=catalogue), \
             patch('desktop_preview_inputs.FamilyStore.snapshot',return_value=family), \
             patch('desktop_preview_inputs.canonical_snapshot',return_value=family), \
             patch('desktop_preview_inputs.extinct_ids',return_value={retired}), \
             patch('desktop_preview_inputs.planning_history',return_value={}), \
             patch('desktop_preview_inputs.wallet_inputs',side_effect=project):
            tip, rows = collect(session,time.monotonic())
        self.assertEqual(tip,{'height':100,'hash':'e'*64})
        self.assertEqual(rows,[{'wallet_id':resource_id('descriptor',active),'coins':[]}])
