"""User-management guards use authenticated account sessions, not UI presence."""
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from launch_wallaby_wallet_server import create_server
from preferences import FamilyStore


class ProfileGuard(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store=FamilyStore(self.root/'test.cfg')
        self.store.save_user('Editing account','green',revision=0)
        saved=self.store.save_user('Target account','blue',revision=1)
        self.editor,self.target=[u['id'] for u in saved['users']]
        self.server,self.sessions=create_server(self.root/'work',0,self.store.path,ipv6=False)
        self.sessions.nodes.health.closed=True
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        self.token=self.signin(self.editor).token

    def signin(self, uid):
        session=self.sessions.create()
        session.select_user(uid)
        self.sessions.auth.admit_login(session.token,uid)
        session.password_authenticated=True
        return session

    def call(self,path,body=None):
        c=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=4)
        try:
            c.request('POST' if body is not None else 'GET',path,
                      json.dumps(body) if body is not None else None,
                      {'X-Session-Token': self.token,'Content-Type':'application/json'})
            r=c.getresponse();return r.status,json.loads(r.read())
        finally:
            c.close()

    def account(self):
        code,result=self.call('/api/presence')
        self.assertEqual(code,200,result)
        self.assertEqual(result['account_presence_version'],1)
        return next(u for u in result['users'] if u['id']==self.target)

    def mutate(self,action,uid=None):
        return self.call('/api/users/'+action,{'id':uid or self.target,
            'revision':self.store.snapshot()['revision'],
            **({'name':'Edited account','colour':'blue'} if action=='save' else {})})

    def test_stale_presence_cannot_edit_or_delete_an_independently_signed_in_desktop(self):
        self.assertFalse(self.account()['account_signed_in'])
        remote=self.signin(self.target)
        remote.presence_connected=False
        state=self.account()
        self.assertFalse(state['online'])
        self.assertTrue(state['account_signed_in'])
        for action in ('save','delete'):
            status,result=self.mutate(action)
            self.assertEqual(status,400,result)
            self.assertIn('signed in on a device',result['error'])
        self.assertEqual(self.store.user(self.target)['name'],'Target account')
        self.sessions.close(remote.token)
        self.assertFalse(self.account()['account_signed_in'])
        self.assertEqual(self.mutate('save')[0],200)
        self.assertEqual(self.store.user(self.target)['name'],'Edited account')

    def test_mobile_session_and_current_desktop_are_also_protected(self):
        self.sessions.auth.admit_login('mobile:synthetic',self.target)
        self.assertTrue(self.account()['account_signed_in'])
        self.assertEqual(self.mutate('save')[0],400)
        self.assertEqual(self.mutate('delete')[0],400)
        self.assertEqual(self.mutate('save',self.editor)[0],400)
        self.sessions.auth.logins['mobile:synthetic']['expires']=time.monotonic()-1
        self.assertFalse(self.account()['account_signed_in'])
        self.assertEqual(self.mutate('delete')[0],200)
        self.assertIsNone(self.store.user(self.target))

    def test_login_admission_waits_for_in_progress_profile_write(self):
        # Simulate a separately verified auth request trying to enter the
        # account mutation's protected interval.
        attempted,admitted=threading.Event(),threading.Event()
        def login():
            attempted.set()
            self.sessions.auth.admit_login('mobile:parallel',self.target)
            admitted.set()
        with self.sessions.account_profile_change(self.target):
            thread=threading.Thread(target=login,daemon=True);thread.start()
            self.assertTrue(attempted.wait(2))
            self.assertFalse(admitted.wait(.1))
        self.assertTrue(admitted.wait(2))
        thread.join(2)
