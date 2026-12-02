# ERPNext Object Storage Integration

Object storage for Frappe / ERPNext v16 attachments, attachment archives, and backup artifacts, with a single-screen International Alibaba Cloud setup for ECS and OSS in Indonesia (Jakarta).

## What is implemented

- Native Alibaba Cloud OSS integration through the official OSS Python SDK V2.
- ECS Instance RAM Role credentials through the official Alibaba Cloud Credentials SDK.
- AWS S3, MinIO, and custom S3-compatible storage through boto3.
- Separate attachment and backup profiles and buckets.
- Private objects with all downloads proxied through Frappe; no public provider URL or pre-signed redirect.
- Authorized HTTP Range downloads with `206`, `Content-Range`, original Unicode filenames, and unsafe-extension download protection.
- Content-hash-only attachment keys, shared-object reference checks, and per-object locks that serialize uploads and new File references with last-reference cleanup.
- Asynchronous deletion retries after the database commit.
- Automatic retention classification and OSS/S3 object tags.
- Archive restore requests with permissions, polling, retry, expiry, and notifications.
- Daily database backups with 30 successful daily restore points by default, plus separately selected local public/private files-folder archives.
- English source UI and Simplified Chinese translation that follows the Frappe user language.
- A capability-aware provider test covering Put, Head, Get, Range, tags, List, Delete, and absence verification where enabled.
- A System Manager-only Apps screen entry that opens Object Storage Settings directly.

## Supported providers

| Provider | SDK | Recommended production credential |
|---|---|---|
| Alibaba Cloud OSS | `alibabacloud-oss-v2` | ECS Instance RAM Role |
| AWS S3 | `boto3` | Default credential chain / instance role |
| MinIO | `boto3` | AccessKey |
| Custom S3 | `boto3` | Provider-appropriate credential chain |

Alibaba Cloud OSS does not use boto3 compatibility mode.

## Installation

From the bench directory:

```bash
bench pip install -e apps/erpnext_s3_integration
bench --site <site> install-app erpnext_s3_integration
bench --site <site> migrate
bench restart
```

The app requires Frappe / ERPNext v16 and Python 3.14+.

## Start configuration

1. Sign in to the International Alibaba Cloud console.
2. From the ERPNext Apps screen open **ERPNext S3 Integration**. It routes directly to **Object Storage Settings**; Awesome Bar and `/app/object-storage-settings` remain valid alternatives.
3. Open **Setup Assistant**. It shows four concise areas: Attachment Storage, Database Backups, optional Attachment Cold Storage, and optional Archive Restore.
4. Create separate **Attachments** and **Backups** profiles. Bucket names are entered only on those profiles.
5. Click **Apply Recommended Jakarta Settings** on each profile. Production selects the Jakarta internal endpoint and ECS RAM Role; Development/Staging selects the public endpoint for isolated testing.
6. Generate the two least-privilege RAM policies, create an ECS RAM Role, attach both policies, and bind the role to the ERPNext ECS instance.
7. In Settings click **Save, Test and Enable**. The assistant saves safely, runs the current Full Test, enables the profile, links it, and enables the feature in the correct order.
8. Unknown attachments remain `unclassified` and Standard. Optionally review the detailed rules and configure the two Attachment Bucket lifecycle rules for `retention=archive-delete` and `retention=archive-keep`.
9. Database backup is selected by default. Local public/private files-folder archives are separate options and exclude attachments already stored in the Attachment Bucket.
10. Complete an attachment restore drill only if Archive Restore is enabled.

The detailed Chinese runbook is in [USER_GUIDE.md](USER_GUIDE.md).

## CRM attachments and existing local files

- If Frappe CRM is installed, built-in `CRM Lead` and `CRM Deal` attachment rules use `permanent-hot` (immediate-access Standard storage). `Communication` and `Comment` remain unclassified unless the administrator chooses a policy. CRM Organization, CRM Task and FCRM Note are classified only for Files attached directly to those DocTypes. At the reviewed CRM v16 source, some rich-text uploads omit DocType and DocName; such Files remain unclassified until linked. Keep native CRM upload and download behavior; changing privacy on an object-backed File requires re-uploading. Verify the installed CRM build, attachment ownership and role-scoped downloads on an isolated Site.
- Enabling attachment storage sends **new** eligible uploads to OSS. It does not automatically move existing server files.
- In **Object Storage Settings**, use **Storage Management** for profiles, recommended settings (with confirmation), and OSS/RAM consoles. Use **Attachment Maintenance** for **Scan Local Attachments**, **Migrate Local Attachments to OSS**, and **Clean Migrated Local Copies** (custom button group). The scan preview keeps column headers fixed above the independently scrollable file rows. Migration is an administrator-only, resumable batch job that copies, verifies, and changes the original Frappe `File` references. It also updates exact `Attach` / `Attach Image` fields (including child table rows) and Frappe-generated attachment history links.
- Migration does **not** delete local files. The source path and bytes are verified again after the OSS check and before any `File`/Attach references are changed. Manual cleanup is separate, allowed only after at least **7 days**, with fresh hash/content checks and no remaining local `File` references. `Communication` / `Comment` source Files are excluded; cleanup also skips copies when the original **or percent-encoded** old URL remains in a related Comment or Communication body.
- Cleanup cannot be atomic across the filesystem and database: if the source file was unlinked but the File metadata update rolled back, the next cleanup can reconcile the missing copy **only after** revalidating all references, the content-addressed OSS key, the recorded `File.file_size`, and the actual OSS bytes. Incomplete or conflicting evidence keeps the cleanup pending. No additional migration DocType is required.
- Before requesting cleanup, independently inspect older URLs embedded in HTML, email, templates, custom scripts, or external bookmarks; those URLs are not automatically rewritten. Ensure a restorable site backup exists. Successful file migration is **not** a substitute for a backup.
- **Scan** shows up to 500 File records and 30 detail rows. It groups records as eligible, protected, unattached/unknown, or missing/invalid. When truncated, category counts are partial. The preview marks otherwise eligible candidates as unknown because an omitted File may share their URL. The total local count includes skipped records, so it does not show the number of transferable files. Migration rechecks every File that shares a source URL.
- **Migrate** only processes File records attached to an existing document, with a known storage policy that allows object storage. Unattached, orphaned, local-temporary, and filesystem-required Files are skipped by default (including standard Prepared Report JSON/GZ outputs); bare server files without File records are never scanned. To migrate an unattached business file, first attach it to its rightful business document rather than bypassing the safety rule.
- A single site-scoped Redis lease protects **both migration and cleanup** across queued background batches. Repeated clicks report an active task instead of starting a second transfer. If a worker terminates unexpectedly, its lease expires after one hour; an old queued batch cannot resume with an expired token.
- The scan preview uses a wide dialog with a separately scrollable file list. **Migrate** is repeatable: File records already switched to `/s3/` are not scanned again. If the complete preview shows zero eligible files, the app does not queue a redundant migration; a truncated preview still permits migration because eligible files may be outside the preview.
- **S3 Sync Log** records individual successful/failed operations and a batch summary for migration/cleanup. A cleanup batch that deletes nothing records `Skipped` (not a false success), including counts of checked, skipped, and failed source URLs. A queued request is not yet a completed job; 7-day grace periods and active references are normal reasons for skipped cleanup. Re-run migration to retry previously failed eligible files. The job only touches normal `/files/` and `/private/files/` entries eligible under `storage_policy.py`; never copy/delete arbitrary paths, temporary files, or backend-required local files.
- CRM's upstream Public/Private toggle does not work on an existing OSS-backed File: re-upload with the desired privacy instead. Test CRM attachments and image/link behavior on the exact installed CRM version before cleanup.

## Security invariants

- Buckets must remain Private with Block Public Access enabled, and new guided profiles request AES256 server-side encryption for every object.
- The application never modifies bucket ACL, Block Public Access, versioning, lifecycle, or bucket policy.
- Production OSS access stays on `https://oss-ap-southeast-5-internal.aliyuncs.com` from Jakarta ECS.
- AccessKey is intended for isolated development profiles; production uses ECS RAM Role or an approved credential chain.
- No browser direct upload, public OSS endpoint, CDN origin, anonymous policy, or pre-signed download is used.
- Deletes do not specify a version ID, so versioned buckets receive a delete marker instead of permanent version deletion.
- Generated RAM policies contain object operations only and never contain `oss:*`.

## Attachment long-term cold storage

Unmatched attachments remain `unclassified` in Standard. Transaction attachments use
`retention=archive-delete`; an optional business resolver can promote protected
attachments (such as a Problem Order) to `archive-keep`. Images, logos, avatars, Item/BOM documents and CRM
Lead, Deal, Organization, Task and Note attachments use `permanent-hot` when
their DocTypes exist and the File is attached to them. Communication and Comment
remain unclassified by default.

Create **two** Attachment Bucket lifecycle rules in OSS Console, limited to the
exact `<profile.prefix>/attachments/` prefix and the indicated single object tag:

| Rule | Tag | IA | Archive | Expiration |
| --- | --- | --- | --- | --- |
| `erpnext-archive-delete` | `retention=archive-delete` | 30 days | 90 days | 365 days recommended; configurable in OSS |
| `erpnext-archive-keep` | `retention=archive-keep` | 30 days | 90 days | Disabled |

The app only reads lifecycle configuration. Both rules must use the same transitions. Only the exact `archive-delete` rule
may expire attachments, and its expiration must follow the final transition.
No overlapping rule may expire or archive other attachment classes. Permanent-hot and unclassified
require no lifecycle rule. Objects are aged by OSS modification time, not the
business document's date. Changing a retention tag does not restore an object
that is already archived; use Archive Restore for that object. The backup
bucket remains independent. Before enabling the lifecycle on an unreleased test
site, check that only the two exact rules are enabled in OSS. No
legacy policy aliases or historical data migration are provided.
OSS runs lifecycle actions on its processing schedule after the configured age;
the day count is not an exact deletion timestamp.
Before production, the business owner must confirm that the actual expiration
meets financial, tax, contract, and quality-traceability requirements. The
365-day value is a recommendation, not a legal-retention guarantee.

For recovery, align version history protection with the database restore
window and verify a restored File reference against its object. The app never
changes bucket versioning. Live objects are not included in local file-folder
backups.


## Default backup lifecycle

At 02:00 in the site time zone, the app creates one complete backup group containing the database and matching `site_config_backup.json`, plus the optional local public/private files-folder archives. Site configuration follows the database option and has no separate switch.

Local and OSS retention are independent:

- Local complete groups follow **System Settings > Number of Backups**. Upload success no longer deletes local files, and Frappe's native group cleanup enforces the current system value.
- OSS keeps the latest 30 successful backup dates by default. A date counts only when every selected member was uploaded; if a date has multiple successful runs, only its latest complete group remains.
- Upload failure skips OSS cleanup. Cleanup failure is logged without invalidating the newly uploaded restore point or deleting the local group.

The default 30-restore-point policy stays in Standard storage. The app deletes expired objects through the configured storage backend (Alibaba Cloud OSS uses `DeleteObject`) and does not change Bucket versioning or Lifecycle. An OSS lifecycle rule remains optional and is never created or modified by the app.
Backup objects keep the `retention=business-archive` tag for optional Backup Bucket rules; this is not an attachment retention policy.

Capacity warnings ask administrators to reassess the backup architecture at 10 GB/45 minutes and become critical at 25 GB/90 minutes. They never reduce the configured OSS restore-point count automatically.

“Attachments” means live Frappe File objects sent directly to the Attachment Bucket. “Local Private Files Folder Backup” means a generated archive of files still present in `sites/<site>/private/files`; it is not a second backup of object-backed attachments.

## Verification

```bash
bench --site <site> migrate
bench --site <site> run-tests --app erpnext_s3_integration
```

The Cypress Desk test is at `erpnext_s3_integration/cypress/integration/object_storage_setup.js` and is run through the bench/Frappe Cypress environment.

### Attachment classification overview

The Settings classification summary shows four policies: `permanent-hot`,
`unclassified`, `archive-keep`, and `archive-delete`, in descending shared-object protection
order. Attachment tags are limited to `retention`, `application`, `environment`, and `site`.
The independent Backup Bucket keeps its existing backup tags.
Business apps may raise the retention rank through the optional
`object_storage_retention_resolvers` hook without importing the storage app.
Only `archive-delete` automatically expires objects; authorized manual deletion
still follows the normal File reference and permission rules.
Actual archive times come from the most recent verified OSS rule snapshot;
unverified rules are labeled `Not Verified`.

### Lifecycle settings summary (OSS is authoritative)

The Attachment Lifecycle tab shows **the last-verified actual OSS rule summaries**
and check time, plus **Check Again** and **Open OSS Console**. Without a valid
verification it displays `Not Verified`, never the recommended days as actual
OSS state. The legacy suggested values are retained internally only for
console setup instructions. Backup Lifecycle settings are unaffected.

## License

MIT


### Unified retention rules

Attachment Classification shows one saved-rule overview containing configured
rules and read-only app-managed conditions. Select Edit in Retention Rules to
replace the saved configured rows with the native child table; app-managed
conditions remain visible and read-only. Done returns to saved rules without
saving or discarding drafts. Save before preview, recalculation or verification.
The overview also
explains local storage exceptions and precedence. Preview reports the current
base rule, effective file/object policy, shared reference count, and last
recorded successful tag status; it is read-only and not an OSS live check.

The 23 built-in defaults comprise 12 online and 11 archive-delete rules.
Item and CRM Lead/Deal/Organization use a single DocType-level rule covering
images and attachments. User, Employee, Company, Customer and Contact retain
field-specific image/logo rules. Rules for unavailable DocTypes are not seeded.
Installed apps can supply plain default dictionaries through
`object_storage_default_retention_rules` (key, name, policy, doctype, optional
fieldname and priority). The defaults are editable; routine schema sync adds
missing defaults without overwriting edited rows. Explicit reset/recommended
plan restores shipped defaults and preserves custom rules. Removed app-owned
keys are removed from the settings table.

Dynamic protection continues to use `object_storage_retention_resolvers`.
An optional `object_storage_retention_rule_descriptions` hook returns dictionaries
with resolver, rule_name, reference_doctype, condition and retention_policy.
Descriptions are read-only and never drive classification. Unlisted resolver
methods remain visible as unspecified conditions. Golden supplies PS/FS defaults
and the Problem Order description without a hard dependency. Deploy both apps
together before migrating an isolated development Site. No historical retagging
migration is included. Check external OSS rules and consumers before relying on
the new four-tag attachment contract; the app never changes bucket rules.
