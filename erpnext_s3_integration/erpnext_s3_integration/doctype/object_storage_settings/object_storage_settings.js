frappe.ui.form.on("Object Storage Settings", {
	refresh(frm) {
		frm.set_query("attachment_storage_profile", () => ({ filters: { purpose: "Attachments" } }));
		frm.set_query("backup_storage_profile", () => ({ filters: { purpose: "Backups" } }));
		frm._retention_rules_editing = false;
		frm._saved_attachment_profile = frm.doc.attachment_storage_profile;
		render_setup_assistant(frm);
		render_attachment_status(frm);
		render_classification(frm);
		render_backup_status(frm);
		render_restore_help(frm);
		render_settings_actions(frm);
	},
	attachment_storage_profile(frm) {
		render_attachment_status(frm);
		render_attachment_lifecycle(frm);
	},
	backup_storage_profile(frm) {
		render_backup_status(frm);
	},
	backup_cron(frm) {
		render_backup_status(frm);
	},
	backup_retention_days(frm) {
		render_backup_status(frm);
	},
	upload_database_backup(frm) {
		render_backup_status(frm);
	},
	enable_attachment_storage(frm) {
		render_attachment_status(frm);
		render_backup_status(frm);
	},
	enable_backup_storage(frm) {
		render_backup_status(frm);
	},
});

function render_settings_actions(frm) {
	frm.clear_custom_buttons();
	const storage_group = __("Storage Management");
	const attachments_group = __("Attachment Maintenance");
	frm.add_custom_button(__("Manage Profiles"), () => frappe.set_route("List", "Object Storage Profile"), storage_group);
	frm.add_custom_button(__("Apply Recommended Storage Plan"), () => apply_recommended_plan(frm), storage_group);
	frm.add_custom_button(__("Open OSS Console"), () => open_url("https://oss.console.aliyun.com/"), storage_group);
	frm.add_custom_button(__("Open RAM Console"), () => open_url("https://ram.console.aliyun.com/"), storage_group);
	frm.add_custom_button(__("Scan Local Attachments"), () => scan_local_attachments(), attachments_group);
	frm.add_custom_button(__("Migrate Local Attachments to OSS"), () => migrate_local_attachments(), attachments_group);
	frm.add_custom_button(__("Clean Migrated Local Copies"), () => clean_local_attachments(), attachments_group);
}

const attachment_migration_api = "erpnext_s3_integration.attachment_migration.";

async function scan_local_attachments() {
	const { message } = await frappe.call({ method: attachment_migration_api + "get_local_migration_status", type: "GET" });
	const scan = message.migration_scan;
	const categories = [
		["eligible", __("Eligible"), __("Eligible for migration")],
		["protected", __("Keep local"), __("Protected — keep local")],
		["unknown", __("Review"), __("Unknown / incomplete — migration rechecks eligibility")],
		["missing", __("Missing"), __("Missing / invalid local path")],
	];
	const metrics = categories.map(([key, label, description]) =>
		`<div class="object-storage-migration-metric" title="${escape_html(description)}">
			<span class="text-muted">${escape_html(label)}</span>
			<strong>${scan.counts[key]}</strong>
		</div>`
	).join("");
	const rows = scan.sample.map((file) => {
		const [, label, description] = categories.find(([key]) => key === file.status);
		return `<div class="object-storage-migration-row" role="row">
			<div class="object-storage-migration-filename" role="cell" title="${escape_html(file.file_name || file.name)}">${escape_html(file.file_name || file.name)}</div>
			<div role="cell">${escape_html(file.attached_to_doctype || "-")}</div>
			<div role="cell" title="${escape_html(description)}">${escape_html(label)}</div>
		</div>`;
	}).join("");
	const dialog = new frappe.ui.Dialog({
		title: __("Local Attachment Migration"),
		size: "large",
		fields: [{ fieldname: "migration_preview", fieldtype: "HTML" }],
	});
	dialog.$wrapper.addClass("object-storage-migration-dialog");
	dialog.fields_dict.migration_preview.$wrapper.html(`
		<p class="text-muted">${escape_html(__("{0} local File records; {1} migrated records awaiting local cleanup. Cleanup has a minimum {2}-day grace period.", [
			message.local_file_records, message.pending_cleanup_records, message.cleanup_grace_days,
		]))}</p>
		<div class="object-storage-migration-metrics">${metrics}</div>
		<p class="text-muted">${escape_html(__("Previewed {0} File records.", [scan.scanned_records]))}
			${scan.truncated ? escape_html(__("Preview limited; counts are partial. Candidate files may be marked unknown.")) : ""}</p>
		${rows ? `<div class="object-storage-migration-table" role="table" aria-label="${escape_html(__("Local Attachment Migration"))}">
			<div role="rowgroup">
				<div class="object-storage-migration-header" role="row">
					<div role="columnheader">${escape_html(__("File"))}</div>
					<div role="columnheader">${escape_html(__("DocType"))}</div>
					<div role="columnheader">${escape_html(__("Migration Status"))}</div>
				</div>
			</div>
			<div class="object-storage-migration-table-scroll" role="rowgroup">${rows}</div>
		</div>` : ""}
	`);
	style_migration_dialog(dialog);
	dialog.show();
}

// Keep the migration preview usable even when the Desk stylesheet is stale.
function style_migration_dialog(dialog) {
	const $root = dialog.$wrapper;
	$root.find(".modal-dialog").css("max-width", "min(920px, calc(100vw - 2rem))");
	$root.find(".modal-body").css({
		"max-height": "calc(100vh - 10rem)",
		"overflow-y": "auto",
	});
	$root.find(".object-storage-migration-metrics").css({
		display: "grid",
		"grid-template-columns": "repeat(auto-fit, minmax(105px, 1fr))",
		gap: "0.75rem",
		margin: "1rem 0",
	});
	$root.find(".object-storage-migration-metric").css({
		display: "flex",
		"flex-direction": "column",
		gap: "0.25rem",
		padding: "0.75rem",
		border: "1px solid var(--border-color)",
		"border-radius": "var(--border-radius-md)",
	});
	$root.find(".object-storage-migration-metric strong").css("font-size", "1.5rem");
	const columns = "minmax(0, 54fr) minmax(78px, 26fr) minmax(84px, 20fr)";
	$root.find(".object-storage-migration-table").css({
		border: "1px solid var(--border-color)",
		"border-radius": "var(--border-radius-md)",
		overflow: "hidden",
	});
	$root.find(".object-storage-migration-header, .object-storage-migration-row").css({
		display: "grid",
		"grid-template-columns": columns,
	});
	$root.find(".object-storage-migration-header").css({
		"font-weight": 600,
		background: "var(--card-bg)",
		"overflow-y": "auto",
		"scrollbar-gutter": "stable",
	});
	$root.find(".object-storage-migration-table-scroll").css({
		"max-height": "min(430px, 48vh)",
		"overflow-y": "auto",
		"scrollbar-gutter": "stable",
	});
	$root.find(".object-storage-migration-header [role='columnheader'], .object-storage-migration-row [role='cell']").css({
		padding: "0.55rem 0.5rem",
		"min-width": 0,
		"border-right": "1px solid var(--border-color)",
		"border-bottom": "1px solid var(--border-color)",
		"overflow-wrap": "anywhere",
	});
	$root.find(".object-storage-migration-header [role='columnheader']:last-child, .object-storage-migration-row [role='cell']:last-child").css("border-right", 0);
	$root.find(".object-storage-migration-filename").css({
		overflow: "hidden",
		"text-overflow": "ellipsis",
		"white-space": "nowrap",
	});
}

function migrate_local_attachments() {
	frappe.confirm(__("Migrate eligible local File attachments to OSS? Unattached and unknown files are skipped. Verified files remain on the server until a separate cleanup is requested."),
		async () => {
			const { message } = await frappe.call({ method: attachment_migration_api + "start_local_migration", type: "POST" });
			frappe.msgprint(message.queued
				? __("Migration queued. Already migrated files are not scanned; only eligible local files are processed. Review S3 Sync Log for results.")
				: message.no_eligible
					? __("No eligible local attachments found. Nothing was queued.")
					: __("Another attachment migration or cleanup is already running."));
		});
}

function clean_local_attachments() {
	frappe.confirm(__("Delete eligible local copies migrated at least 7 days ago? Verify links and backups first. Communication and Comment attachments are excluded. This does not delete OSS objects or File records."),
		async () => {
			const { message } = await frappe.call({
				method: attachment_migration_api + "start_local_cleanup",
				type: "POST",
				args: { confirm: 1 },
			});
			frappe.msgprint(message.queued
				? __("Cleanup request queued, not completed. Finished batches are summarized in S3 Sync Log even when nothing is deleted.")
				: __("Another attachment migration or cleanup is already running."));
		});
}


async function render_setup_assistant(frm) {
	const request = (frm._setup_assistant_request || 0) + 1;
	frm._setup_assistant_request = request;
	frm._attachment_lifecycle_loading = true;
	frm._attachment_lifecycle_load_failed = false;
	frm.__object_storage_assistant = null;
	frm.get_field("setup_progress_html").$wrapper.text(__("Checking…"));
	render_attachment_lifecycle(frm);
	let message;
	try {
		({ message } = await frappe.call({ method: settings_method("get_setup_assistant"), type: "GET" }));
	} catch (error) {
		if (frm._setup_assistant_request !== request) return;
		frm._attachment_lifecycle_load_failed = true;
	}
	if (frm._setup_assistant_request !== request) return;
	frm._attachment_lifecycle_loading = false;
	frm._attachment_lifecycle_load_failed ||= !message;
	frm.__object_storage_assistant = message;
	render_attachment_lifecycle(frm);
	if (!message) {
		frm.get_field("setup_progress_html").$wrapper.text(__("Could not load setup status. Refresh to try again."));
		return;
	}
	const attention = message.features.filter((feature) => feature.status === "Needs Attention" || feature.status === "Check Failed" || feature.status === "Not Configured").length;
	const rows = message.features.map((feature, index) => assistant_row(feature, index)).join("");
	const next_action = message.next_action;
	const primary = next_action
		? `<button class="btn btn-primary btn-sm" data-assistant-primary>${escape_html(primary_action_label(message))}</button>`
		: `<button class="btn btn-primary btn-sm" data-health-check>${escape_html(__("Run Health Check"))}</button>`;
	frm.get_field("setup_progress_html").$wrapper.html(`
		<div class="object-storage-assistant">
			<div class="object-storage-summary">
				<div><div class="object-storage-title">${escape_html(__("Object Storage"))}</div>
				<div class="object-storage-heading">${escape_html(__('{0} items available, {1} item(s) need attention', [message.completed, attention]))}</div>
				<div class="text-muted">${escape_html(assistant_summary(message))}</div></div>
				${primary}
			</div>
			<div class="object-storage-list">${rows}</div>
		</div>`);
	bind_assistant_actions(frm);
}

function assistant_summary(message) {
	const archive = message.features.find((feature) => feature.key === "attachment_archive");
	if (archive?.status === "Needs Attention" && message.completed >= 2) {
		return __("Attachment upload, download, and database backup can continue. Archive rules still need attention.");
	}
	if (message.status === "Available") return __("Object storage is configured and healthy.");
	return __("Follow the next highlighted action. The assistant handles save, verification, and enablement in order.");
}

function primary_action_label(message) {
	if (message.features.some((feature) => feature.status === "Check Failed")) return __("Fix Problem");
	if (message.completed === 0) return __("Start Setup");
	return __("Continue Setup");
}

function assistant_row(feature, index) {
	const presentation = {
		Available: ["green", "✓", __("Available")],
		Enabled: ["green", "✓", __("Enabled")],
		Optional: ["gray", "○", __("Not Drilled")],
		"Needs Attention": ["orange", "!", __("Needs Attention")],
		"Check Failed": ["red", "!", __("Check Failed")],
		"Not Configured": ["gray", "○", __("Not Configured")],
	};
	const [indicator, icon, label] = presentation[feature.status] || ["blue", "•", __(feature.status)];
	const action = feature.action
		? `<button class="btn btn-link btn-sm" data-feature-index="${index}">${escape_html(feature.action.label)}</button>`
		: "";
	return `<div class="object-storage-row">
		<div class="object-storage-row-icon text-${indicator}">${icon}</div>
		<div class="object-storage-row-content"><div><strong>${escape_html(feature.title)}</strong> <span class="indicator-pill ${indicator}">${escape_html(label)}</span></div>
			<div class="text-muted">${escape_html(feature.summary)}</div></div>
		<div class="object-storage-row-action">${action}</div>
	</div>`;
}

function bind_assistant_actions(frm) {
	const wrapper = frm.get_field("setup_progress_html").$wrapper;
	wrapper.find("[data-feature-index]").on("click", function () {
		const feature = frm.__object_storage_assistant.features[Number($(this).attr("data-feature-index"))];
		run_assistant_action(frm, feature.action);
	});
	wrapper.find("[data-assistant-primary]").on("click", () => run_assistant_action(frm, frm.__object_storage_assistant.next_action));
	wrapper.find("[data-health-check]").on("click", () => run_health_check(frm));
}

function run_assistant_action(frm, action) {
	if (!action) return;
	if (action.type === "new_profile") show_profile_setup_dialog(frm, action.purpose);
	if (action.type === "open_profile") frappe.set_route("Form", "Object Storage Profile", action.profile_name);
	if (action.type === "verify_enable") verify_and_enable(frm, action.purpose, action.profile_name);
	if (action.type === "verify_bucket") verify_bucket(frm, action.profile_name);
	if (action.type === "bucket_setup") show_bucket_setup_dialog(frm, action.profile_name);
	if (action.type === "run_backup") run_backup_now(frm);
	if (action.type === "open_tab") open_form_tab(frm, action.fieldname);
}

function show_profile_setup_dialog(frm, purpose) {
	const dialog = new frappe.ui.Dialog({
		title: purpose === "Attachments" ? __("Set Up Attachment Storage") : __("Set Up Database Backups"),
		fields: [
			{ fieldname: "environment", fieldtype: "Select", label: __("Environment"), options: "Development\nStaging\nProduction", default: "Development", reqd: 1 },
			{ fieldname: "bucket", fieldtype: "Data", label: __("Bucket Name"), reqd: 1 },
			{ fieldname: "prefix", fieldtype: "Data", label: __("Object Prefix (Optional)"), description: __("Leave blank for a dedicated bucket. Use it only to isolate a site or environment inside a shared bucket.") },
			{ fieldname: "access_key_id", fieldtype: "Password", label: __("Access Key ID"), depends_on: "eval:doc.environment!='Production'", mandatory_depends_on: "eval:doc.environment!='Production'" },
			{ fieldname: "access_key_secret", fieldtype: "Password", label: __("Access Key Secret"), depends_on: "eval:doc.environment!='Production'", mandatory_depends_on: "eval:doc.environment!='Production'" },
			{ fieldname: "ram_role_name", fieldtype: "Data", label: __("RAM Role Name"), depends_on: "eval:doc.environment=='Production'", description: __("The role must be attached to the Jakarta ECS instance. Docker obtains temporary credentials from ECS metadata.") },
		],
		primary_action_label: __("Save and Check"),
		primary_action: async (values) => {
			dialog.disable_primary_action();
			try {
				const production = values.environment === "Production";
				const profile_name = `ERPNext-${purpose}`;
				const doc = {
					doctype: "Object Storage Profile",
					profile_name,
					provider: "Alibaba Cloud OSS",
					purpose,
					environment: values.environment,
					credential_mode: production ? "ECS Instance RAM Role" : "AccessKey",
					access_key_id: values.access_key_id,
					access_key_secret: values.access_key_secret,
					ram_role_name: values.ram_role_name,
					region: "ap-southeast-5",
					server_side_encryption: "AES256",
					use_internal_endpoint: production ? 1 : 0,
					endpoint_url: production ? "https://oss-ap-southeast-5-internal.aliyuncs.com" : "https://oss-ap-southeast-5.aliyuncs.com",
					bucket: values.bucket,
					prefix: values.prefix || "",
				};
				const { message } = await frappe.call({ method: "frappe.client.insert", type: "POST", args: { doc } });
				const fieldname = purpose === "Attachments" ? "attachment_storage_profile" : "backup_storage_profile";
				await frm.set_value(fieldname, message.name);
				await frm.save();
				dialog.hide();
				await verify_and_enable(frm, purpose, message.name);
			} finally {
				dialog.enable_primary_action();
			}
		},
	});
	dialog.show();
}

async function render_attachment_status(frm) {
	const wrapper = frm.get_field("attachment_setup_help").$wrapper;
	const profile_name = frm.doc.attachment_storage_profile;
	const request = (frm._attachment_status_request || 0) + 1;
	frm._attachment_status_request = request;
	const profile = await profile_values(profile_name);
	if (frm._attachment_status_request !== request || frm.doc.attachment_storage_profile !== profile_name) return;
	if (!profile) {
		wrapper.html(status_surface(__("Attachment Storage"), __("Not configured"), __("Create a dedicated private Attachment Bucket in Jakarta OSS."), "gray"));
	} else {
		const endpoint = profile.use_internal_endpoint ? __("Internal Endpoint") : __("Public Endpoint");
		const checked = profile.last_bucket_verified_at ? frappe.datetime.prettyDate(profile.last_bucket_verified_at) : __("Not checked");
		wrapper.html(status_surface(__("Attachment Storage"), frm.doc.enable_attachment_storage ? __("Available") : __("Needs check"),
			`${profile.bucket} · ${profile.environment} · ${endpoint}<br>${escape_html(__("Last checked: {0}", [checked]))}`,
			frm.doc.enable_attachment_storage ? "green" : "orange"));
	}
	render_attachment_action(frm);
}

function render_attachment_action(frm) {
	const wrapper = frm.get_field("attachment_actions_html").$wrapper;
	const profile_name = frm.doc.attachment_storage_profile;
	const label = profile_name ? __("Save and Check") : __("Start Attachment Setup");
	wrapper.html(`<div class="object-storage-primary-action"><div class="text-muted">${escape_html(__("Uploads, downloads, Range, security, and current permissions are checked together."))}</div><button class="btn btn-primary btn-sm" data-attachment-check>${escape_html(label)}</button></div>`);
	wrapper.find("[data-attachment-check]").on("click", () => profile_name ? verify_and_enable(frm, "Attachments", profile_name) : show_profile_setup_dialog(frm, "Attachments"));
}

function render_classification(frm) {
	frm.get_field("classification_help").$wrapper.html(`
		<div class="object-storage-subsection">
			<div class="text-muted">${escape_html(__("Classification assigns retention tags. It never moves a file to another bucket."))}</div>
			<table class="table table-bordered table-sm object-storage-policy-table"><tbody>
				<tr><td>${escape_html(__("Images, logos, avatars, and online business documents"))}</td><td><strong>permanent-hot</strong> · ${escape_html(__("Always Standard"))}</td></tr>
				<tr><td>${escape_html(__("Protected attachments"))}</td><td><strong>archive-keep</strong> · ${escape_html(__("Archive and retain"))}</td></tr>
				<tr><td>${escape_html(__("Ordinary transaction attachments"))}</td><td><strong>archive-delete</strong> · ${escape_html(__("Archive and expire"))}</td></tr>
				<tr><td>${escape_html(__("Unmatched attachments"))}</td><td><strong>unclassified</strong> · ${escape_html(__("Keep Standard"))}</td></tr>
			</tbody></table>
		</div>`);
	const actions = frm.get_field("classification_actions_html").$wrapper;
	actions.html(`<div class="object-storage-secondary-actions">
		<button class="btn btn-default btn-sm" data-classification="preview">${escape_html(__("Preview an Attachment"))}</button>
		<button class="btn btn-default btn-sm" data-classification="recalculate">${escape_html(__("Recalculate Existing Attachments"))}</button>
	</div>`);
	actions.find("[data-classification=preview]").on("click", () => preview_classification(frm));
	actions.find("[data-classification=recalculate]").on("click", () => recalculate_classification(frm));
	frm.get_field("classification_warning").$wrapper.html(`<p class="text-muted">${escape_html(__("Unclassified objects are not automatically archived. Review rules, preview results, and recalculate existing objects before enabling the provider lifecycle rule."))}</p>`);
	frm._retention_rule_details = null;
	frm._retention_rule_load_failed = false;
	render_rule_overview(frm);
	load_rule_details(frm);
}

function render_rule_overview(frm) {
	const wrapper = frm.get_field("retention_rule_overview").$wrapper;
	const can_edit = frm.has_perm("write");
	const editing = Boolean(frm._retention_rules_editing && can_edit);
	frm.toggle_display("classification_rules_section", editing);
	frm.toggle_display(["enable_auto_classification", "default_retention_policy", "allow_manual_retention_override", "retention_rules", "classification_warning"], editing);
	const details = frm._retention_rule_details;
	const cells = values => values.map(value => `<td>${escape_html(value ?? "")}</td>`).join("");
	const body = (editing ? [] : (details?.configured_rules || [])).map(rule => `<tr>${cells([
		Number(rule.enabled) ? __("Enabled") : __("Disabled"),
		__(rule.rule_name),
		[
			rule.scope ? `${__("Scope")}: ${__(rule.scope)}` : null,
			rule.reference_doctype ? __(rule.reference_doctype) : null,
			rule.reference_field,
			rule.mime_type,
			rule.file_extension,
			rule.priority !== undefined && rule.priority !== null
				? `${__("Priority")}: ${rule.priority}`
				: null,
		].filter(Boolean).join(" / "),
		rule.retention_policy,
	])}</tr>`);
	for (const rule of details?.business_rules || []) {
		body.push(`<tr>${cells([__("Read Only"), __(rule.rule_name),
			`${__(rule.reference_doctype)} · ${__(rule.condition)}`, rule.retention_policy])}</tr>`);
	}
	const note = editing
		? __("Edit configured rules below. App-managed conditions are read-only. Use Save to apply changes.")
		: __("Saved rules and app-managed conditions.");
	const dirty = !editing && frm.is_dirty()
		? `<p class="text-muted">${escape_html(__("Saved rules are shown. Save your changes to apply them."))}</p>` : "";
	const rows = body.length ? `<div class="object-storage-rule-table" tabindex="0" role="region" aria-label="${escape_html(__("Retention Rules"))}">
		<table class="table table-bordered table-sm"><thead><tr>${["Status", "Rule Name", "Condition", "Retention Policy"].map(label => `<th scope="col">${escape_html(__(label))}</th>`).join("")}</tr></thead>
		<tbody>${body.join("")}</tbody></table></div>` : "";
	const loading = !details
		? `<p class="text-muted" role="status">${escape_html(frm._retention_rule_load_failed ? __("Could not load rule details. Refresh to try again.") : __("Loading retention rules…"))}</p>` : "";
	const empty = details && !editing && !body.length ? `<p class="text-muted">${escape_html(__("No retention rules configured."))}</p>` : "";
	wrapper.html(`<div class="object-storage-rules-header">
		<div class="object-storage-heading">${escape_html(__("Retention Rules"))}</div>
		${can_edit ? `<button class="btn btn-default btn-sm" data-rules-edit aria-expanded="${editing}">${escape_html(editing ? __("Done") : __("Edit"))}</button>` : ""}
		</div><p class="text-muted">${escape_html(note)}</p>${dirty}${loading}${empty}${rows}
		${details?.undocumented_resolvers?.length ? `<p class="text-muted">${escape_html(__("Other app-managed conditions: {0}", [details.undocumented_resolvers.join(", ")]))}</p>` : ""}`);
	wrapper.find("[data-rules-edit]").on("click", () => {
		frm._retention_rules_editing = !editing;
		render_rule_overview(frm);
		wrapper.find("[data-rules-edit]").trigger("focus");
	});
}

async function load_rule_details(frm) {
	const target = frm.get_field("storage_exceptions_html").$wrapper;
	const request = (frm._retention_rules_request || 0) + 1;
	frm._retention_rules_request = request;
	target.empty();
	try {
		const { message } = await frappe.call({
			method: "erpnext_s3_integration.object_storage.classification.get_rule_details",
			type: "GET",
		});
		if (frm._retention_rules_request !== request) return;
		frm._retention_rule_details = message;
		render_rule_overview(frm);
		const cells = values => values.map(value => `<td>${escape_html(value ?? "")}</td>`).join("");
		const targetLabel = value => value === "LOCAL_TEMPORARY" ? __("Local Temporary") : __("Local Filesystem");
		target.html(`<details><summary>${escape_html(__("Storage Exceptions"))} (${message.storage_exceptions.length})</summary>
			<p class="text-muted">${escape_html(__("These files remain local for native Frappe processing."))}</p>
			<table class="table table-bordered table-sm"><thead><tr><th scope="col">${escape_html(__("DocType"))}</th><th scope="col">${escape_html(__("Storage Target"))}</th></tr></thead>
			<tbody>${message.storage_exceptions.map(row => `<tr>${cells([__(row.doctype), targetLabel(row.storage_target)])}</tr>`).join("")}</tbody></table>
			</details>
			<details><summary>${escape_html(__("Classification Priority"))}</summary>
			<p class="text-muted">${escape_html(__("Manual File Override takes precedence over configured rules. Rules match DocType and Field, DocType, MIME Type, then File Extension, with the lowest priority number first. App-managed conditions and shared references can only increase protection."))}</p>
			<p>permanent-hot → unclassified → archive-keep → archive-delete</p></details>`);
	} catch (error) {
		if (frm._retention_rules_request !== request) return;
		frm._retention_rule_details = null;
		frm._retention_rule_load_failed = true;
		render_rule_overview(frm);
		target.empty();
	}
}

function attachment_lifecycle_state(frm) {
	const snapshot = frm.__object_storage_assistant?.attachment_lifecycle;
	if (!frm.doc.attachment_storage_profile) return { state: "Not Configured", checks: [] };
	if (frm._saved_attachment_profile !== frm.doc.attachment_storage_profile) return { state: "Verification Required", checks: [] };
	if (frm._attachment_lifecycle_loading) return { state: "Checking…", checks: [] };
	if (frm._attachment_lifecycle_load_failed) return { state: "Needs Attention", checks: [] };
	return snapshot?.profile === frm.doc.attachment_storage_profile
		? snapshot : { state: "Not Verified", checks: [] };
}

function render_attachment_lifecycle(frm) {
	const snapshot = attachment_lifecycle_state(frm);
	const labels = {
		"Checking…": __("Checking…"),
		"Not Configured": __("Not Configured"),
		"Not Verified": __("Not Verified"),
		"Verification Required": __("Verification Required"),
		"Needs Attention": __("Needs Attention"),
		"Optional": __("Optional"),
		"Verified": __("Verified"),
	};
	const state = labels[snapshot.state] || __("Not Verified");
	const summary = code => {
		if (snapshot.state === "Verification Required") return state;
		const check = (snapshot.checks || []).find(item => item.code === code);
		return check?.status === "Passed" && check.actual ? check.actual : state;
	};
	const checked_at = snapshot.checked_at ? frappe.datetime.str_to_user(snapshot.checked_at) : "";
	const indicator = snapshot.state === "Verified" ? "green" : snapshot.state === "Needs Attention" ? "orange" : "gray";
	frm.get_field("attachment_lifecycle_intro").$wrapper.html(`
		<div class="object-storage-lifecycle-status" role="status"><span class="indicator-pill ${indicator}">${escape_html(state)}</span>
			${checked_at ? `<span class="text-muted">${escape_html(__("Last checked: {0}", [checked_at]))}</span>` : ""}</div>
		<table class="table table-bordered table-sm object-storage-policy-table"><thead><tr><th scope="col">${escape_html(__("Retention Policy"))}</th><th scope="col">${escape_html(__("Verified Lifecycle"))}</th></tr></thead><tbody>
			<tr><th scope="row">archive-delete</th><td>${escape_html(summary("LIFECYCLE"))}</td></tr>
			<tr><th scope="row">archive-keep</th><td>${escape_html(summary("LIFECYCLE_KEEP"))}</td></tr>
		</tbody></table>`);
	const wrapper = frm.get_field("attachment_lifecycle_actions_html").$wrapper;
	if (!frm.doc.attachment_storage_profile) {
		wrapper.html(`<div class="text-muted">${escape_html(__("Configure attachment storage before checking the OSS lifecycle rule."))}</div>`);
		return;
	}
	wrapper.html(`<div class="object-storage-secondary-actions">
		<button class="btn btn-default btn-sm" data-lifecycle-verify>${escape_html(__("Check Again"))}</button>
		<button class="btn btn-default btn-sm" data-lifecycle-console>${escape_html(__("Open OSS Console"))}</button>
	</div>`);
	wrapper.find("[data-lifecycle-verify]").on("click", () => verify_bucket(frm, frm.doc.attachment_storage_profile));
	wrapper.find("[data-lifecycle-console]").on("click", () => open_url("https://oss.console.aliyun.com/"));
}

async function render_backup_status(frm) {
	const object_backed = Boolean(frm.doc.enable_attachment_storage);
	const schedule = frm.doc.backup_cron || __("Not scheduled");
	const contents = frm.doc.upload_database_backup
		? __("Includes database and site configuration")
		: __("Database and site configuration are not selected");
	const folder_help = object_backed
		? __("Local folder backups include only files still stored on this server; they do not duplicate Attachment Bucket objects.")
		: __("Local files folders may contain ordinary attachments and can produce larger archives.");
	frm.get_field("backup_setup_help").$wrapper.html(status_surface(__("Daily Complete Backup"), frm.doc.enable_backup_storage ? __("Available") : __("Not configured"),
		`${escape_html(__("Schedule: {0}", [schedule]))}<br>${escape_html(contents)}<br>${escape_html(folder_help)}`,
		frm.doc.enable_backup_storage ? "green" : "gray"));
	const wrapper = frm.get_field("backup_actions_html").$wrapper;
	const label = frm.doc.enable_backup_storage ? __("Back Up Now and Verify") : frm.doc.backup_storage_profile ? __("Save and Check") : __("Start Backup Setup");
	wrapper.html(`<div class="object-storage-primary-action"><div class="text-muted">${escape_html(__("A failed backup never removes an existing successful restore point."))}</div><button class="btn btn-primary btn-sm" data-backup-primary>${escape_html(label)}</button></div>`);
	wrapper.find("[data-backup-primary]").on("click", () => {
		if (frm.doc.enable_backup_storage) return run_backup_now(frm);
		if (frm.doc.backup_storage_profile) return verify_and_enable(frm, "Backups", frm.doc.backup_storage_profile);
		return show_profile_setup_dialog(frm, "Backups");
	});
	render_backup_capacity(frm);
}

async function render_backup_capacity(frm) {
	const wrapper = frm.get_field("backup_capacity_html").$wrapper;
	try {
		const { message } = await frappe.call({ method: "erpnext_s3_integration.backup_hooks.get_backup_capacity_summary", type: "GET" });
		if (!message) return;
		const indicator = message.status === "Critical" ? "red" : message.status === "Warning" ? "orange" : "green";
		const local_limit = Number(message.local_backup_limit || 0);
		const restore_points = Number(message.restore_points || 0);
		wrapper.html(`<div class="object-storage-capacity-grid">
			${metric(__("Latest success"), message.last_success_display || __("No successful backup yet"), indicator)}
			${metric(__("Latest size"), message.latest_size_display || "—")}
			${metric(__("Estimated OSS usage"), message.estimated_usage_display || __("Collecting data"))}
			${metric(__("Recovery point objective"), __("Up to approximately 24 hours"))}
		</div>
		<div class="object-storage-subsection small">
			<div>${escape_html(__("Local backup groups: {0} — controlled by System Settings", [local_limit]))}</div>
			<div>${escape_html(__("OSS successful daily restore points: {0}", [restore_points]))}</div>
			<a href="/app/system-settings">${escape_html(__("Open System Settings"))}</a>
		</div>${message.message ? `<div class="text-${indicator} small">${escape_html(message.message)}</div>` : ""}`);
	} catch (error) {
		wrapper.html(`<div class="text-muted">${escape_html(__("Backup capacity data is not available yet."))}</div>`);
	}
}

function render_restore_help(frm) {
	frm.get_field("restore_help").$wrapper.html(`<div class="object-storage-subsection">
		<div>${escape_html(__("When a user opens an archived attachment, Frappe shows a Restore button instead of a download error. The request is permission-checked, polled every 15 minutes, and the user is notified when the temporary readable copy is ready."))}</div>
		<div class="text-muted">${escape_html(__("Ordinary Standard and IA attachments download immediately. Backup recovery remains a System Manager runbook."))}</div>
	</div>`);
}

async function verify_and_enable(frm, purpose, profile_name) {
	if (frm.is_dirty()) await frm.save();
	try {
		const { message } = await frappe.call({
			method: settings_method("verify_and_enable_profile"),
			type: "POST",
			args: { purpose, profile_name },
			freeze: true,
			freeze_message: __("Checking connection, bucket security, and object operations..."),
		});
		if (message.status === "Passed") show_enable_success(purpose, message);
		else show_enable_failure(message);
		await frm.reload_doc();
	} catch (error) {
		await frm.reload_doc();
		throw error;
	}
}

function show_enable_success(purpose, result) {
	const checks = result.bucket_verification?.checks || [];
	const lifecycle = checks.find((item) => ["LIFECYCLE_SCOPE", "LIFECYCLE_READ_FAILED", "LIFECYCLE_TRANSITIONS", "LIFECYCLE", "LIFECYCLE_KEEP"].includes(item.code) && item.status !== "Passed");
	const configured_summary = result.bucket_verification?.setup_plan?.summary;
	const next_step = configured_summary
		? __("Attachment storage is enabled. Configure both OSS lifecycle rules: {0}.", [configured_summary])
		: __("Attachment upload and download are enabled. Next: review the configured lifecycle rule in Attachment Lifecycle settings.");
	const remaining = lifecycle && purpose === "Attachments"
		? `<div class="alert alert-warning">${escape_html(lifecycle.summary || next_step)}</div>` : "";
	frappe.msgprint({
		title: purpose === "Attachments" ? __("Attachment Storage Is Ready") : __("Database Backup Storage Is Ready"),
		message: `<ul><li>${escape_html(__("Jakarta OSS connection passed"))}</li><li>${escape_html(__("Bucket privacy and public-access protection passed"))}</li><li>${escape_html(__("Enabled object operations passed"))}</li></ul>${remaining}`,
		indicator: "green",
	});
}

function show_enable_failure(result) {
	const blockers = result.blockers || [];
	const failed_steps = (result.steps || []).filter((step) => step.status === "Failed");
	const first = blockers[0]?.message || failed_steps[0]?.detail || result.message || __("The check did not pass.");
	const technical = [...blockers, ...failed_steps].map((item) => `<li>${escape_html(JSON.stringify(item))}</li>`).join("");
	const continuity = result.kept_existing_feature
		? `<div class="alert alert-info">${escape_html(__("The existing storage feature remains enabled. Update the read-only RAM permission, then check again."))}</div>`
		: "";
	frappe.msgprint({
		title: __("One Item Needs Attention"),
		message: `<p>${escape_html(first)}</p>${continuity}${technical ? `<details><summary>${escape_html(__("Technical Details"))}</summary><ul>${technical}</ul></details>` : ""}`,
		indicator: "orange",
	});
}

async function verify_bucket(frm, profile_name) {
	if (!require_saved_settings(frm)) return;
	const { message } = await frappe.call({
		method: "erpnext_s3_integration.object_storage.bucket_setup.verify_bucket_configuration",
		type: "POST",
		args: { profile_name },
		freeze: true,
		freeze_message: __("Checking bucket security and archive rules..."),
	});
	show_bucket_result(message, profile_name);
	await frm.reload_doc();
}

function show_bucket_result(result, profile_name) {
	const priority = ["BUCKET_INFO_FAILED", "REGION", "PRIVATE_BUCKET", "BLOCK_PUBLIC_ACCESS", "REDUNDANCY", "LIFECYCLE_READ_FAILED", "LIFECYCLE", "LIFECYCLE_KEEP", "LIFECYCLE_TRANSITIONS", "LIFECYCLE_SCOPE"];
	const issue = priority.map((code) => result.checks.find((item) => item.code === code && item.status !== "Passed")).find(Boolean);
	const rows = result.checks.map((item) => `<li>${escape_html(item.title)}: ${escape_html(item.summary)}</li>`).join("");
	const permission_actions = issue?.provider_code === "AccessDenied"
		? `<div class="object-storage-secondary-actions"><button class="btn btn-primary btn-sm" data-copy-ram-policy>${escape_html(__("Copy Updated RAM Policy"))}</button><button class="btn btn-default btn-sm" data-open-ram-console>${escape_html(__("Open RAM Console"))}</button></div>`
		: "";
	const dialog = frappe.msgprint({
		title: issue ? __("Bucket Check Needs Attention") : __("Bucket Configuration Passed"),
		message: `<p>${escape_html(issue?.summary || __("The bucket security and recommended lifecycle rule are ready."))}</p>${permission_actions}<details><summary>${escape_html(__("Technical Details"))}</summary><ul>${rows}</ul></details>`,
		indicator: result.status === "Failed" ? "red" : result.status === "Warning" ? "orange" : "green",
	});
	dialog.$wrapper.find("[data-copy-ram-policy]").on("click", () => copy_ram_policy(profile_name));
	dialog.$wrapper.find("[data-open-ram-console]").on("click", () => open_url("https://ram.console.aliyun.com/"));
}

async function copy_ram_policy(profile_name) {
	const { message } = await frappe.call({
		method: "erpnext_s3_integration.object_storage.ram_policy.generate_ram_policy",
		type: "GET",
		args: { profile_name },
	});
	frappe.utils.copy_to_clipboard(message.policy);
	frappe.show_alert({ message: __("Updated least-privilege RAM Policy copied."), indicator: "green" });
}

async function show_bucket_setup_dialog(frm, profile_name) {
	const { message: plan } = await frappe.call({
		method: "erpnext_s3_integration.object_storage.bucket_setup.get_bucket_setup_plan",
		type: "GET", args: { profile_name },
	});
	const rules = (plan.rules || []).map((rule) => {
		const transitions = rule.transitions.map((item) => `${item.days}d ${item.storage_class}`).join(" → ");
		const expiration = rule.expiration_days ? `${rule.expiration_days}d Delete (changeable in OSS)` : __("Never delete");
		return `<li><strong>${escape_html(rule.rule_id)}</strong>: retention=${escape_html(rule.tag_value)}; ${escape_html(transitions)} → ${escape_html(expiration)}</li>`;
	}).join("");
	const dialog = new frappe.ui.Dialog({
		title: __("Configure OSS Attachment Archive Rules"),
		fields: [{ fieldname: "instructions", fieldtype: "HTML", options: `<ol>
			<li>${escape_html(__("Open the Attachment Bucket in the Alibaba Cloud OSS console."))}</li>
			<li>${escape_html(__("Open Data Management > Lifecycle."))}</li>
			<li>${escape_html(__("Use exact prefix: {0}", [plan.prefix || __("empty")]))}</li>
			${rules}</ol>
			<div class="alert alert-info">${escape_html(__("OSS Console owns lifecycle settings. Click Check Again to read current rules."))}</div>` }],
		primary_action_label: __("Open OSS and Configure"), primary_action: () => open_url(plan.console_url),
		secondary_action_label: __("I Finished, Check Again"),
		secondary_action: () => { dialog.hide(); verify_bucket(frm, profile_name); },
	});
	dialog.show();
}

async function run_health_check(frm) {
	const features = frm.__object_storage_assistant?.features || [];
	const candidates = features.filter((feature) => feature.profile && ["attachments", "backups"].includes(feature.key));
	for (const feature of candidates) {
		const purpose = feature.key === "attachments" ? "Attachments" : "Backups";
		await verify_and_enable(frm, purpose, feature.profile);
	}
}

async function run_backup_now(frm) {
	if (!require_saved_settings(frm)) return;
	const { message } = await frappe.call({
		method: "erpnext_s3_integration.backup_hooks.run_backup_now",
		type: "POST",
		freeze: true,
		freeze_message: __("Creating, uploading, and verifying the database backup..."),
	});
	frappe.msgprint({ title: message ? __("Backup Completed") : __("Backup Needs Attention"), message: message ? __("A new successful restore point was uploaded.") : __("The backup did not complete. Open S3 Sync Log for details."), indicator: message ? "green" : "orange" });
	await frm.reload_doc();
}

function apply_recommended_plan(frm) {
	if (!require_saved_settings(frm)) return;
	frappe.confirm(
		__("Apply the recommended attachment lifecycle and backup retention settings? This will update the current configuration."),
		async () => {
			if (!require_saved_settings(frm)) return;
			await frappe.call({ method: settings_method("apply_recommended_storage_plan"), type: "POST", freeze: true, freeze_message: __("Applying recommended settings...") });
			frappe.show_alert({ message: __("Recommended attachment lifecycle and 30 backup restore points were applied."), indicator: "green" });
			await frm.reload_doc();
		}
	);
}

function preview_classification(frm) {
	if (!require_saved_settings(frm)) return;
	frappe.prompt([{ fieldname: "file_name", fieldtype: "Link", options: "File", label: __("File"), reqd: 1 }], (values) => {
		if (!require_saved_settings(frm)) return;
		frappe.call({
			method: "erpnext_s3_integration.object_storage.classification.preview_classification",
			type: "GET",
			args: values,
			callback: ({ message }) => frappe.msgprint({
				title: __("Classification Preview"),
				message: classification_preview_html(message),
				indicator: message.tag_status === "Failed" || message.object?.policy === "unclassified" ? "orange" : "blue",
			}),
		});
	}, __("Preview Classification"), __("Preview"));
}

function classification_preview_html(message) {
	const unavailable = __("Not Applicable");
	const target = {
		OBJECT_STORAGE: __("Object Storage"),
		LOCAL_TEMPORARY: __("Local Temporary"),
		LOCAL_FILESYSTEM_REQUIRED: __("Local Filesystem"),
	}[message.storage_target] || unavailable;
	const rows = [
		[__("Reference DocType"), message.reference_doctype],
		[__("Storage Target"), target],
		[__("Current Storage"), message.object_backed ? __("Object Storage") : __("Not object-backed")],
		[__("Base Policy"), message.file?.base_policy],
		[__("Base Rule"), message.file?.base_source ? __(message.file.base_source) : null],
		[__("File Policy"), message.file?.policy],
		[__("Matched Source"), message.file?.source ? __(message.file.source) : null],
		[__("Condition"), message.file?.condition ? __(message.file.condition) : null],
		[__("Shared References"), message.object_backed ? message.shared_references : null],
		[__("Expected Object Policy"), message.object?.policy],
		[__("Applied Policy"), message.applied_policy],
		[__("Object Tag Status"), message.tag_status ? __(message.tag_status) : null],
		[__("Object Tagged At"), message.tagged_at ? frappe.datetime.str_to_user(message.tagged_at) : null],
	];
	return `<table class="table table-bordered table-sm"><tbody>${rows.map(([label, value]) =>
		`<tr><th scope="row">${escape_html(label)}</th><td>${escape_html(value ?? unavailable)}</td></tr>`
	).join("")}</tbody></table><p class="text-muted">${escape_html(__("Expected policy is calculated from current rules, including for eligible files not yet in object storage. Applied policy is the last recorded successful tagging result, not a live OSS check."))}</p>`;
}

function require_saved_settings(frm) {
	if (!frm.is_dirty()) return true;
	frappe.msgprint(__("Save your settings before running this action."));
	return false;
}

function recalculate_classification(frm) {
	if (!require_saved_settings(frm)) return;
	frappe.confirm(
		__("Apply the saved retention rules to existing object-backed attachments? Changing to archive-delete may make objects eligible for expiration under the current OSS lifecycle."),
		() => {
			if (!require_saved_settings(frm)) return;
			frappe.call({
				method: "erpnext_s3_integration.object_storage.classification.enqueue_recalculate_classification",
				type: "POST",
				freeze: true,
				callback: ({ message }) => frappe.msgprint(__("Queued classification for {0} object-backed Files.", [message.queued])),
			});
		}
	);
}

function status_surface(title, status, detail, indicator) {
	return `<div class="object-storage-subsection"><div class="object-storage-heading">${escape_html(title)} <span class="indicator-pill ${indicator}">${escape_html(status)}</span></div><div class="text-muted">${detail}</div></div>`;
}

function metric(label, value, indicator = "blue") {
	return `<div class="object-storage-metric"><div class="text-muted">${escape_html(label)}</div><div class="text-${indicator}">${escape_html(value)}</div></div>`;
}

async function profile_values(profile_name) {
	if (!profile_name) return null;
	const { message } = await frappe.db.get_value("Object Storage Profile", profile_name, ["bucket", "environment", "use_internal_endpoint", "last_bucket_verified_at"]);
	return message;
}

function open_form_tab(frm, fieldname) {
	const tab = frm.layout.tabs.find((item) => item.df.fieldname === fieldname);
	if (tab) tab.set_active();
}

function settings_method(method) {
	return `erpnext_s3_integration.erpnext_s3_integration.doctype.object_storage_settings.object_storage_settings.${method}`;
}

function escape_html(value) {
	return frappe.utils.escape_html(String(value || ""));
}

function open_url(url) {
	window.open(url, "_blank", "noopener,noreferrer");
}
