# Unattended trials and existing state

Use this guide for explicitly unattended work, the BeaverLoop inspection command, or a trial already managed by the local runner. For new work that can finish in the current agent session, return to [the skill](../SKILL.md).

## Select a runner

Use an explicitly selected installation throughout the task. For a uv tool installation, use `uv tool run --offline beaverloop` and check its path with `uv tool list --show-paths`. With a selected virtual environment, use its interpreter with `python -I -m self_improve`.

If no installation exists, the command below loads the latest public release in a temporary environment. It requires Git, Python 3.11 or later, and uv. Use PowerShell on Windows for inspection.

```sh
uv run --no-project --python ">=3.11" python -I -c "
import re, subprocess, sys
from urllib.request import Request, urlopen

releases = 'https://github.com/yuyongyan29-dev/beaverloop/releases'
try:
    with urlopen(releases + '/latest', timeout=15) as response:
        latest = response.geturl()
except OSError as error:
    sys.exit(f'Cannot read the latest BeaverLoop release: {error}')

match = re.fullmatch(re.escape(releases) + r'/tag/(v[0-9]+[.][0-9]+[.][0-9]+)', latest)
if not match:
    sys.exit(f'Cannot identify a public BeaverLoop release. See {releases}')
tag = match[1]
wheel = f'{releases}/download/{tag}/beaverloop-{tag[1:]}-py3-none-any.whl'
try:
    with urlopen(Request(wheel, method='HEAD'), timeout=15):
        pass
except OSError as error:
    sys.exit(f'Cannot verify the installable wheel for {tag}: {error}. See {releases}')
arguments = sys.argv[1:]
if arguments[:1] == ['install']:
    command = ['uv', 'tool', 'install', wheel, *arguments[1:]]
else:
    command = ['uv', 'tool', 'run', '--isolated', '--from', wheel, 'beaverloop', *arguments]
sys.exit(subprocess.call(command))
" inspect . --json
```

Run only the inventory to diagnose a committed project or entry file. It finds candidate checks without running project tests. Replace `inspect . --json` with `install` for an ongoing trial, or use `install --upgrade` for an existing installation. Read back the version and use the chosen executable throughout. For ongoing trials, sign into Codex CLI, Pi or Oh My Pi on macOS or Linux. Linux also requires the distribution's `/usr/bin/bwrap` and an ordinary user.

## Start and continue

- Start from the project with `beaverloop start --goal "Describe the outcome"`. Add a committed filename when edits must stay in that file. Set `--focus` to `frontend`, `backend`, `database` or `architecture` to prioritize an area, or `--focus structure` for verified Python complexity reductions. Use `--host pi` or `--host omp` when requested.
- Resume an existing trial with the original `--state` and use `status --summary` to locate its active checkout, goal, scope, saved results and stop reason. Run `configure --goal`, `configure --focus`, or `configure --host` for an intentional change, keeping the original scope and checks.
- For a different authorized scope, use `init --config` before `start`. To continue a runner-managed trial through Codex, review and enable BeaverLoop session hooks in Codex Hooks settings.

For a waiting trial, write a small offline check at the real entry point. Use known before and after results on test data. Keep the driver outside editable paths or freeze it in the check's `stdin`. With `"stdout": "PASS\n"` and `"inconclusive_exit": 77`, use exit 0 with `PASS` on success, exit 1 with a stable `FAIL ` line for a mismatch, and exit 77 with a setup explanation on standard error when unconfirmed.

Match the check's `on` to the original queued signal. Use `configure --add-check` for a selected-file trial or `configure --initial-config` with an explicit `allow` list for a whole-project trial. Confirm the recorded result in `status`.

## Review and stop

Read actual results in `status` and use `review <round>` to inspect saved diffs and evidence. Give a fresh reviewer the user objective and that output. Use `preview <round>` for visually comparable results and `accept <round>` or `reject <round> --reason <reason>` for review decisions. Use the active state directory for the current preview or export and the exact historical directory when reviewing an older round. Read back status after rejecting or changing a configuration. Pause with `stop`. Keep changes local unless the user separately authorizes an export, publication or release.
