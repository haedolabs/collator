# Signed source packs

Source packs supply searchable, read-only [reference editions](../README.md). One download can serve several workspaces. The originals and reading copies stay on this computer. Selecting a pack changes the chosen workspace’s references, leaving its evidence and the other workspaces unchanged.

A publisher supplies a catalog, a detached signature and a public key. Confirm the key fingerprint through an independent trusted channel before the first import. Only a person can establish trust, authorize a bundle or approve a plan. Use the same Collator settings directory in the terminal and the client that will use the packs.

## Getting a bundle

The names below are examples. No remote repository is enabled by default.

```sh
bin/collator data-sources packs trust --catalog catalog.json --signature catalog.sig --key publisher.pem
bin/collator data-sources packs list -w WORKSPACE --query trees --json
bin/collator data-sources packs plan plants -w WORKSPACE --json
bin/collator data-sources packs inspect PLAN -w WORKSPACE
bin/collator data-sources packs approve PLAN -w WORKSPACE
bin/collator data-sources packs apply PLAN -w WORKSPACE --json
bin/collator data-sources packs status JOB -w WORKSPACE --json
```

Replace PLAN and JOB with the returned identifiers. A plan shows the edition hashes, items, source dates, omissions, rights, compressed and unpacked sizes and the existing selections that would be replaced. Use the same client connection that created the plan to apply it and follow the job. A person can inspect and authorize an assistant's plan separately from the terminal. Start an authorized plan within 30 minutes. The signed catalog must remain current until publication, even on longer transfers. Repeating apply on one plan returns that job.

To allow ongoing changes to a particular bundle in one workspace, use `data-sources packs permit plants --max-bytes 5000000 -w WORKSPACE`. The limit applies to the full compressed size per operation, even if some files are cached. Permission covers install, update, rollback, restore and detach for the exact imported catalog. Anyone with management access to that workspace can use this permission. A new catalog needs new permission. To remove the recurring grant use `data-sources packs revoke plants -w WORKSPACE`. To cancel a particular plan or unfinished job, use `data-sources packs status JOB --cancel -w WORKSPACE` in the initiating client. Cancellation does not undo completed jobs. A separate one-time approval remains valid until it is used, cancelled or expires.

A job downloads missing editions in the background and checks every file against its fingerprint. An existing edition with a conflicting manifest is refused. The complete set of verified editions and the workspace selection are saved together after a final check of authorization, expiry, workspace identity and earlier pins. A failed job leaves the prior selection in place. Make a new plan to retry. Completely verified editions can be reused from staging, while a partial file is downloaded again. A job abandoned by a stopped process reports a failure after 30 seconds when checked.

A plan verifies each unregistered cached edition before treating it as reusable. If a payload is missing or damaged, the preview includes the required transfer and names the edition in `repairs`. The worker sets aside that cache folder beside the managed editions, then fetches and verifies the exact signed pack before publishing it. The damaged copy is preserved for inspection. A failed repair leaves existing selections and unrelated cache objects unchanged; preview a new plan to retry. A damaged registered edition is reported but never moved automatically, since another workspace may still reference it.

## Changing versions

- Use `plan plants --action update` for the newest version in the local catalog. Import an updated signed catalog first when necessary. An update never changes a second workspace's pins.
- Use `plan plants --action rollback --edition spring` for an older version still offered by the publisher.
- Use `plan plants --action restore --edition spring --fingerprint HASH` to recover an exact selection. Keep the plan receipt. For one target the fingerprint is the manifest SHA-256 and you can give the exact collection@edition from a backup instead of the version label. For several, it is the SHA-256 of the UTF-8 JSON map from edition IDs to manifest hashes, sorted by key with no extra whitespace. This operation cannot restore a workspace backup.
- Use `plan plants --action detach` to remove these reference selections. The verified files remain available on disk. Manual folder registration and selection remain available through `data-sources add`, `attach` and `detach`.
- After any plan, authorize and apply it, then wait for `completed` before relying on its references. Check a known reference with `data-sources search oak -w WORKSPACE` and `data-sources show trees@spring 1`.

## Publishing format

The catalog is UTF-8 JSON. Sign its exact bytes with a publisher-controlled signing key using OpenSSL's SHA-256 detached signature format and distribute the corresponding PEM public key separately. The importer verifies with `openssl dgst -sha256 -verify`. The operator pins the key at first trust. A subsequent import must use that same key, a strictly increasing sequence, and an expiry in the future in Unix seconds. Reimporting the identical document is allowed. The importer retains the verified document and its hash in trusted local configuration. Protect this folder as carefully as the workspace. There is no unattended key rotation or remote catalog refresh.

A format 1 catalog has the following shape. Replace the example hashes, sizes, dates, locations and use statements with values verified for each artifact before signing.

```json
{
  "format": 1,
  "sequence": 7,
  "expires": 1893456000,
  "bundles": [{
    "id": "plants",
    "name": "Field guide",
    "scope": "Tree survey",
    "omissions": "No historical pictures",
    "versions": [{
      "edition": "spring",
      "targets": [{
        "id": "trees@spring",
        "url": "https://example.org/trees-spring.zip",
        "bytes": 12345,
        "unpacked_bytes": 32000,
        "sha256": "ARCHIVE_SHA256",
        "manifest_sha256": "MANIFEST_SHA256",
        "entries": 12,
        "rights": "Publisher's statement of terms and attribution",
        "source_date": "2026-03-01",
        "redistribution": true,
        "assistant_use": true
      }]
    }]
  }]
}
```

List versions newest first. Each version supplies one to 32 complete editions, one per collection. Keep collections disjoint between bundles. For a continuing collection keep old versions available for rollback and exact restore. An edition ID permanently names one manifest. Republishing different bytes under that edition may prevent installation. Keep the stable IDs and order of targets within the catalog. Set both permissions only after checking all source and derivative rights, intended uses, privacy and notices. The client rejects missing or false declarations. A signature authenticates the publisher's statement and bytes. It cannot determine the legal status of a work.

A target is a classic ZIP containing a format 1 `manifest.json` at its root and exactly the original and text files it references. Optional `NOTICE.txt` and `manifest.sha256` are allowed. Use only regular files, no directory entries, symlinks, ZIP comments or prebuilt indexes. Use short relative paths with ASCII letters, digits, underscores, periods and hyphens. The unpacked size is the sum of all file lengths. Text copies must be UTF-8 TXT. Original files may be UTF-8 TXT, CSV, TSV, JSON or a restricted subset of static HTML. No scripts, forms, images, external assets or active documents are accepted. Limit each ZIP to 512 MiB compressed, 2 GiB unpacked, 50,000 members, 64 MiB for the manifest and 128 MiB for any single member. Split large archives into smaller editions.

Use the final HTTPS endpoint. Redirects are refused. A signed absolute local file URI is also supported for offline delivery and tests. Catalog browsing is local. An HTTPS request exposes the selected asset and network address to the publisher. No query or workspace record is sent with it. The client model may receive selected passages through its assistant connection.
