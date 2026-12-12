"""Local administrative credential recovery; the encrypted vault is retained."""
import argparse
from pathlib import Path

from password_auth import PasswordAuth


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--user-id', required=True)
    args = parser.parse_args()
    try:
        PasswordAuth(args.config).reset_account(args.user_id)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Credential reset failed: {exc}\n')
    print('Credential revoked. Enrol a new password in the browser.')
