"""Relay only fixed diagnostic events between authenticated Desktop sessions."""
import re
import secrets
import threading
import time

from desktop_template_vault import authenticated_account, current_binding
from password_auth import auth_lock

PATH = '/api/client/v1/remote-logs'
NODE_PATH = '/agent/v1/remote-logs'
MAX_BODY = 65536
LIFETIME = 60
TERMINAL_WINDOW = 30
POLICY = 'authenticated_peers'
OPERATIONS = frozenset('prepare status sign send cancel first_review review_again local_sign local_broadcast sign_delivery broadcast_delivery pending reconnect poll'.split())
OUTCOMES = frozenset('queued requested acknowledged confirmed refused unconfirmed changed restored started'.split())
DEVICE = re.compile(r'desktop-[0-9a-f]{64}')
REQUEST = re.compile(r'[0-9a-f]{32}')


class RemoteLogError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def render(events):
    if not isinstance(events, list) or len(events) > 256:
        raise ValueError('Invalid diagnostic event list.')
    lines = ['Wallaby Wallet Desktop · remote diagnostic events']
    for event in events:
        if (not isinstance(event, dict) or set(event) != {'operation', 'outcome'}
                or not isinstance(event['operation'], str) or event['operation'] not in OPERATIONS
                or not isinstance(event['outcome'], str) or event['outcome'] not in OUTCOMES):
            raise ValueError('Unsupported diagnostic event.')
        lines.append(event['operation'] + ' · ' + event['outcome'])
    return '\n'.join(lines)+'\n'


class RemoteLogs:
    def __init__(self, registry, auth, clock=time.monotonic):
        self.registry = registry
        self.inventory = registry.clients
        self.diagnostics = registry.diagnostic_log
        self.auth = auth
        self.clock = clock
        self.rows = {}
        self.lock = threading.Lock()

    def _current(self, auth, state, now):
        present = self.inventory.desktop_connections()
        result = {}
        for (token, uid), row in present.items():
            login = auth.logins.get(token)
            if (login and login['uid'] == uid and login['expires'] > now
                    and login.get('binding') == current_binding(state, uid)):
                result[token] = row
        for node in self.registry.client_inventory_nodes():
            if not node['unique']:
                continue
            row = self.inventory.node_connection(node['token'], node['id'])
            if row and row['remote_logs']:
                result['node:' + node['token']] = row
        return result

    def request_node(self, token, value):
        if value.get('action') not in ('poll','submit'):
            raise RemoteLogError(403, 'Node diagnostics can only answer a request.')
        return self.request(self.auth,None,'node:'+token,value)

    def request(self, auth, session, token, value):
        action = value.get('action')
        if not isinstance(action, str):
            raise ValueError('Invalid remote diagnostics request.')
        extras = {'targets': set(), 'start': {'device_id'}, 'poll': set(), 'submit': {'request_id','events'},
                  'result': {'request_id'}, 'collect_result': {'request_id'}}
        if action not in extras or set(value) != {'action'} | extras[action]:
            raise ValueError('Invalid remote diagnostics request.')
        for name, pattern in (('request_id', REQUEST), ('device_id', DEVICE)):
            if name in value and (not isinstance(value[name], str) or not pattern.fullmatch(value[name])):
                raise ValueError('Invalid remote diagnostics identifier.')
        with auth.lock, auth_lock(auth.path), self.lock:
            if session is None:
                now, state = time.monotonic(), auth.read()
                if not state:
                    raise RemoteLogError(403, 'The node diagnostics connection is unavailable.')
            else:
                _, _, now, state, _ = authenticated_account(auth, session, token)
            live = self._current(auth, state, now)
            clock = self.clock()
            for ident, row in list(self.rows.items()):
                if row['expires'] + TERMINAL_WINDOW <= clock:
                    self.rows.pop(ident)
                elif row['state'] == 'consumed':
                    continue
                elif row['expires'] <= clock:
                    row.pop('text', None)
                    row['state'] = 'expired'
                elif (row['requester'] not in live
                      or live[row['requester']]['incarnation'] != row['source_instance']
                      or row['state'] != 'ready' and (row['target'] not in live
                          or live[row['target']]['incarnation'] != row['target_instance'])):
                    row.pop('text', None)
                    row['state'] = 'cancelled'
            source = live.get(token)
            if not source:
                raise RemoteLogError(403 if session is None else 409, 'This Desktop must register again.')
            if action in ('targets','start'):
                candidates = {}
                for peer, row in sorted(live.items(), key=lambda item: item[1]['registered_at']):
                    if row['remote_logs'] and row['id'] != source['id']:
                        candidates[row['id']] = (peer,row)
                if action == 'targets':
                    return {'version':1,'targets':[
                        {'device_id': device, 'hostname': row['hostname']}
                        for device, (_, row) in sorted(candidates.items())]}
                chosen = candidates.get(value['device_id'])
                if not chosen:
                    raise RemoteLogError(409, 'That device is unavailable for remote diagnostics.')
                peer, row = chosen
                if len(self.rows) >= 64 or sum(entry['expires'] > clock for entry in self.rows.values()) >= 32 or any(
                    entry['expires'] > clock and entry['requester'] == token and entry['target_id'] == row['id']
                    for entry in self.rows.values()
                ):
                    raise RemoteLogError(429, 'Remote diagnostics request limit reached. Retry shortly.')
                ident = secrets.token_hex(16)
                self.diagnostics.append('Remote diagnostics', 'Request queued')
                self.rows[ident] = {'requester':token,'target':peer,'source_instance':source['incarnation'],
                                    'target_instance':row['incarnation'],'target_id':row['id'],'expires':clock+LIFETIME,'state':'queued'}
                return {'request_id':ident,'status':'pending','expires_in_seconds':LIFETIME}
            if action == 'poll':
                pending = []
                for ident, row in self.rows.items():
                    if row['target'] == token and row['state'] == 'queued':
                        row['state'] = 'delivered'
                        pending.append({'request_id':ident,'expires_in_seconds':max(1,int(row['expires']-clock))})
                return {'requests':pending}
            row = self.rows.get(value['request_id'])
            party = 'target' if action == 'submit' else 'requester'
            if action == 'collect_result' and row and row['requester'] == token:
                if row['state'] == 'cancelled':
                    return {'status':'unavailable'}
                if row['state'] == 'expired':
                    return {'status':'expired'}
            if (not row or row[party] != token or row['state'] in ('cancelled','consumed','expired')
                    or action == 'result' and (row['target'] not in live
                        or live[row['target']]['incarnation'] != row['target_instance'])
                    or action == 'submit' and row['state'] != 'delivered'):
                raise RemoteLogError(409, 'Remote diagnostics request is unavailable.')
            if action == 'submit':
                text = render(value['events'])
                self.diagnostics.append('Remote diagnostics', 'Diagnostic events accepted')
                row.update(text=text,state='ready')
                return {'status':'accepted'}
            if row['state'] != 'ready':
                return {'status':'pending'}
            self.diagnostics.append('Remote diagnostics', 'Diagnostic events downloaded')
            row['state'] = 'consumed'
            return {'status':'ready','text':row.pop('text')}
