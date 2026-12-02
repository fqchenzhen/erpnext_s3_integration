from dataclasses import dataclass

import frappe
from frappe import _


@dataclass(frozen=True)
class DefaultRule:
	key: str
	name: str
	policy: str
	doctype: str
	fieldname: str | None = None
	priority: int = 100


DEFAULT_RULES = (
	DefaultRule("user-image", "User image stays hot", "permanent-hot", "User", "user_image", 10),
	DefaultRule("employee-image", "Employee image stays hot", "permanent-hot", "Employee", "image", 10),
	DefaultRule("company-logo", "Company logo stays hot", "permanent-hot", "Company", "company_logo", 10),
	DefaultRule("customer-image", "Customer image stays hot", "permanent-hot", "Customer", "image", 10),
	DefaultRule("contact-image", "Contact image stays hot", "permanent-hot", "Contact", "image", 10),
	DefaultRule("item-documents", "Item documents stay online", "permanent-hot", "Item", priority=100),
	DefaultRule("crm-lead", "CRM Lead attachments stay online", "permanent-hot", "CRM Lead"),
	DefaultRule("crm-deal", "CRM Deal attachments stay online", "permanent-hot", "CRM Deal"),
	DefaultRule("crm-organization", "CRM organization attachments stay online", "permanent-hot", "CRM Organization"),
	DefaultRule("crm-task", "CRM task attachments stay online", "permanent-hot", "CRM Task"),
	DefaultRule("crm-note", "CRM note attachments stay online", "permanent-hot", "FCRM Note"),
	DefaultRule("bom-documents", "BOM documents stay online", "permanent-hot", "BOM", priority=100),
	DefaultRule("sales-invoice", "Sales Invoice archive", "archive-delete", "Sales Invoice"),
	DefaultRule("purchase-invoice", "Purchase Invoice archive", "archive-delete", "Purchase Invoice"),
	DefaultRule("sales-order", "Sales Order archive", "archive-delete", "Sales Order"),
	DefaultRule("purchase-order", "Purchase Order archive", "archive-delete", "Purchase Order"),
	DefaultRule("delivery-note", "Delivery Note archive", "archive-delete", "Delivery Note"),
	DefaultRule("purchase-receipt", "Purchase Receipt archive", "archive-delete", "Purchase Receipt"),
	DefaultRule("payment-entry", "Payment Entry archive", "archive-delete", "Payment Entry"),
	DefaultRule("journal-entry", "Journal Entry archive", "archive-delete", "Journal Entry"),
	DefaultRule("stock-entry", "Stock Entry archive", "archive-delete", "Stock Entry"),
	DefaultRule("quality-inspection", "Quality Inspection archive", "archive-delete", "Quality Inspection"),
	DefaultRule("expense-claim", "Expense Claim archive", "archive-delete", "Expense Claim"),
)


def get_default_rules() -> tuple[DefaultRule, ...]:
	"""Collect app-owned defaults without importing business apps."""
	rules = list(DEFAULT_RULES)
	for method in frappe.get_hooks("object_storage_default_retention_rules", []):
		rules.extend(DefaultRule(**values) for values in frappe.get_attr(method)())
	keys = [rule.key for rule in rules]
	if len(keys) != len(set(keys)):
		frappe.throw(_("Duplicate default retention rule key."))
	return tuple(rules)


def sync_default_rules(settings=None, *, reset: bool = False) -> bool:
	settings = settings or frappe.get_single("Object Storage Settings")
	existing = {row.default_rule_key: row for row in settings.retention_rules if row.default_rule_key}
	changed = False
	rules = get_default_rules()
	available_rules = [rule for rule in rules if _rule_target_exists(rule)]
	active_keys = {rule.key for rule in available_rules}
	# Only remove app-owned rows that no longer exist. Never remove custom rules.
	for row in list(settings.retention_rules):
		if row.default_rule_key and row.default_rule_key not in active_keys:
			settings.remove(row)
			changed = True
	for rule in available_rules:
		row = existing.get(rule.key)
		if not row:
			row = settings.append("retention_rules", {})
			changed = True
		elif not reset:
			continue
		values = _rule_values(rule)
		for fieldname, value in values.items():
			if row.get(fieldname) != value:
				row.set(fieldname, value)
				changed = True
	return changed


@frappe.whitelist(methods=["POST"])
def reset_default_rules() -> dict:
	frappe.only_for("System Manager")
	settings = frappe.get_single("Object Storage Settings")
	changed = sync_default_rules(settings, reset=True)
	settings.retention_rules_reviewed = 0
	settings.save()
	return {
		"changed": changed,
		"default_rules": sum(bool(row.default_rule_key) for row in settings.retention_rules),
		"custom_rules": sum(not row.default_rule_key for row in settings.retention_rules),
		"message": _("Built-in rules were updated. Custom rules were kept; review the result before enabling classification."),
	}


def _rule_target_exists(rule: DefaultRule) -> bool:
	if not frappe.db.exists("DocType", rule.doctype):
		return False
	return not rule.fieldname or frappe.get_meta(rule.doctype).has_field(rule.fieldname)


def _rule_values(rule: DefaultRule) -> dict:
	return {
		"enabled": 1,
		"rule_name": rule.name,
		"priority": rule.priority,
		"scope": "DocType and Field" if rule.fieldname else "DocType",
		"reference_doctype": rule.doctype,
		"reference_field": rule.fieldname,
		"retention_policy": rule.policy,
		"description": _("Built-in deterministic retention rule."),
		"is_default": 1,
		"default_rule_key": rule.key,
	}
