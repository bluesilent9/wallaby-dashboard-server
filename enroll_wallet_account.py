#!/usr/bin/env python3
"""Enroll from a trusted client over a verified SSH loopback tunnel."""
import argparse
from getpass import getpass
import http.client
import json
from pathlib import Path
import re
import shutil
import subprocess
import unicodedata

OPAQUE = Path(__file__).resolve().parent / 'vendor/opaque/server.cjs'
STRETCH = {'argon2id-custom': {'iterations': 3, 'memory': 65536, 'parallelism': 1}}
OPERATIONS = """
const primitive = require(process.argv[1]);
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => input += chunk);
process.stdin.on('end', async () => {
  try {
    await primitive.ready;
    const {op, params} = JSON.parse(input);
    const allowed = ['startRegistration', 'finishRegistration', 'startLogin', 'finishLogin'];
    if (!allowed.includes(op)) throw Error();
    process.stdout.write(JSON.stringify(primitive.client[op](params) || null));
  } catch (_) { process.exitCode = 1; }
});
"""


def opaque(op, **params):
    node = shutil.which('node')
    if not node:
        raise ValueError('Install Node.js on the trusted client before enrolling.')
    result = subprocess.run([node, '-e', OPERATIONS, str(OPAQUE)], text=True,
                            input=json.dumps({'op': op, 'params': params}),
                            capture_output=True, timeout=30)
    if result.returncode:
        raise ValueError('The local OPAQUE client could not finish this step.')
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise ValueError('OPAQUE did not generate a proof.')
    return value


class Tunnel:
    def __init__(self, port):
        self.port = port
        self.token = None

    def request(self, path, value=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        headers = {'Content-Type': 'application/json', 'X-Wallaby-Request': '1'}
        if self.token:
            headers['X-Session-Token'] = self.token
        try:
            connection.request('GET' if value is None else 'POST', path,
                               None if value is None else json.dumps(value), headers)
            response = connection.getresponse()
            body = response.read(2 * 1024 * 1024 + 1)
            if response.status != 200 or len(body) > 2 * 1024 * 1024:
                raise ValueError(f'Wallaby Dashboard refused {path} (HTTP {response.status}).')
            return json.loads(body)
        finally:
            connection.close()


def enroll(tunnel, *, user, name, password, expected_server=None):
    tunnel.token = tunnel.request('/api/session', {})['token']
    family = tunnel.request('/api/family')
    if name is not None:
        if family['users']:
            raise ValueError('First-account setup is available only on an empty family profile.')
        family = tunnel.request('/api/users/save', {'name': name, 'revision': family['revision']})
        user = family['users'][0]['id']
    info = tunnel.request('/api/auth/info', {'user_id': user})
    if info.get('registration_required') is not True:
        raise ValueError('This account already has a password.')
    started = opaque('startRegistration', password=password)
    response = tunnel.request('/api/auth/start', {
        'user_id': user, 'mode': 'register', 'request': started['registrationRequest'],
    })
    server = response['server_identity']
    if (not re.fullmatch('[a-f0-9]{64}', server) or response['client_identity'] != user
            or info.get('server_identity') not in (None, server)
            or expected_server not in (None, server)):
        raise ValueError('Wallaby Dashboard or account identity changed during enrollment.')
    ids = {'client': user, 'server': server}
    record = opaque('finishRegistration', password=password, identifiers=ids,
                    keyStretching=STRETCH, clientRegistrationState=started['clientRegistrationState'],
                    registrationResponse=response['response'])
    started = opaque('startLogin', password=password)
    challenge = tunnel.request('/api/auth/register', {
        'id': response['id'], 'record': record['registrationRecord'], 'request': started['startLoginRequest'],
    })
    if challenge['server_identity'] != server or challenge['client_identity'] != user:
        raise ValueError('Wallaby Dashboard or account identity changed during proof.')
    verified = opaque('finishLogin', password=password, identifiers=ids, keyStretching=STRETCH,
                      clientLoginState=started['clientLoginState'], loginResponse=challenge['response'])
    result = tunnel.request('/api/auth/finish', {'id': challenge['id'], 'request': verified['finishLoginRequest']})
    if result.get('user', {}).get('id') != user:
        raise ValueError('Wallaby Dashboard did not confirm the selected account.')
    tunnel.token = result['session_token']
    tunnel.request('/api/logout', {})
    return user


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=38951, help='Local port of the verified SSH tunnel')
    parser.add_argument('--server-id', help='Expected Wallaby Dashboard identity, if already known')
    account = parser.add_mutually_exclusive_group(required=True)
    account.add_argument('--user-id', help='ID of the existing account without a password')
    account.add_argument('--first-user', help='Create the first family profile with this display name')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.user_id and not re.fullmatch('[a-f0-9]{32}', args.user_id):
        parser.error('Supply a valid local port and account ID.')
    if args.server_id and not re.fullmatch('[a-f0-9]{64}', args.server_id):
        parser.error('Supply a valid Wallaby Dashboard identity.')
    password = getpass('New password on this trusted client: ')
    if (not 8 <= len(password) <= 1024 or not any(char in '0123456789' for char in password)
            or not any(unicodedata.category(char)[0] in 'PS' for char in password)):
        parser.error('Use 8–1,024 characters, with an ASCII digit and punctuation or a symbol.')
    if password != getpass('Repeat password: '):
        parser.error('The passwords did not match.')
    try:
        user = enroll(Tunnel(args.port), user=args.user_id, name=args.first_user, password=password,
                      expected_server=args.server_id)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'Enrollment stopped: {exc}\n')
    print(f'Wallet account {user} enrolled. Open Wallaby Wallet Desktop to sign in.')


if __name__ == '__main__':
    main()
