---
description: Use only the current profile's git email, SSH alias and remotes.
condition: 'git\s+(commit|push|pull|fetch|clone|remote|config)\b|\bssh\s|GIT_(AUTHOR|COMMITTER)_EMAIL|user\.email|[\w.-]+@[\w-]+(\.[\w-]+)+:|https?://(www\.)?(github|gitlab|bitbucket)[\w.-]*/'
scope:
  - tool:bash
question: Does this git command use an author or committer email, SSH host alias or remote URL that is not permitted by the current company profile or that belongs to another profile? The only shared email is nicknguyen@playpark.com for conductor and playpark when explicitly declared in aliases schema version 2 and listed in both git_emails. This shares no SSH alias, remote, account or provider. The Playpark item 472 destination requires a version 2 Playpark profile and deterministic alias-guard proof of the exact local Orca worktree, private URL and single create-only ref. It is not a remote_prefixes entry.
---
STOP. Use only this profile's allowed email, SSH alias and remotes. Run `alias-guard <profile> <worktree>` and fix the email or remote it names. Do not change Git config or bypass the item-specific check; ask your coordinator.
