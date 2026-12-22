# Chromium sandbox, seccomp and AppArmor

Hartography always starts Chromium with its sandbox on, and there is no option to turn it off. If
the sandbox cannot start, the capture fails instead of running without it. The sandbox needs a
non-root user that may create user namespaces. `hartography doctor` shows whether it starts on a
host.

## Docker

The default seccomp profile blocks user namespaces. Pass
[`security/seccomp-chromium.json`](https://github.com/estcarisimo/hartography/blob/main/security/seccomp-chromium.json), as in
[Docker Usage](https://github.com/estcarisimo/hartography/blob/main/README.md#-docker-usage). The image holds the same file at
`/usr/share/hartography/seccomp-chromium.json`, so you can copy it out without a clone; see
[Container image](container.md#the-seccomp-profile). It is Docker's default profile
([moby/profiles `seccomp/v0.3.0`](https://github.com/moby/profiles/blob/seccomp/v0.3.0/seccomp/default.json))
plus one rule that allows `clone` and `unshare`.

## Ubuntu 23.10 and later, without Docker

AppArmor restricts user namespaces. Install the profile that allows them for Playwright's Chromium
only. Without a clone, download the profile of the installed version first:

```bash
curl -fsSLo security/apparmor-chromium --create-dirs \
  "https://raw.githubusercontent.com/estcarisimo/hartography/v$(hartography --version | cut -d' ' -f2)/security/apparmor-chromium"
```

Then install it:

```bash
sudo cp security/apparmor-chromium /etc/apparmor.d/hartography-chromium
sudo apparmor_parser --replace /etc/apparmor.d/hartography-chromium
```

The profile matches Playwright's default download directory, `~/.cache/ms-playwright`. Edit its
path if you set `PLAYWRIGHT_BROWSERS_PATH`.
