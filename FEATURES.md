# Feature Summary

## Single-screen administration

- Fixed four-tab **Object Storage Settings** interface with no Guided/Advanced mode or hidden global view state.
- Common status and recommendations stay visible; technical fields expand only inside their related section.
- System Manager-only Apps screen entry; no separate Workspace is required.
- Chinese and English UI based on the Frappe user language.
- Direct links to OSS Console, RAM Console, and ECS Console.
- Environment-aware Jakarta recommendations: public Endpoint for Development/Staging and internal Endpoint plus ECS RAM Role for Production.
- One-click save, Full Test, profile enablement, Settings linking, and feature enablement.
- Exact blockers for missing fields, Endpoint mismatch, stale tests, wrong Purpose, and provider permissions.
- Production enablement is blocked until bucket safety and the full profile test pass.

## Attachments

- Official Alibaba OSS SDK V2 or boto3 provider adapters.
- Private server-side uploads and Frappe-authorized downloads.
- HTTP single-range support and `206` responses.
- Original Unicode `File.file_name` retained; object key uses only content hash and visibility.
- Shared object uses the hottest effective retention policy.
- A per-object lock serializes uploads and new references with the last-reference check; delete after commit with background retry.
- Versioned-bucket deletes create normal delete markers; no permanent version purge.

## Classification and lifecycle

- Precedence: manual File override, DocType + field, DocType, MIME/extension, default.
- Policies, highest to lowest shared-object protection: `permanent-hot`, `unclassified`, `archive-keep`, `archive-delete`.
- Explicit online files remain Standard; unknown files remain safely online.
- Attachment tags: retention, application, environment, and site. Backup tags stay independent.
- Unified Retention Rules with mutually exclusive saved and native editable views, optional app defaults and read-only dynamic conditions.
- Preview explains base rule, effective shared policy, storage target and last applied tag status; local storage exceptions remain visible.
- No automatic provider lifecycle, ACL, versioning, or bucket-policy mutation.

## Attachment long-term cold storage

- Safe unmatched default is `unclassified`; only explicit rules or an authorized override assign an archive policy.
- Read-only Attachment Bucket lifecycle checks for `retention=archive-delete` and `retention=archive-keep`; reject overlapping unsafe rules.
- Default 30-day IA and 90-day Archive transitions, Cold Archive off; only `archive-delete` expires (365 days recommended; actual expiry configured in OSS). Confirm business retention obligations before production. Backup retention is independent.
- Attachment and backup lifecycle confirmations are independent and cannot be applied to the wrong bucket by the app.
- Preview, background Recalculate, Unclassified list, and non-destructive Reset to Default Rules actions.

## Backups

- Dedicated backup profile and bucket.
- Database and matching `site_config_backup.json` are enabled as one backup choice; local public/private files-folder archives are separate, disabled-by-default choices.
- Object-backed attachments are not duplicated into local files-folder archives.
- Manual and cron-triggered backup creation/upload.
- Local complete groups follow `System Settings.backup_limit`; successful upload does not delete them immediately.
- Daily 02:00 schedule, date-organized keys, and an independent latest 30 successful OSS dates by default.
- Same-day runs are kept as complete groups, with only the latest successful group retained.
- OSS cleanup runs only after a complete successful upload; cleanup errors do not fail the new restore point.
- Size, generation-time, last-success, estimated usage, and local-space health indicators.
- OSS backup lifecycle is an optional folded section and does not block backup enablement.

## Archive restore

- States: Requested, Restoring, Ready, Expired, Failed, and Cancelled.
- One active request per object.
- Original File read permission plus an allowed restore role.
- Provider submission can no longer be cancelled.
- Failed requests can retry up to the configured limit.
- 15-minute active-request polling, system notifications by default, optional email.
