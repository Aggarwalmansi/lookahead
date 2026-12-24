# Security

## Reporting a vulnerability

Please do not open a public issue. Use **Report a vulnerability** on the
[Security tab](https://github.com/Aggarwalmansi/lookahead/security) of this
repository, with the version, the steps and what you observed. Leave out real
secrets.

This is a research project maintained by one person, so replies are best
effort. Only the latest release gets fixes.

## What counts

- A speculative call that writes, sends data to a host that is not
  allowlisted, or carries a secret or attacker-chosen text.
- A stale or wrong result served as a hit.
- An unsafe command classified as E0 or E1.
- Trace files that contain prompts, file contents or tool output.

Known limits are in the [safety model](docs/safety.md) and the
[non-leak argument](docs/security/non_leak.md).
