# TLS probes and certificates

After the page has loaded, `hartography capture` makes its own TLS handshakes with the page's HTTPS
servers. It connects to the address that Chromium used. The handshakes show who issued each
certificate, when it expires, whether it is valid, and which TLS versions the server accepts.

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `--no-tls-probe` | off | Do not open extra TLS connections to the page's HTTPS servers |
| `--tls-timeout` | 5 | Seconds to wait for each connection and each handshake |

You cannot use the two options together.

```bash
# Do not open extra TLS connections to the page's servers
hartography capture example.com -o out --force --no-tls-probe

# Wait longer for servers that are slow to answer
hartography capture example.com -o out --force --tls-timeout 10
```

## Connections to the page's servers

Each server gets one to three more TCP connections from your address, one after the other:

1. A handshake that offers TLS 1.2 and TLS 1.3 and validates the certificate.
2. If validation fails, a handshake that accepts any certificate. It reads the details of the
   certificate, which is still reported as invalid.
3. If the server chose TLS 1.3, a handshake that offers only TLS 1.2.

Hartography sends no HTTP request over these connections. Anyone on the path can read the host name,
because TLS sends it in clear text (SNI).

Hartography probes a server in two cases:

- Chromium connected to it.
- Chromium rejected its certificate or failed the TLS handshake. The HAR then has no address for the
  server, so Hartography asks the system's resolver for one, even with `--no-dns`.

Hartography does not probe the servers of other failed requests, such as blocked ones. It skips a host
name that TLS cannot send, such as `a..com`, and logs a warning. It does not retry a probe, so one
dropped connection counts as a failure.

## Chromium's results and the probe's results

A server may choose another certificate or TLS version for another client, so the two results can
differ. Hartography never fills one from the other.

| Source | Table | Summary |
| --- | --- | --- |
| Chromium | `TLS` and `ISSUER` | `tls` |
| Hartography's handshake | `PROBE` | `tls_probes` |

## The `PROBE` column

| `PROBE` | Meaning |
| --- | --- |
| `valid, 73d left` | The chain leads to the trust store, the certificate covers the host, and it expires in 73 days |
| `expired`, `not_yet_valid` | A certificate of the chain is outside its validity dates |
| `self_signed` | The server's certificate signs itself |
| `unknown_issuer` | The chain does not lead to the trust store |
| `name_mismatch` | The certificate does not cover the host name |
| `other` | OpenSSL reported another error; `validation.message` in the summary has its text |
| `connection_refused`, `timeout`, `handshake_failure`, `unreachable`, `name_resolution_failed` | The probe did not complete; `detail` in the summary has the error |
| `malformed_certificate` | The server sent a certificate that could not be read |
| `-` | Not probed |

OpenSSL stops at the first problem, so a certificate with several problems shows one. A host probed
on several ports shows its first result and the number of other results, such as `+1`.

A failed probe does not fail the capture. The `Probes:` line under the tables counts the failed
probes and names the trust store.

## Fields in the summary

Each host has a `tls_probes` list with one entry per port:

| Field | Contents |
| --- | --- |
| `source` | Always `hartography-handshake` |
| `host`, `port`, `ip` | The server, and the address that was probed |
| `outcome` | `completed`, or the reason the probe failed. A completed probe can have an invalid certificate |
| `detail` | Error text of a failed probe |
| `protocol` | TLS version that the server chose when offered TLS 1.2 and TLS 1.3 |
| `accepts_tls_1_2`, `accepts_tls_1_3` | `true`, `false`, or `null` if the probe could not tell |
| `tls_1_2_detail` | Error text of the handshake that offered only TLS 1.2, if it failed |
| `certificate` | `subject`, `issuer`, `issuer_organization`, `valid_from`, `valid_to`, `days_until_expiry` and `san_count`, also for an invalid certificate |
| `validation` | `valid`, `failure` and `message` |

`days_until_expiry` counts from the start of the capture. `san_count` is the number of subject
alternative name entries. `accepts_tls_1_2` is `false` only if the server refused that version.
`accepts_tls_1_3` is `false` if the server refused it or chose TLS 1.2 when offered both.
When `outcome` is `malformed_certificate`, `validation` is OpenSSL's verdict and `certificate` is
`null`.

The top-level `tls_probes` has `source`, `trust_store`, `timeout`, `reference_time`, and `outcomes`,
which counts how the probes ended. With `--no-tls-probe`, both `tls_probes` fields are `null`.

## Trust store

Hartography checks certificates against OpenSSL's default trust store, which is normally the
operating system's CA bundle. `SSL_CERT_FILE` and `SSL_CERT_DIR` change it. Chromium has its own
root store and stricter rules, so the two can disagree. Hartography does not check revocation.

If the trust store is empty, the command exits with code 1 before it loads the page, unless you pass
`--no-tls-probe`.
