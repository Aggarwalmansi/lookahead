# Releasing

Releases are published by `.github/workflows/release.yml` when a `v*` tag is
pushed. Publishing uses PyPI **trusted publishing** (OIDC), so no API tokens
exist anywhere.

The workflow runs four jobs in order:

1. **build**: checks that the tag matches `__version__`, builds the sdist
   and wheel, and smoke-tests the wheel on the fixture logs.
2. **testpypi**: publishes to test.pypi.org.
3. **verify-testpypi**: runs `pipx install lookahead-agent==<version>` from
   TestPyPI (dependencies come from PyPI), then runs `lookahead version` and
   `lookahead profile` on the fixture logs.
4. **pypi**: publishes to pypi.org.

## One-time setup (repository owner)

1. On https://pypi.org, sign in and open *Your account → Publishing → Add
   a new pending publisher → GitHub*, then enter:
   - PyPI project name: `lookahead-agent`
   - Owner: `Aggarwalmansi`
   - Repository name: `lookahead`
   - Workflow name: `release.yml`
   - Environment name: `pypi`
2. Do the same on https://test.pypi.org (it needs its own account), with
   environment name `testpypi`.
3. On GitHub, open *repo Settings → Environments* and create `testpypi` and
   `pypi`. Optionally add yourself as a required reviewer on `pypi`, so the
   final upload waits for a click.

## Cutting a release

1. Bump `__version__` in `src/lookahead/__init__.py` and add a
   `CHANGELOG.md` section, then commit.
2. Run `git tag v<version>` and `git push origin v<version>`.
3. Watch the *Release* workflow.

Version numbers cannot be reused on PyPI, even after a release is deleted.
