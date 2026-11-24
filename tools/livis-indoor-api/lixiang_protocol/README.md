# Upstream protocol sources

These modules were extracted from [C3H3-AI/ha-lixiang](https://github.com/C3H3-AI/ha-lixiang), version 1.7.1, commit `24887e4866a5705a4b69fee9243c5ef336e032a8`. Their MIT license is reproduced in `LICENSE`.

The standalone adaptation replaces the Home Assistant exception base with `RuntimeError`, disables automatic retries of vehicle-command POSTs, substitutes the existing `cryptography` Ed25519 implementation for PyNaCl, and provides minimal Python 3.9 compatibility for the existing host-side tests. The container itself uses Python 3.12. Livis uses only the non-ONE VSS and `cmd/send` paths. Other integration/UI modules are not included.
