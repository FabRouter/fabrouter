# Contributing to FabRouter

Thanks for helping agents get real parts made.

## Developer Certificate of Origin (DCO)
Every commit must be signed off, certifying you wrote it or have the right to submit it under Apache-2.0
(see https://developercertificate.org):

    git commit -s -m "Add motor mount template"

This adds `Signed-off-by: Your Name <you@example.com>`. PRs without sign-off can't be merged.

## What helps most
- **Templates:** parametric parts with process rules enforced (`parts/`). Each needs `DEFAULTS`, `META`, `make()`, rule checks that raise `ValueError` with a fix hint, and a test.
- **Checker rules:** advisory only, never modify geometry. Return `{code, severity, message, fix}`.
- **Makers directory (`makers.json`):** public, verifiable info only, with a source link. No affiliate links without disclosure.

## Ground rules
- Checks are advice; design responsibility stays with the user.
- No scraping or automated ordering against a service's terms.
- Never log files, names or contact details in the demand log.

## Dev setup
    python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
    .venv/bin/python -m pytest -q
