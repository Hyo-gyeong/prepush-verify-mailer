# prepush-verify-mailer

**English** | [한국어](README.ko.md)

A Claude Code plugin that checks for leaked secrets, syntax errors and failing tests right before `git push`, then emails you the result through Gmail.

## Install

```
/plugin marketplace add Hyo-gyeong/prepush-verify-mailer
/plugin install prepush-verify-mailer@prepush-verify-mailer
```

Requires Python 3 (the `python` command). No third-party packages.

## Gmail setup (for email notifications)

1. Turn on 2-step verification for your Google account.
2. Create an app password (16 characters). It is not your account password: it only sends mail and can be revoked at any time.
3. Set the environment variables below. Never put them in code or in the repository.

| Variable | Description | Default |
|---|---|---|
| `GMAIL_USER` | Sender Gmail address | none |
| `GMAIL_APP_PASSWORD` | App password | none |
| `NOTIFY_TO` | Recipient address | `GMAIL_USER` |
| `PUSHGUARD_MAIL` | `each` (per push) / `daily` (daily summary) / `off` | `each` |
| `PUSHGUARD_MODE` | `mixed` / `strict` (warnings also block) / `warn` (never block) | `mixed` |
| `PUSHGUARD_TEST_CMD` | Test command to run (e.g. `pytest -q`) | none |
| `PUSHGUARD_MAX_MB` | Large-file warning threshold | `5` |
| `PUSHGUARD_DEPLOY_PATTERN` | Regex for extra commands to verify (e.g. `npm run deploy`) | none |
| `PUSHGUARD_HOME` | Where logs and cache are stored | `~/.push-guard` |

Mails are sent as styled HTML (inline CSS, safe for Gmail) with a plain-text fallback. The body contains only the repository, branch, commit hash and check results. It never includes secret values or file contents.

## How it works

When Claude tries to run `git push`, a `PreToolUse` hook verifies first.

| Severity | Checks | Result |
|---|---|---|
| Block | Sensitive files (`.env`, `*.pem`, `*.key`, `credentials.json`, ...), key/token patterns, `.py`/`.json` syntax errors, test failures | Push is cancelled; the reason and a recommended fix are returned to Claude |
| Warn | Large files, uncommitted changes | Push proceeds; a warning is shown |

- **Result cache**: a commit that already passed is not re-verified and no mail is sent again.
- **Daily summary**: with `PUSHGUARD_MAIL=daily`, the first session of a new day sends one mail covering the previous results.
- **Audit log**: every verification, including `--no-verify` attempts, is recorded in `audit.jsonl`.
- **Dry run**: `python scripts/pushguard.py verify --dry` only checks, with no mail, cache or log.

## Pushing from a terminal

To also verify pushes made outside Claude, install the git hook:

```
python scripts/pushguard.py install-git-hook
```

## Limitations

- Secret detection is regex-based, so it can miss secrets or raise false alarms.
- `--no-verify` bypasses only git's own hooks. This plugin still runs and records the attempt, but pushes made outside Claude are verified only if you install the git hook.
- The daily summary is sent when a session starts; there is no separate scheduler.
