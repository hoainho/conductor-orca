import copy


PROVIDERS = {
    "schema_version": 1,
    "roles": {
        "implement": "write code",
        "verify": "verify evidence",
        "review": "review evidence",
        "chore": "exact edits",
    },
    "providers": {
        "openai-codex": {"allowed_roles": ["implement", "verify", "review", "chore"]},
        "devin": {"allowed_roles": ["implement", "verify", "review", "chore"]},
        "anthropic": {"allowed_roles": ["implement", "verify", "review", "chore"]},
        "minimax-code": {"allowed_roles": ["chore"]},
    },
    "independence": {
        "review_vs_implement": "different_vendor",
        "verify_vs_implement": "different_vendor",
        "review_selectors": [
            "openai-codex/gpt-6-astra:high",
            "devin/claude-sonnet-5-6:high",
            "anthropic/claude-sonnet-5-6:high",
        ],
    },
    "limits": {"max_workers_total": 4, "max_workers_per_provider": 2},
}

ALIASES = {
    "schema_version": 1,
    "profiles": {
        "personal": {
            "bot": "Nick",
            "git_emails": ["global"],
            "ssh_aliases": ["github-personal"],
            "remote_prefixes": ["https://github.com/acme/"],
            "gh_account": "acme",
            "status": "active",
        }
    },
    "unassigned_ssh_aliases": [],
}

PROFILE = {
    "schema_version": 1,
    "company": "personal",
    "bot": "Nick",
    "repos": [],
    "providers_allowed": ["openai-codex", "devin", "anthropic", "minimax-code"],
    "roles_needed": ["implement", "verify", "review", "chore"],
    "status": "active",
    "workspace_root": "/tmp/personal",
    "nano_brain_tags": ["company:personal"],
}

OMP_CONFIG = {
    "modelRoles": {
        "implement": "devin/claude-sonnet-5-6:high",
        "verify": "openai-codex/gpt-6.1-sol:high",
        "review": "openai-codex/gpt-6-astra:high",
        "chore": "minimax-code/MiniMax-M3.1-Flash:high",
    },
    "retry": {
        "fallbackChains": {
            "devin/*": [
                "openai-codex/gpt-6.1-sol:high",
                "anthropic/claude-sonnet-5-6:high",
            ],
            "openai-codex/*": [
                "devin/gpt-6-2-sol:high",
                "anthropic/claude-sonnet-5-6:high",
            ],
        }
    },
}


def clone(value):
    return copy.deepcopy(value)


SHARED_ALIASES = {
    "schema_version": 2,
    "unassigned_ssh_aliases": [],
    "shared_git_emails": {"nicknguyen@playpark.com": ["conductor", "playpark"]},
    "profiles": {
        "conductor": dict(ALIASES["profiles"]["personal"], git_emails=["nicknguyen@playpark.com"],
                          ssh_aliases=[], remote_prefixes=["https://github.com/hoainho/conductor-orca"],
                          gh_account="hoainho"),
        "playpark": dict(ALIASES["profiles"]["personal"], git_emails=["nicknguyen@playpark.com"],
                         ssh_aliases=[], remote_prefixes=[], gh_account=None),
    },
}


def item_472_policy(base="f8212b5237cdb1032324faecc06fed526d34440a"):
    return dict(PROFILE, schema_version=2, company="playpark", repos=[{
        "name": "azur-wp-local-382",
        "orca_repo": "id:75cbd68b-fad4-4b37-99f4-dda7296f76b3",
        "tests": {},
        "nano_brain_workspace": "playpark",
        "_item_472_destination": {
            "worktree": "conductor-9add659c-e160-4e47-961f-2e197294ac1d",
            "private_repo": "minimac-monitoring/wip-azur-wordpress",
            "url": "https://github.com/minimac-monitoring/wip-azur-wordpress.git",
            "read_only_base_ref": "refs/heads/branch/hoainho/conductor-9add659c-e160-4e47-961f-2e197294ac1d",
            "base_sha": base,
            "create_only_ref": "refs/heads/nick/azur-wp-472-fix1",
            "path_prefix": "zoey-feedback-1224/release-1226/",
        },
    }])


def usage(*rows):
    return {
        "reports": [
            {
                "provider": provider,
                "limits": [{"amount": {"remainingFraction": remaining},
                            "window": {"resetsAt": reset}}],
                "metadata": {"allowed": remaining > 0, "limitReached": remaining <= 0},
            }
            for provider, remaining, reset in rows
        ]
    }
