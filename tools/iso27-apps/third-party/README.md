# Ming Tea exact npm notice supplement

The C02 compressed ISO audit identified 16 dependency instances lacking a
separate license/notice file at their npm package root. Every instance was
matched to its installed version and npm lock path. Every published npm
tarball was read from the official HTTPS registry and verified against the
lockfile SHA-512 before investigating its license material.

The manifest records 14 complete license texts and 2 unresolved declarations.
Three of the 14 already include the complete license in their published
README; the audit's filename rule missed these. The supplement copies their
verbatim license section. The eight Pi packages and three AWS packages use
the verbatim license from their exact verified official source revisions.

The remaining two instances are explicitly marked `requires_review=true`:

- `proxy-agent-negotiate@1.1.0` declares MIT but the exact published tarball
  and corresponding official package source have no full license text.
- `standardwebhooks@1.3.0` declares MIT, while the exact official repository's
  root LICENSE is Apache-2.0. The package-specific text was not located.
  The repository license is retained under LICENSE.repository, alongside
  NOTICE.upstream explaining the differing scope of those declarations.

For both cases the exact published and upstream package manifests are
preserved as separate files. These evidence copies do not replace
package.json or reconstruct license or copyright text. The accompanying
NOTICE.upstream records the declaration and unresolved question. A notice
file's presence alone does not clear either review item.

## Offline isolated packaging

After npm ci succeeds in the ordinary, unprivileged DEB staging tree:

    python3 -IB /absolute/path/third-party/install-notices.py "$agent"
    python3 -IB /absolute/path/third-party/install-notices.py "$agent" --check

Here `$agent` is the absolute staging directory ending in
`data/usr/lib/ming-tea`, with the production package-lock.json and node_modules
already present. Make the full third-party directory, including texts,
evidence and manifest.json, available to the package builder. No network
requests or npm lifecycle scripts occur during notice installation.

The script checks exact lock integrity values, resolved npm artifact URLs,
installed package name/version/license declarations and every notice byte
digest before writing. It does not overwrite a different existing file.
The readback emits a JSON summary, including the two package names requiring
review; publication authorization remains explicitly false.

The manifest distinguishes official registry provenance claims from
independent signature verification. Subject SHA-512 binding was checked
where provenance was supplied, but its Sigstore signature was not
independently verified. AWS npm records have no gitHead or provenance, so
their official source commits are tied to the exact package version,
repository history and publication time. This evidence is an engineering
inventory, not a conclusion about distribution authorization.
