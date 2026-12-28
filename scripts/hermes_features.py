"""Owner-only: turn on the Hermes features that are safe in shared team channels.

config.yaml is private server data, so a Git deployment cannot change it. Default is a
dry run; --apply keeps a private backup. Restart the gateway afterwards.

Left off on purpose: terminal, file, code_execution, browser (the Discord token and PM data
are in the same container), session_search and memory (not separated by person or channel),
discord/discord_admin (read with the bot's rights, not the requester's), cronjob (no confirmation).
"""
from datetime import datetime, timezone
from pathlib import Path
import argparse
import json
import os
import shutil

TOOLSETS = ['gujeuk_pm', 'no_mcp', 'web', 'vision', 'image_gen', 'todo', 'clarify', 'delegation', 'skills']
SETTINGS = {
    'image_gen': {'provider': 'openai-codex'},  # The ChatGPT account the bot already uses; no new key.
    'delegation': {'max_concurrent_children': 2, 'max_iterations': 40, 'max_spawn_depth': 1},
    'skills': {'write_approval': True},  # Members may use skills; changing them waits for the owner.
    # Hermes hides plugin tools behind a search step; the team tool must be as visible as web search.
    'tools': {'tool_search': {'enabled': 'off'}},
    'stt': {'enabled': True, 'provider': 'local', 'language': 'ko'},  # HERMES_LOCAL_STT_COMMAND in compose.
}


def change(config):
    discord = config.get('discord') or {}
    if not discord.get('group_allow_admin_from') or not discord.get('allow_admin_from'):
        # Without an admin list everyone may run /skills approve and switch the approval off.
        raise ValueError('discord_admin_list_required')
    before = json.dumps(config, default=str, sort_keys=True)
    toolsets = config.setdefault('platform_toolsets', {})
    toolsets['discord'] = list(TOOLSETS)  # Exactly these: a bundle such as hermes-discord would bring terminal back.
    for section, values in SETTINGS.items():
        current = config.get(section)
        if not isinstance(current, dict):
            current = config[section] = {}
        current.update(values)
    return json.dumps(config, default=str, sort_keys=True) != before


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('/opt/data'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    import hermes_yaml
    path, yaml = args.root / 'config.yaml', hermes_yaml.YAML()
    if path.is_symlink():
        raise ValueError('symlink_rejected')
    original, stat = path.read_text(), path.stat()
    config = yaml.load(original)
    changed = change(config)
    result = {'changed': changed, 'applied': False, 'discord_toolsets': list(config['platform_toolsets']['discord'])}
    if args.apply and changed:
        backups = args.root / 'backups/hermes-features'
        backups.mkdir(parents=True, exist_ok=True, mode=0o700)
        saved = backups / ('config-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.yaml')
        shutil.copyfile(path, saved)
        temporary = path.with_name(f'config.features.{os.getpid()}.tmp')
        try:
            with temporary.open('x') as stream:
                yaml.dump(config, stream)
            temporary.chmod(stat.st_mode & 0o777)
            os.chown(temporary, stat.st_uid, stat.st_gid)
            if path.read_text() != original:
                raise ValueError('config_changed_concurrently')
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        result |= {'applied': True, 'backup': saved.name}
    print(json.dumps(result))


if __name__ == '__main__':
    main()
