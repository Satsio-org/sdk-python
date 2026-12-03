# Releasing `satsio`

Releases go to PyPI from GitHub Actions. You push a version tag, and
[`release.yml`](.github/workflows/release.yml) tests, builds and publishes it,
then creates a GitHub release with notes made from the merged pull requests
and the built files attached.

No PyPI token is stored anywhere. The workflow signs in to PyPI with
**trusted publishing**: PyPI checks that the request comes from this repo's
`release.yml`, and nothing else can publish. Each upload also gets a
**provenance attestation** on PyPI, which shows users which commit and
workflow built it.

## Versions

We follow semver, written the way PyPI wants it (PEP 440). While the version
is `0.x`:

- `0.x.y` → `0.x.(y+1)`: fixes, and new methods or fields.
- `0.x` → `0.(x+1).0`: anything that can break a user's code, such as a
  renamed method, a changed type or a removed field.

Move to `1.0.0` once the external API is live on production and the SDK has
been used against it for a while. After `1.0.0`, a breaking change means a new
major version.

A pre-release is written `0.2.0rc1` (also `a1`, `b1`), with the tag
`v0.2.0rc1`. It is published to PyPI and marked as a pre-release on GitHub.
`pip install satsio` skips it; install one with `pip install --pre satsio` or
`pip install satsio==0.2.0rc1`.

## One-time setup

Do these once, in this order.

1. **PyPI account.** Use an account with 2FA on. Add the other people who
   may manage the project as owners once it exists.
2. **Pending publisher.** PyPI can trust the workflow before the project
   exists, so the first release needs no token either. On pypi.org, open
   *Your account*, then *Publishing*, and add a GitHub publisher: PyPI
   project name `satsio`, owner `Satsio-org`, repository `sdk-python`,
   workflow `release.yml`, environment left empty. The first release creates
   the project, and the pending publisher becomes its trusted publisher.
3. **Delete stray tokens.** An account-wide API token is not needed for any
   of this. If you made one, delete it on the account's *API tokens* page.
4. **Protect tags.** In the GitHub repo settings, add a tag ruleset for `v*`
   so that only maintainers can create these tags. A pushed tag is a release.

A pending publisher does not reserve the name: until the first release,
another account could still take `satsio`.

## Each release

1. Make sure CI is green on `main`.
2. If the release touches signing, streams or money handling, run the SDK
   once against the API with a read-only key.
3. Set the new `version` in `pyproject.toml`, commit it, then tag that commit
   with the same version and push both:

   ```bash
   git switch main && git pull
   # edit pyproject.toml: version = "0.1.1"
   git commit -am "chore: release v0.1.1"
   git tag v0.1.1
   git push origin main v0.1.1
   ```

4. Watch the *Release* run in GitHub Actions. When it is green, the version
   is on PyPI and on the repo's Releases page.

If the tag does not match the `version` in `pyproject.toml`, the workflow
stops before publishing.

## When a release is bad

A version number can be uploaded to PyPI only once, even after it is deleted.
Deleting a release also breaks anyone who pinned it, so avoid it.

1. Fix the bug and release the next patch version.
2. On PyPI, **yank** the bad version (the project's *Manage* page, then the
   version's *Options*), with a reason such as "broken withdraw signing; use
   0.2.1". pip then skips it unless someone pins exactly that version.

If *publish* passed but *github-release* failed, don't rerun the whole
workflow, because the upload would now fail. Rerun only the failed job, or
create the release by hand: `gh release create vX.Y.Z --generate-notes`.

## Before the first public release

- The external API must be live where `DEFAULT_URL` points. On 2026-12-03,
  `https://api.satsio.com/api/v1/ext/time` answered 404.
- Make this repo public. The PyPI page links to it, and its examples are
  linked from the README.
- Link the SDK from the API docs at `/api/v1/ext/docs`.
