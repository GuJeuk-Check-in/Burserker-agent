"""Private SQLite snapshots and bounded freshness checks; never deletes source data."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import time
from .workspace import Workspace


def health(status, collector, *, checked=None):
    checked = time.time() if checked is None else checked
    issues, gaps = [], {}
    for kind in ('notion', 'discord', 'github'):
        source = status['sources'][kind]
        coverage = source['coverage']
        try:
            age = checked - datetime.fromisoformat(coverage.get('last_success', coverage.get('checked'))).timestamp()
        except (KeyError, ValueError, TypeError):
            age = float('inf')
        if not source['documents']:
            issues.append(kind + ':no_documents')
        if age > 3600:
            issues.append(kind + ':stale')
        gaps[kind] = len(coverage.get('issues', []))
    if checked - collector.get('finished', 0) > 900:
        issues.append('discord:collector_stale')
    gaps['discord_permissions'] = len(collector.get('issues', []))
    return {'healthy': not issues, 'issues': sorted(issues), 'gaps': gaps}


BACKUP_LIMIT = 1024 ** 3
BACKUP_NAME = re.compile(r'\d{8}T\d{12}Z')


def check_backup_capacity(root):
    """Read-only preflight: callers run this BEFORE stopping any service."""
    if root.is_symlink():
        raise ValueError('backup directory symlink rejected')
    used = sum(p.stat().st_size for p in root.rglob('*.db')) if root.is_dir() else 0
    if used >= BACKUP_LIMIT:
        raise ValueError('backup_capacity_limit_no_automatic_deletion')
    if shutil.disk_usage(root if root.is_dir() else root.parent).free < 1024 ** 3:
        raise ValueError('low_disk_no_backup')
    return {'backup_ready': True, 'used_bytes': used, 'limit_bytes': BACKUP_LIMIT}


def prune(root, keep, *, apply=False):
    """Owner-only retention; dry-run by default. Incomplete/unknown folders are left alone."""
    if type(keep) is not int or keep < 3:
        raise ValueError('keep_at_least_three_backups')
    if root.is_symlink() or not root.is_dir():
        raise ValueError('backup_directory_unavailable')
    complete = sorted(p for p in root.iterdir() if BACKUP_NAME.fullmatch(p.name) and p.is_dir()
                      and not p.is_symlink() and all((p/n).is_file() for n in ('workspace.db', 'discord.db')))
    old = complete[:-keep]
    size = sum(f.stat().st_size for p in old for f in p.glob('*.db'))
    if apply:
        for path in old:
            shutil.rmtree(path)
    return {'applied': apply, 'kept': len(complete) - len(old),
            'removable': [p.name for p in old], 'bytes': size}


def backup(store, discord_store, root):
    check_backup_capacity(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    target.mkdir(mode=0o700)
    store.backup_to(target/'workspace.db')
    discord_store.backup_to(target/'discord.db')
    from .messaging import MessageStore
    outbox = MessageStore.backup_existing(root.parent/'discord-outbox.db', target/'discord-outbox.db')
    meetings = MessageStore.backup_existing(root.parent/'meetings/meetings.db', target/'meetings.db')
    kept = [MessageStore.backup_existing(root.parent/name, target/name) for name in ('personal-notes.db', 'pm-preferences.db')]
    return {'backup': target.name, 'verified_databases': 2 + int(outbox) + int(meetings) + sum(kept)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['health','backup','backup-check','prune'])
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--discord-state',type=Path)
    parser.add_argument('--collector',type=Path)
    parser.add_argument('--keep',type=int,help='prune: number of newest complete backups to retain (>=3)')
    parser.add_argument('--apply',action='store_true',help='prune: actually delete; default only lists')
    args=parser.parse_args()
    if args.mode in {'health','backup'} and not (args.discord_state and args.collector):
        parser.error('--discord-state and --collector required')
    if args.mode=='prune' and args.keep is None:
        parser.error('--keep required')
    os.umask(0o077)
    store = discord_store = None
    try:
        if args.mode in {'backup-check','prune'}:
            root=args.state/'backups'
            print(json.dumps(check_backup_capacity(root) if args.mode=='backup-check'
                             else prune(root,args.keep,apply=args.apply)))
            return
        if not (args.state/'workspace.db').is_file():
            raise ValueError('workspace_unavailable')
        store=Workspace(args.state/'workspace.db')
        if args.mode=='health':
            collector=json.loads((args.discord_state/'coverage.json').read_text())
            result=health(store.source_status(),collector)
        else:
            spec=importlib.util.spec_from_file_location('gujeuk_backup_collector',args.collector)
            if spec is None or spec.loader is None:
                raise ValueError('collector_module_unavailable')
            module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
            discord_store=module.Store(args.discord_state,'1413450780068937790',read_only=True)
            result=backup(store,discord_store,args.state/'backups')
        print(json.dumps(result))
    except Exception as error:
        issues=['maintenance:'+type(error).__name__]
        if str(error) in {'backup_capacity_limit_no_automatic_deletion','low_disk_no_backup'}:
            issues=['maintenance:'+str(error)]  # Fixed codes only, never arbitrary exception text.
        print(json.dumps({'healthy':False,'issues':issues}))
        raise SystemExit(1) from None
    finally:
        if discord_store is not None:
            discord_store.db.close()
        if store is not None:
            store.close()


if __name__=='__main__':
    main()
