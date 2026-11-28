# tools/ruby — vendored, unmodified

Copied byte-for-byte from **GitHubSecurityLab/ruby-unsafe-deserialization** (MIT, see `LICENSE`),
commit `8c66d0e31d000bb07ac5a50c575cf0ffec510bba` (2024-10-17), same directory layout:

| File | SHA-256 |
|---|---|
| `marshal/3.2.4/marshal-rce-ruby-3.2.4.rb` | `3481209b024826a58f9e3024e5898b9f7b6a1aeecc2067ed34599552521fc7ab` |
| `marshal/3.4-rc/marshal-rce-ruby-3.4-rc.rb` | `f188819e84367f1c28b98d45870cd204c7661d740e7fc852a469c2b37734ed86` |
| `LICENSE` | `16192ff055e417c82e5edc2d32b811e7d11d9150b237b4332e38e43934a95a26` |

## How EthicalQuoc uses them (`Analyze/payloadMutation.py` `_mutate_ruby_marshal_oob`)

The files on disk are never edited. For each script the tool reads it, replaces **only** the
`url = "..."` line in an in-memory copy with the vector's OOB callback
(`<token>.<oob_domain>/x.rz`), runs it with `ruby -ruri -` (script on stdin; `-ruri` because
Ruby >= 3.3.1 no longer loads `URI` by default and the 3.2.4 script assumes it), and keeps only
the **first hex line** = the *detection* gadget chain. The RCE chain the 3.4-rc script also
prints is discarded. Every `Marshal.load` in the scripts is commented out upstream, so
generating a payload never fires the gadget on the scanner machine.

## Observed coverage (tested 2026-11-28, official `ruby:*-slim` images, DNS callback)

| Chain | 2.7.8 | 3.0.7 | 3.1.7 | 3.2.4 | 3.2.11 | 3.3.14 | 3.4.13 |
|---|---|---|---|---|---|---|---|
| `3.2.4` | – | – | – | ✔ | ✔ | – | – |
| `3.4-rc` | – | – | – | ✔ | ✔ | ✔ (needs `net/http` loaded) | – |

No file was created on the target during any load (the outbound HTTPS fetch fails, so the
chain stops before the Bundler cache folder step). Payloads generated with Ruby 2.7, 3.1 and
3.4 all fired on 3.2.11, so the scanner's own Ruby version does not matter.
