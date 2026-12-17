"""Move stopped server data to the Dashboard package's directories."""
import os
from pathlib import Path

DESTINATION = 'wallaby-dashboard-server'
LEGACY = ('wallaby-wallet-server', 'wallaby-dashboard')


def migrate(root=Path('/')):
    root = Path(root)
    plans = []
    # Validate both parents before renaming either. Never merge live profiles
    # or follow a link to somewhere outside the three known sibling paths.
    for parent in ('var/lib', 'var/cache'):
        base = root / parent
        new = base / DESTINATION
        if new.is_symlink() or (new.exists() and not new.is_dir()):
            raise ValueError(f'Unexpected Dashboard path: {new}. No data was moved.')
        candidates = []
        for name in LEGACY:
            old = base / name
            if old.is_symlink():
                allowed = {base / n for n in (*LEGACY, DESTINATION) if n != name}
                target = Path(os.path.normpath(old.parent / os.readlink(old)))
                if target not in allowed or old.resolve() not in {base.resolve() / n for n in (*LEGACY, DESTINATION) if n != name}:
                    raise ValueError(f'Unexpected legacy link: {old}. No data was moved.')
                continue
            if not old.exists():
                continue
            if not old.is_dir():
                raise ValueError(f'Unexpected legacy path: {old}. No data was moved.')
            candidates.append(old)
        if len(candidates) > 1 or (candidates and new.exists() and any(new.iterdir())):
            raise ValueError(f'Multiple server directories under {base}. No data was merged or moved.')
        if candidates:
            plans.append((candidates[0], new, new.exists()))
    moved = []
    try:
        for old, new, empty in plans:
            if empty:
                new.rmdir()
            try:
                old.rename(new)
            except BaseException:
                if empty and not new.exists():
                    new.mkdir(mode=0o700)
                raise
            moved.append((old, new, empty))
            # Keep paths saved inside settings and tooling working. These are
            # data aliases only; there is no legacy application or unit here.
            old.symlink_to(new.name, target_is_directory=True)
    except BaseException:
        for old, new, empty in reversed(moved):
            if old.is_symlink():
                old.unlink()
            new.rename(old)
            if empty:
                new.mkdir(mode=0o700)
        raise
    return [str(new) for _, new, _ in moved]


if __name__ == '__main__':
    migrate()
