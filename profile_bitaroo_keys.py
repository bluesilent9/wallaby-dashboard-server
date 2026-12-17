"""Portable passphrase-encrypted copy of the Server's read-only exchange keys."""
import base64
import binascii
import json
import os
import re

from bitaroo_credentials import ACCOUNTS, BitarooStore, KEY_FORMAT, MAX_STORE

FILENAME = 'bitaroo-backup.json'
HEADER = 'X-Wallaby-Profile-Passphrase'
CONTEXT = b'wallaby-profile-bitaroo-keys-v1/'


class BackupPassphraseRequired(ValueError):
    pass


def password_header(headers):
    values = headers.get_all(HEADER, [])
    if not values:
        return None
    if len(values)!=1 or not re.fullmatch(r'[A-Za-z0-9_-]{1,1400}',values[0]):
        raise ValueError('Invalid profile backup passphrase.')
    encoded=values[0]
    try:
        value=base64.b64decode(encoded+'='*(-len(encoded)%4),altchars=b'-_',validate=True).decode('utf-8')
    except (binascii.Error,UnicodeError) as exc:
        raise ValueError('Invalid profile backup passphrase.') from exc
    return value


def derive(passphrase,salt):
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    if passphrase is None:
        raise BackupPassphraseRequired('Enter the passphrase for the Bitaroo keys in this profile backup.')
    if not isinstance(passphrase,str) or not 12<=len(passphrase)<=256:
        raise ValueError('Use a backup passphrase of 12 to 256 characters.')
    return Scrypt(salt=salt,length=32,n=2**16,r=8,p=1).derive(passphrase.encode('utf-8'))


def seal(path,keys,active,server_id,passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if passphrase is None:
        raise BackupPassphraseRequired('Set a backup passphrase to include the Bitaroo API keys.')
    salt,nonce=os.urandom(16),os.urandom(12)
    payload=json.dumps({'keys':keys,'active':active},separators=(',',':')).encode()
    if len(payload)>MAX_STORE:
        raise ValueError('The Bitaroo key backup exceeds its size limit.')
    cipher=AESGCM(derive(passphrase,salt)).encrypt(nonce,payload,CONTEXT+server_id.encode('ascii'))
    encode=lambda data:base64.b64encode(data).decode('ascii')
    path.write_text(json.dumps({'version':1,'salt':encode(salt),'nonce':encode(nonce),
                                'ciphertext':encode(cipher)},separators=(',',':')),encoding='utf-8')
    path.chmod(0o600)


def read_envelope(path):
    if path.stat().st_size>MAX_STORE*2:
        raise ValueError('The Bitaroo key backup exceeds its size limit.')
    envelope=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(envelope,dict) or set(envelope)!={'version','salt','nonce','ciphertext'} or envelope['version']!=1:
        raise ValueError('Invalid Bitaroo key backup format.')
    try:
        salt,nonce,cipher=(base64.b64decode(envelope[k],validate=True) for k in ('salt','nonce','ciphertext'))
    except (TypeError,ValueError,binascii.Error) as exc:
        raise ValueError('Invalid Bitaroo key backup encoding.') from exc
    if len(salt)!=16 or len(nonce)!=12 or not 16<len(cipher)<=MAX_STORE+16:
        raise ValueError('Invalid Bitaroo key backup size.')
    return salt,nonce,cipher


def stage_restore(stage,server_id,users,passphrase):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt,nonce,cipher=read_envelope(stage/FILENAME)
    key=derive(passphrase,salt)
    try:
        clear=AESGCM(key).decrypt(nonce,cipher,CONTEXT+server_id.encode('ascii'))
        payload=json.loads(clear)
    except (InvalidTag,UnicodeError,ValueError) as exc:
        raise ValueError('Wrong Bitaroo backup passphrase or damaged key backup. No profile was replaced.') from exc
    if not isinstance(payload,dict) or set(payload)!={'keys','active'} or not isinstance(payload['active'],list):
        raise ValueError('Invalid Bitaroo key backup payload.')
    keys=payload['keys']
    if not isinstance(keys,dict) or not keys or not keys.keys()<=users:
        raise ValueError('Bitaroo backup keys do not belong to the accounts in this profile.')
    for slots in keys.values():
        if not isinstance(slots,dict) or not slots or set(slots)-set(ACCOUNTS):
            raise ValueError('Invalid Bitaroo account slot in backup.')
        for value in slots.values():
            if (not isinstance(value,dict) or set(value)!={'key','generation'}
                    or not isinstance(value['key'],str) or not KEY_FORMAT.fullmatch(value['key'])
                    or not isinstance(value['generation'],str) or not re.fullmatch('[0-9a-f]{32}',value['generation'])):
                raise ValueError('Invalid Bitaroo key record in backup.')
    config=stage/'config.cfg'
    # Re-enrol restored slots for a background check, without reusing health results.
    from bitaroo_api_sync import LedgerStore, key_for
    ledger=LedgerStore(config)
    data=ledger.read()
    available={key_for(uid,kind) for uid,slots in keys.items() for kind in slots}
    active=payload['active']
    if any(not isinstance(ident,str) or ident not in available for ident in active) or len(set(active))!=len(active):
        raise ValueError('Invalid active Bitaroo account in backup.')
    for ident in active:
        row=data['accounts'].setdefault(ident,{})
        row.update(activated=True,state='pending',message='Checking restored Bitaroo API key.',
                       last_success=0,next_sync=0,failures=0,needs_identity=True)
        row.pop('history_details',None)
    data['revision']+=1
    ledger.write(data)
    BitarooStore(config).save(server_id,keys)
