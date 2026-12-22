# Releasing to PyPI and GHCR

A release is a `v<version>` tag on `main`. Pushing the tag starts two workflows:

| Workflow | What it publishes |
| --- | --- |
| [`publish.yml`](https://github.com/estcarisimo/hartography/blob/main/.github/workflows/publish.yml) | The image, tagged `<version>`, and `latest` when the version has no suffix |
| [`pypi.yml`](https://github.com/estcarisimo/hartography/blob/main/.github/workflows/pypi.yml) | The sdist and the wheel, on PyPI |

Both workflows run [`check-release-tag.sh`](https://github.com/estcarisimo/hartography/blob/main/.github/scripts/check-release-tag.sh)
first. It stops the release unless the tag points to a commit on `main` and names the version in
`pyproject.toml`. The two workflows do not wait for each other, so one can succeed while the
other fails.

## Settings that must exist

On PyPI, a trusted publisher for the project `hartography`. Before the first release the project
does not exist yet, so add it under **Publishing > Add a new pending publisher**. The first upload
creates the project. The publisher has these values:

| Field | Value |
| --- | --- |
| Owner | `estcarisimo` |
| Repository | `hartography` |
| Workflow | `pypi.yml` |
| Environment | `pypi` |

In the repository's **Settings > Environments**, an environment named `pypi`. Under
**Deployment branches and tags**, choose **Selected branches and tags** and add the tag rule `v*`.
PyPI checks the workflow file and the environment, not the ref, so this rule keeps a run from a
branch out of the environment. A required reviewer is optional. With one, the upload waits until
that person approves it on the run's page.

The `protect-version-tags` ruleset lets only admins create, move or delete a `v*` tag.

For a trial upload to TestPyPI, add a pending publisher on test.pypi.org with the same values and
the environment `testpypi`. Create that environment in the repository too, restricted to the
branch `main`.

## Cut a release

1. Open a pull request that sets the version in `pyproject.toml`, `CITATION.cff` and the BibTeX
   entry of the README. In `CITATION.cff`, set `date-released` too. In `CHANGELOG.md`, move the
   bullets under `[Unreleased]` to a `## [<version>] - <YYYY-MM-DD>` section. Merge the pull
   request.
2. Tag the merge commit and push the tag:

   ```bash
   git fetch origin
   git tag -a v0.1.0 origin/main -m "Hartography 0.1.0"
   git push origin v0.1.0
   ```

3. Wait for both workflows in the **Actions** tab. With a required reviewer on `pypi`, approve the
   `pypi` job.
4. Check what was published:

   ```bash
   uvx hartography@0.1.0 --version
   docker pull ghcr.io/estcarisimo/hartography:0.1.0
   ```

## When a run fails

PyPI never accepts the same version twice, even after you delete it. If the upload fails before it
reaches PyPI, re-run the failed jobs from the run's page. If a broken package reached PyPI, release
a new version.

`publish.yml` tags an image only after its checks pass, so you can re-run it.

## Trial upload to TestPyPI

Run **Actions > Publish package > Run workflow** on `main`. The run builds `main`, runs the same
checks as a release, and uploads the version in `pyproject.toml` to TestPyPI. TestPyPI also
refuses a version it already has.
