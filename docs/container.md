# Container image

The publish workflow, [`.github/workflows/publish.yml`](https://github.com/estcarisimo/hartography/blob/main/.github/workflows/publish.yml), pushes
the image to `ghcr.io/estcarisimo/hartography`. Each push holds one manifest for `linux/amd64` and
`linux/arm64`. Docker picks the one that matches the host. A Raspberry Pi needs a 64-bit OS.

## Tags

| Tag | Points to | Moves |
| --- | --- | --- |
| `main` | The newest commit on `main` | Yes, on every push to `main` |
| `sha-<commit>` | One commit on `main`, by the first 7 characters of its hash | No |
| `<version>`, such as `0.1.0` | A release tag `v<version>` | No |
| `latest` | The release published last whose version has no suffix such as `.dev0` or `rc1` | Yes |

There is no release yet. Until the first one, only `main` and `sha-<commit>` exist, and
`docker pull ghcr.io/estcarisimo/hartography` without a tag fails. Pull requests never publish.

## Pin the image by its digest

A tag can move. The digest names one manifest and cannot change. `docker pull` prints the digest
on its `Digest:` line, and `docker image inspect` gives the full reference:

```bash
docker pull ghcr.io/estcarisimo/hartography:main
IMAGE=$(docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/estcarisimo/hartography:main)
echo "$IMAGE"
```

The output has the form `ghcr.io/estcarisimo/hartography@sha256:<64 hex digits>`. Use that
reference in place of a tag. The same digest works on `linux/amd64` and `linux/arm64`, because it
names the multi-arch manifest.

## The seccomp profile

Chromium's sandbox needs the seccomp profile [`security/seccomp-chromium.json`](https://github.com/estcarisimo/hartography/blob/main/security/seccomp-chromium.json)
on the host, because Docker reads it before the container starts. See
[Chromium sandbox](chromium-sandbox.md). The image holds a copy of the profile from the same
commit, at `/usr/share/hartography/seccomp-chromium.json`. Copy it out of the image you run:

```bash
docker run --rm --entrypoint cat "$IMAGE" /usr/share/hartography/seccomp-chromium.json > seccomp-chromium.json
docker run --rm --ipc=host --security-opt seccomp=seccomp-chromium.json "$IMAGE" doctor
```

The first command does not start Chromium, so it needs no profile. CI checks that the copy in the
image is the same file as `security/seccomp-chromium.json`.

## What CI checks

The `docker` check of every pull request builds the image on a native runner for each
architecture: `ubuntu-24.04` for `linux/amd64` and `ubuntu-24.04-arm` for `linux/arm64`. Both runs
start Chromium with `doctor`, capture `example.com`, write its report without a network, and look
up organizations with CAIDA's data when CAIDA can be reached.

The offline checks are in [`.github/scripts/check-image.sh`](https://github.com/estcarisimo/hartography/blob/main/.github/scripts/check-image.sh).
They include that no file in the image has the name of a CAIDA dataset and that `/cache` is
empty. CAIDA's terms do not allow redistribution of its data, so the image downloads it at run
time into the `/cache` volume.

The publish workflow builds each architecture once and pushes it by digest, without a tag. It
pulls that digest back and runs `check-image.sh` on it. Only when both architectures pass does it
write the multi-arch manifest and its tags. A version tag must point to a commit on `main` and
name the version in `pyproject.toml`. An image that fails its checks stays in GHCR without a tag.

The publish workflow also writes a build provenance attestation for each manifest it tags, with
[`actions/attest`](https://github.com/actions/attest). GitHub stores it with the repository's
attestations, not in GHCR, and the summary of the publish run links to it.

