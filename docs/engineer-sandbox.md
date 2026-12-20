# Engineer sandbox

Omega runs Tirion in `state/crew/<job>/engineer/work`, never in the source tree.
An empty Git repository (no templates or history) stops workspace discovery at the
copy instead of selecting the enclosing Night Shift checkout. `.git` is excluded
from the patch. The engineer requires OS write confinement; it does not fall back
to an unrestricted command.

## Why two lock locations matter

With only `HOME` passed to the original `CommandSubagentRunner`, `tirion --version`
returned `tirion 0.5.0.983+a793bae22837`. The original live job recorded:

```text
tool error: could not open storage-admission lock /Users/soham/.tirion/workspaces/.tirion-storage-admission.turnstile.lock in scope /Users/soham/.tirion/workspaces: Operation not permitted (os error 1); this process may not write this storage; check the owner and mode of the Tirion home, or set `TIRION_HOME` to one it can write
```

In a fresh temporary workspace, `tirion -p "Reply READY" --format result-json
--timeout 60 --prompt-permission-mode fail-on-ask` exited 1 before any model step:

```text
tool error: could not create ~/.tirion/workspaces/engineer-repro-fpebtm-6c0e39506f67c3319243a277ea8ccad8, where Tirion keeps its files: Operation not permitted (os error 1); check that your account can reach it and that no other account can change it
```

The outer session sandbox also restricted writes. Omega 1.5.0 defaults shell
confinement to off, so the old policy alone does not establish which layer denied
the original lock. The new policy explicitly requires confinement.

## Model selection

The headless sandbox cannot rely on saved model defaults or environment API keys.
The engineer pins `chatgpt/gpt-6.2-sol`, which works with the existing ChatGPT
sign-in. A night plan can override both values with `engineer_model` at the top
level or under `limits`; the `limits` value wins if both are set.

## Grants

- Writable: the work copy, Omega's private temporary directory and a fresh
  `engineer/tirion-state-*` directory removed after the run (including retries).
  On macOS real Tirion also needs `~/Library/Application Support/Tirion/runtime/file-mutation-leases-v1`
  for cross-process edit locks. Redirecting both homes allowed a model response
  but still failed to open `workspace-turnstile-*.lock` there. No other part of
  the host Tirion home or Application Support is granted write access.
- `inheritEnv: false`: Omega supplies `PATH` and private `TMPDIR`, `TMP`, `TEMP`.
  Both `HOME` and `TIRION_HOME` point to the private state directory.
  `TIRION_SETTINGS_PATH` selects the user's `config/user-settings.toml` under
  the original Tirion home (`TIRION_HOME` or `~/.tirion`). A link to that home's
  `auth/accounts` lets Tirion read the existing OAuth sign-in without copying
  credentials or granting writes to the target. Host reads are not generally
  isolated. Renew an expired sign-in outside the sandbox.
- Real Tirion: Omega's egress proxy permits only `chatgpt.com` on TCP port 443
  for the OpenAI Codex model. This limits hosts and ports, not URL paths or
  which child uses the proxy. No `--allow-network`; approvals fail closed.
  Fake Tirion gets no network, account link or macOS lease grant. Unsupported
  confinement or egress policies fail rather than allowing unrestricted access.

On macOS launch crew from a normal terminal: nesting `sandbox-exec` inside an
existing Seatbelt sandbox can fail with `sandbox_apply: Operation not permitted`.
