# Security

## Reporting a problem

Please report a security problem privately: on this repository's **Security** tab, choose **Report a vulnerability**
([open the form](https://github.com/Stonefletcher-Productions-LLC/Fletchery/security/advisories/new)). Only the
maintainers can read it. Do not open a public issue or pull request for it.

Say which part is affected (the backend, the portal, the machine worker, the local runner, the window), the version or
commit, what someone could do with it, and the steps that show it on a test setup. Leave out real keys, tokens and
other people's data.

## What is covered

The newest code on `main`. Fixes go there; there are no older supported versions.

## What to know before you run it

- Fletchery acts with the GitHub sign-in of the Windows account it runs under. Anyone who can run programs in that
  account can use its buttons.
- The portal is meant for a private Tailscale network. Do not publish its port to the internet.
- The local runner runs a repository's workflows on your PC as you. Read the warning in
  [runner/README.md](runner/README.md) first.
- What writes to GitHub or restarts machines without a press is off until your profile turns it on. See the Security
  section of [docs/DESIGN.md](docs/DESIGN.md).
