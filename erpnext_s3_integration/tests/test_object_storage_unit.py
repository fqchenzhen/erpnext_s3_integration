import datetime
import io
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import frappe
from botocore.exceptions import ClientError
from frappe.tests import UnitTestCase
from werkzeug.wsgi import FileWrapper

from erpnext_s3_integration import file_hooks
from erpnext_s3_integration.api import _authorized_file, get_file_status, parse_range_header
from erpnext_s3_integration.file_hooks import (
	_delete_if_unreferenced,
	generate_object_key,
	write_file_to_object_storage,
)
from erpnext_s3_integration.object_storage.classification import (
	Classification,
	choose_hottest,
	classify_file,
	get_default_retention_policy,
)
from erpnext_s3_integration.object_storage.errors import classify_storage_error
from erpnext_s3_integration.object_storage.types import ObjectInfo, ObjectStream


class _MemoryObjectCache:
	def __init__(self):
		self.values = {}

	def make_key(self, key):
		return key.encode()

	def set(self, key, value, *, nx=False, ex=None):
		if nx and key in self.values:
			return False
		self.values[key] = value
		return True

	def eval(self, script, numkeys, key, token):
		if self.values.get(key) == token:
			self.values.pop(key)
			return 1
		return 0


class _CallbackQueue:
	def __init__(self):
		self.pending = []

	def add(self, callback):
		self.pending.append(callback)

	def run(self):
		while self.pending:
			self.pending.pop(0)()


class TestAppAccess(UnitTestCase):
	@patch("erpnext_s3_integration.permissions.frappe.get_roles", return_value=["System Manager"])
	def test_system_manager_can_see_app_entry(self, _get_roles):
		from erpnext_s3_integration.permissions import can_open_object_storage_app

		self.assertTrue(can_open_object_storage_app())

	@patch("erpnext_s3_integration.permissions.frappe.get_roles", return_value=["Accounts User"])
	def test_regular_user_cannot_see_app_entry(self, _get_roles):
		from erpnext_s3_integration.permissions import can_open_object_storage_app

		self.assertFalse(can_open_object_storage_app())


class TestRestoreRoleAccess(UnitTestCase):
	def test_allowed_business_role_can_request_restore(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			can_request_restore,
		)

		settings = frappe._dict(
			allow_self_service_restore=1,
			restore_roles=[frappe._dict(role="Stock Manager")],
		)
		with patch.object(frappe, "get_roles", return_value=["Stock Manager"]):
			self.assertTrue(can_request_restore("warehouse@example.test", settings))

	def test_unlisted_or_disabled_business_role_cannot_request_restore(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			can_request_restore,
		)

		settings = frappe._dict(
			allow_self_service_restore=1,
			restore_roles=[frappe._dict(role="Stock Manager")],
		)
		with patch.object(frappe, "get_roles", return_value=["Sales User"]):
			self.assertFalse(can_request_restore("sales@example.test", settings))
		settings.allow_self_service_restore = 0
		with patch.object(frappe, "get_roles", return_value=["Stock Manager"]):
			self.assertFalse(can_request_restore("warehouse@example.test", settings))

	def test_system_manager_can_request_restore_without_configured_roles(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			can_request_restore,
		)

		settings = frappe._dict(allow_self_service_restore=0, restore_roles=[])
		with patch.object(frappe, "get_roles", return_value=["System Manager"]):
			self.assertTrue(can_request_restore("admin@example.test", settings))

	def test_unlisted_role_cannot_list_restore_requests(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			get_permission_query_conditions,
		)

		settings = frappe._dict(
			allow_self_service_restore=1,
			restore_roles=[frappe._dict(role="Stock Manager")],
		)
		with (
			patch.object(frappe, "get_roles", return_value=["Sales User"]),
			patch.object(frappe, "get_single", return_value=settings),
		):
			self.assertEqual(get_permission_query_conditions("sales@example.test"), "1=0")

	def test_allowed_role_lists_only_own_requests_for_readable_files(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			get_permission_query_conditions,
		)

		settings = frappe._dict(
			allow_self_service_restore=1,
			restore_roles=[frappe._dict(role="Stock Manager")],
		)
		user = "warehouse@example.test"
		requests = [
			frappe._dict(name="OSR-1", file="FILE-1"),
			frappe._dict(name="OSR-2", file="FILE-2"),
		]
		files = [frappe._dict(name="FILE-1"), frappe._dict(name="FILE-2")]
		file_docs = {
			"FILE-1": frappe._dict(doctype="File", name="FILE-1"),
			"FILE-2": frappe._dict(doctype="File", name="FILE-2"),
		}
		with (
			patch.object(frappe, "get_roles", return_value=["Stock Manager"]),
			patch.object(frappe, "get_single", return_value=settings),
			patch.object(frappe, "get_all", side_effect=[requests, files]),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda values: file_docs[values["name"]],
			),
			patch.object(
				frappe,
				"has_permission",
				side_effect=lambda _doctype, _ptype, doc, user: doc.name == "FILE-1",
			),
		):
			condition = get_permission_query_conditions(user)

		self.assertIn("OSR-1", condition)
		self.assertNotIn("OSR-2", condition)
		self.assertIn("requested_by", condition)
		self.assertIn(frappe.db.escape(user), condition)

	def test_system_manager_lists_only_requests_for_readable_files(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			get_permission_query_conditions,
		)

		requests = [frappe._dict(name="OSR-1", file="FILE-1")]
		files = [frappe._dict(name="FILE-1")]
		file_doc = frappe._dict(doctype="File", name="FILE-1")
		with (
			patch.object(frappe, "get_roles", return_value=["System Manager"]),
			patch.object(frappe, "get_all", side_effect=[requests, files]),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch.object(frappe, "has_permission", return_value=True),
		):
			condition = get_permission_query_conditions("admin@example.test")

		self.assertIn("OSR-1", condition)
		self.assertNotIn("requested_by", condition)

	def test_create_permission_does_not_require_request_owner_before_insert(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			has_permission,
		)

		settings = frappe._dict(
			allow_self_service_restore=1,
			restore_roles=[frappe._dict(role="Stock Manager")],
		)
		doc = frappe._dict(file="FILE-1", requested_by=None)
		with (
			patch.object(frappe, "get_roles", return_value=["Stock Manager"]),
			patch.object(frappe, "get_single", return_value=settings),
			patch.object(frappe, "has_permission") as file_permission,
		):
			self.assertTrue(has_permission(doc, ptype="create", user="warehouse@example.test"))
			file_permission.assert_not_called()

		with patch.object(frappe, "get_roles", return_value=["Sales User"]):
			self.assertFalse(has_permission(doc, ptype="create", user="sales@example.test"))

		settings.allow_self_service_restore = 0
		with patch.object(frappe, "get_roles", return_value=["Stock Manager"]):
			self.assertFalse(has_permission(doc, ptype="create", user="warehouse@example.test"))

	def test_restore_request_document_access_requires_file_read_for_every_role(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_restore_request.object_restore_request import (
			has_permission,
		)

		settings = frappe._dict(
			allow_self_service_restore=1,
			restore_roles=[frappe._dict(role="Stock Manager")],
		)
		doc = frappe._dict(requested_by="warehouse@example.test", file="FILE-1")
		file_doc = frappe._dict(doctype="File", name="FILE-1")
		with (
			patch.object(frappe, "get_roles", return_value=["Stock Manager"]),
			patch.object(frappe, "get_single", return_value=settings),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch.object(frappe, "has_permission", return_value=False),
		):
			self.assertFalse(has_permission(doc, user="warehouse@example.test"))

		with (
			patch.object(frappe, "get_roles", return_value=["System Manager"]),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch.object(frappe, "has_permission", return_value=False),
		):
			self.assertFalse(has_permission(doc, user="manager@example.test"))


class TestFileStatusPermission(UnitTestCase):
	@patch("erpnext_s3_integration.api._authorized_file")
	@patch("erpnext_s3_integration.api.ObjectStorageService")
	@patch("erpnext_s3_integration.api.frappe.db.get_value")
	@patch("erpnext_s3_integration.api.frappe.get_roles", return_value=["Stock Manager"])
	def test_status_hides_another_users_restore_request(
		self, _get_roles, get_value, service_class, authorized_file
	):
		settings, file_doc = self._archive_status_fixtures()
		authorized_file.return_value = file_doc
		service_class.return_value.backend.head.return_value = ObjectInfo(
			"key", 10, "text/plain", storage_class="Archive"
		)
		get_value.return_value = frappe._dict(
			name="OSR-OTHER",
			requested_by="other@example.test",
			status="Restoring",
		)
		with (
			patch.dict(frappe.session, {"user": "warehouse@example.test"}),
			patch.object(frappe, "get_single", return_value=settings),
		):
			result = get_file_status("key")

		self.assertIsNone(result["restore_request"])
		self.assertFalse(result["can_request_restore"])
		filters = get_value.call_args.args[1]
		self.assertNotIn("requested_by", filters)

	@patch("erpnext_s3_integration.api._authorized_file")
	@patch("erpnext_s3_integration.api.ObjectStorageService")
	@patch("erpnext_s3_integration.api.frappe.db.get_value")
	@patch("erpnext_s3_integration.api.frappe.get_roles", return_value=["Stock Manager"])
	def test_status_shows_the_users_own_restore_request(
		self, _get_roles, get_value, service_class, authorized_file
	):
		settings, file_doc = self._archive_status_fixtures()
		authorized_file.return_value = file_doc
		service_class.return_value.backend.head.return_value = ObjectInfo(
			"key", 10, "text/plain", storage_class="Archive"
		)
		get_value.return_value = frappe._dict(
			name="OSR-OWN",
			file="FILE-1",
			requested_by="warehouse@example.test",
			status="Restoring",
		)
		with (
			patch.dict(frappe.session, {"user": "warehouse@example.test"}),
			patch.object(frappe, "get_single", return_value=settings),
			patch.object(frappe, "get_doc", return_value=frappe._dict(doctype="File", name="FILE-1")),
			patch.object(frappe, "has_permission", return_value=True),
		):
			result = get_file_status("key")

		self.assertEqual(result["restore_request"]["name"], "OSR-OWN")
		self.assertFalse(result["can_request_restore"])
		self.assertNotIn("requested_by", result["restore_request"])

	def test_status_shows_system_manager_request_after_file_read(self):
		settings, file_doc = self._archive_status_fixtures()
		with (
			patch.dict(frappe.session, {"user": "manager@example.test"}),
			patch.object(frappe, "get_roles", return_value=["System Manager"]),
			patch.object(frappe, "get_single", return_value=settings),
			patch("erpnext_s3_integration.api._authorized_file", return_value=file_doc),
			patch("erpnext_s3_integration.api.ObjectStorageService") as service_class,
			patch.object(
				frappe.db,
				"get_value",
				return_value=frappe._dict(
					name="OSR-OTHER", file="FILE-1", requested_by="warehouse@example.test", status="Restoring"
				),
			),
			patch.object(frappe, "get_doc", return_value=frappe._dict(doctype="File", name="FILE-1")),
			patch.object(frappe, "has_permission", return_value=True),
		):
			service_class.return_value.backend.head.return_value = ObjectInfo(
				"key", 10, "text/plain", storage_class="Archive"
			)
			result = get_file_status("key")

		self.assertEqual(result["restore_request"]["name"], "OSR-OTHER")
		self.assertFalse(result["can_request_restore"])

	def test_status_hides_request_when_original_file_was_deleted(self):
		settings, file_doc = self._archive_status_fixtures()
		with (
			patch.dict(frappe.session, {"user": "warehouse@example.test"}),
			patch.object(frappe, "get_roles", return_value=["Stock Manager"]),
			patch.object(frappe, "get_single", return_value=settings),
			patch("erpnext_s3_integration.api._authorized_file", return_value=file_doc),
			patch("erpnext_s3_integration.api.ObjectStorageService") as service_class,
			patch.object(
				frappe.db,
				"get_value",
				return_value=frappe._dict(
					name="OSR-DELETED",
					file="FILE-DELETED",
					requested_by="warehouse@example.test",
					status="Restoring",
				),
			),
			patch.object(frappe, "get_doc", side_effect=frappe.DoesNotExistError),
			patch.object(frappe, "has_permission") as has_permission,
		):
			service_class.return_value.backend.head.return_value = ObjectInfo(
				"key", 10, "text/plain", storage_class="Archive"
			)
			result = get_file_status("key")

		self.assertIsNone(result["restore_request"])
		self.assertFalse(result["can_request_restore"])
		has_permission.assert_not_called()

	def test_status_hides_request_for_inaccessible_shared_file(self):
		settings, file_doc = self._archive_status_fixtures()
		with (
			patch.dict(frappe.session, {"user": "warehouse@example.test"}),
			patch.object(frappe, "get_roles", return_value=["Stock Manager"]),
			patch.object(frappe, "get_single", return_value=settings),
			patch("erpnext_s3_integration.api._authorized_file", return_value=file_doc),
			patch("erpnext_s3_integration.api.ObjectStorageService") as service_class,
			patch.object(
				frappe.db,
				"get_value",
				return_value=frappe._dict(
					name="OSR-SHARED", file="FILE-OTHER", requested_by="warehouse@example.test"
				),
			),
			patch.object(frappe, "get_doc", return_value=frappe._dict(doctype="File", name="FILE-OTHER")),
			patch.object(frappe, "has_permission", return_value=False),
		):
			service_class.return_value.backend.head.return_value = ObjectInfo(
				"key", 10, "text/plain", storage_class="Archive"
			)
			result = get_file_status("key")

		self.assertIsNone(result["restore_request"])
		self.assertFalse(result["can_request_restore"])

	@staticmethod
	def _archive_status_fixtures():
		settings = frappe._dict(
			allow_self_service_restore=1,
			restore_roles=[frappe._dict(role="Stock Manager")],
			enable_range_requests=1,
		)
		file_doc = frappe._dict(
			name="FILE-1",
			file_name="archive.txt",
			object_storage_key="key",
			object_storage_profile="Attachments",
			is_private=1,
		)
		return settings, file_doc


class TestDownloadFilePermission(UnitTestCase):
	def test_rejected_file_does_not_block_another_eligible_reference(self):
		denied = frappe._dict(name="FILE-DENIED", object_storage_key="key")
		allowed = frappe._dict(name="FILE-ALLOWED", object_storage_key="key")
		docs = {
			"FILE-DENIED": frappe._dict(name="FILE-DENIED", object_storage_key="key", is_private=1),
			"FILE-ALLOWED": frappe._dict(name="FILE-ALLOWED", object_storage_key="key", is_private=1),
		}
		for doc in docs.values():
			doc.is_downloadable = lambda: True
		with (
			patch.dict(frappe.session, {"user": "warehouse@example.test"}),
			patch.object(frappe, "get_all", return_value=[denied, allowed]) as get_all,
			patch.object(frappe, "get_doc", side_effect=lambda **data: docs[data["name"]]),
			patch.object(
				frappe, "has_permission", side_effect=lambda *a, **k: k["doc"].name == "FILE-ALLOWED"
			),
		):
			self.assertEqual(_authorized_file("key").name, "FILE-ALLOWED")
			get_all.assert_called_once()

	def test_denied_file_read_rejects_download(self):
		file_data = frappe._dict(name="FILE-1", object_storage_key="key")
		file_doc = frappe._dict(name="FILE-1", object_storage_key="key", is_private=1)
		file_doc.is_downloadable = lambda: True
		with (
			patch.dict(frappe.session, {"user": "warehouse@example.test"}),
			patch.object(frappe, "get_all", side_effect=[[file_data], [], []]),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch.object(frappe, "has_permission", return_value=False),
		):
			with self.assertRaises(frappe.PermissionError):
				_authorized_file("key")

	def test_guest_public_download_checks_all_file_permission_hooks(self):
		file_data = frappe._dict(name="FILE-1", object_storage_key="key")
		file_doc = frappe._dict(name="FILE-1", object_storage_key="key", is_private=0)
		file_doc.is_downloadable = lambda: True
		with (
			patch.dict(frappe.session, {"user": "Guest"}),
			patch.object(frappe, "get_all", return_value=[file_data]),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch("erpnext_s3_integration.api.has_controller_permissions", return_value=False) as hooks,
		):
			with self.assertRaises(frappe.PermissionError):
				_authorized_file("key")
			hooks.assert_called()
			hooks.return_value = True
			self.assertEqual(_authorized_file("key").name, "FILE-1")

	def test_guest_cannot_download_private_file(self):
		file_data = frappe._dict(name="FILE-1", object_storage_key="key")
		file_doc = frappe._dict(name="FILE-1", object_storage_key="key", is_private=1)
		file_doc.is_downloadable = lambda: False
		with (
			patch.dict(frappe.session, {"user": "Guest"}),
			patch.object(frappe, "get_all", return_value=[file_data]),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch("erpnext_s3_integration.api.has_controller_permissions") as hooks,
		):
			with self.assertRaises(frappe.PermissionError):
				_authorized_file("key")
			hooks.assert_not_called()

	def test_administrator_can_download_authorized_file(self):
		file_data = frappe._dict(name="FILE-1", object_storage_key="key")
		file_doc = frappe._dict(name="FILE-1", object_storage_key="key", is_private=1)
		file_doc.is_downloadable = lambda: True
		with (
			patch.dict(frappe.session, {"user": "Administrator"}),
			patch.object(frappe, "get_all", return_value=[file_data]),
			patch.object(frappe, "get_doc", return_value=file_doc),
		):
			self.assertEqual(_authorized_file("key").name, "FILE-1")

	def test_object_key_lookup_also_checks_cross_app_file_access(self):
		file_data = frappe._dict(name="FILE-1", object_storage_key="key")
		file_doc = frappe._dict(name="FILE-1", object_storage_key="key", is_private=1)
		file_doc.is_downloadable = lambda: True
		with (
			patch.dict(frappe.session, {"user": "warehouse@example.test"}),
			patch.object(frappe, "get_all", side_effect=[[], [file_data]]),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch.object(frappe, "has_permission", return_value=True) as read_permission,
		):
			self.assertEqual(_authorized_file("key").name, "FILE-1")
			read_permission.assert_called_once()


class TestKeysAndRanges(UnitTestCase):
	def test_content_hash_key_does_not_include_filename(self):
		key = generate_object_key("a1b2c3d4e5f6", True, "erpnext/site-a")
		self.assertEqual(key, "erpnext/site-a/attachments/private/a1/b2/a1b2c3d4e5f6")

	@patch("erpnext_s3_integration.file_hooks.ObjectStorageService")
	@patch("erpnext_s3_integration.file_hooks.frappe.get_single")
	@patch("erpnext_s3_integration.file_hooks.attachment_storage_enabled", return_value=True)
	def test_upload_preserves_unicode_filename(self, _enabled, get_single, service_class):
		get_single.return_value = frappe._dict(attachment_storage_profile="Attachments")
		service = service_class.return_value
		service.profile = frappe._dict(prefix="site-a")
		file_doc = frappe._dict(
			doctype="File",
			file_name="供应商合同.pdf",
			content=b"content",
			_content=b"content",
			content_hash="040f06fd774092478d450774f5ba30c5da78acc8",
			is_private=1,
			content_type="application/pdf",
		)
		with patch(
			"erpnext_s3_integration.file_hooks.hold_object_storage_lock",
			return_value={"key": b"lock", "token": "token"},
		):
			result = write_file_to_object_storage(file_doc)
		self.assertEqual(file_doc.file_name, "供应商合同.pdf")
		self.assertNotIn("供应商合同", file_doc.object_storage_key)
		self.assertEqual(result["object_storage_profile"], "Attachments")
		self.assertTrue(result["file_url"].endswith("/供应商合同.pdf"))
		service.put.assert_called_once()
		metadata = service.put.call_args.kwargs["metadata"]
		self.assertEqual(metadata, {"content-hash": file_doc.content_hash})
		self.assertNotIn("original-filename-utf8", metadata)

	def test_range_header_variants(self):
		self.assertEqual(parse_range_header("bytes=2-5", 10), (2, 5))
		self.assertEqual(parse_range_header("bytes=7-", 10), (7, 9))
		self.assertEqual(parse_range_header("bytes=-3", 10), (7, 9))
		with self.assertRaises(ValueError):
			parse_range_header("bytes=10-11", 10)
		with self.assertRaises(ValueError):
			parse_range_header("bytes=0-1,4-5", 10)

	@patch("erpnext_s3_integration.file_hooks._register_rollback_cleanup")
	@patch("erpnext_s3_integration.file_hooks.ObjectStorageService")
	@patch("erpnext_s3_integration.file_hooks.frappe.get_single")
	@patch("erpnext_s3_integration.file_hooks.attachment_storage_enabled", return_value=True)
	def test_legacy_file_manager_upload_uses_same_private_hash_key(
		self, _enabled, get_single, service_class, register_cleanup
	):
		get_single.return_value = frappe._dict(attachment_storage_profile="Attachments")
		service = service_class.return_value
		service.profile = frappe._dict(name="Attachments", prefix="site-a")
		with patch(
			"erpnext_s3_integration.file_hooks.hold_object_storage_lock",
			return_value={"key": b"lock", "token": "token"},
		):
			result = write_file_to_object_storage(
				"旧接口合同.pdf", b"legacy-content", content_type="application/pdf", is_private=1
			)
		self.assertTrue(result["file_url"].startswith("/s3/site-a/attachments/private/"))
		self.assertTrue(result["file_url"].endswith("/旧接口合同.pdf"))
		self.assertNotIn("旧接口合同", result["object_storage_key"])
		service.put.assert_called_once()
		register_cleanup.assert_called_once()

	@patch("erpnext_s3_integration.api.ObjectStorageService")
	@patch("erpnext_s3_integration.api._authorized_file")
	@patch("erpnext_s3_integration.api.frappe.get_single")
	def test_download_response_has_206_and_unicode_filename(self, get_single, authorized_file, service_class):
		from erpnext_s3_integration.api import get_file

		get_single.return_value = frappe._dict(enable_range_requests=1)
		authorized_file.return_value = frappe._dict(
			file_name="合同.html",
			name="FILE-1",
			file_url="/s3/key/合同.html",
			object_storage_key="key",
			object_storage_profile="Attachments",
			is_private=1,
		)
		backend = service_class.return_value.backend
		backend.head.return_value = ObjectInfo("key", 6, "text/html", etag="etag")
		backend.get.return_value = ObjectStream(
			io.BytesIO(b"bcd"),
			ObjectInfo("key", 3, "text/html", etag="etag"),
			"bytes 1-3/6",
		)
		frappe.local.form_dict = frappe._dict(key="key/合同.html")
		frappe.local.request = frappe._dict(environ={}, headers={"Range": "bytes=1-3"})
		response = get_file()
		self.assertEqual(response.status_code, 206)
		self.assertEqual(response.headers["Content-Range"], "bytes 1-3/6")
		self.assertIn("%E5%90%88%E5%90%8C.html", response.headers["Content-Disposition"])
		self.assertEqual(response.headers["Content-Security-Policy"], "sandbox")
		backend.head.assert_called_once_with("key")
		backend.get.assert_called_once_with("key", (1, 3))
		response.close()

	@patch("erpnext_s3_integration.api.frappe.get_doc")
	@patch("erpnext_s3_integration.api.frappe.get_all")
	def test_object_key_lookup_resolves_authorized_shared_reference(self, get_all, get_doc):
		get_all.side_effect = [[], [{"name": "FILE-1"}]]
		file_doc = frappe._dict(name="FILE-1", object_storage_key="key")
		file_doc.is_downloadable = MagicMock(return_value=True)
		get_doc.return_value = file_doc

		self.assertIs(_authorized_file("key"), file_doc)
		self.assertEqual(
			get_all.call_args_list,
			[
				call("File", filters={"file_url": "/s3/key"}, fields="*"),
				call("File", filters={"object_storage_key": "key"}, fields="*"),
			],
		)

	@patch("erpnext_s3_integration.api.frappe.get_doc")
	@patch("erpnext_s3_integration.api.frappe.get_all", return_value=[{"name": "FILE-1"}])
	def test_object_key_lookup_rejects_unauthorized_references(self, _get_all, get_doc):
		file_doc = frappe._dict(name="FILE-1", object_storage_key="key")
		file_doc.is_downloadable = MagicMock(return_value=False)
		get_doc.return_value = file_doc

		with self.assertRaises(frappe.PermissionError):
			_authorized_file("key")

	def test_object_locks_are_scoped_to_storage_profile_and_key(self):
		cache = _MemoryObjectCache()
		with patch("erpnext_s3_integration.file_hooks.frappe.cache", return_value=cache):
			attachment_lock = file_hooks._acquire_object_storage_lock("Attachments", "key")
			backup_lock = file_hooks._acquire_object_storage_lock("Backups", "key")
			other_object_lock = file_hooks._acquire_object_storage_lock("Attachments", "other-key")
			self.assertEqual(len({attachment_lock["key"], backup_lock["key"], other_object_lock["key"]}), 3)
			for object_lock in (attachment_lock, backup_lock, other_object_lock):
				file_hooks._release_object_storage_lock(object_lock)

	def test_new_reference_checks_object_while_holding_its_lock(self):
		file_doc = frappe._dict(
			file_url="/s3/attachments/private/hash",
			object_storage_profile="Attachments",
			object_storage_key="attachments/private/hash",
			flags=frappe._dict(),
		)
		object_lock = {"key": b"lock", "token": "token"}
		with (
			patch(
				"erpnext_s3_integration.file_hooks.hold_object_storage_lock", return_value=object_lock
			) as hold_lock,
			patch("erpnext_s3_integration.file_hooks.ObjectStorageService") as service_class,
		):
			service_class.return_value.backend.head.return_value = ObjectInfo("attachments/private/hash")
			file_hooks.lock_existing_object_reference(file_doc)

		hold_lock.assert_called_once_with("Attachments", "attachments/private/hash")
		service_class.assert_called_once_with("Attachments", require_enabled=False)
		service_class.return_value.backend.head.assert_called_once_with("attachments/private/hash")
		self.assertIs(file_doc.flags.object_storage_lock, object_lock)

	def test_new_reference_rejects_object_missing_after_last_reference_delete(self):
		file_doc = frappe._dict(
			file_url="/s3/attachments/private/hash",
			object_storage_profile="Attachments",
			object_storage_key="attachments/private/hash",
			flags=frappe._dict(),
		)
		with (
			patch("erpnext_s3_integration.file_hooks.hold_object_storage_lock"),
			patch("erpnext_s3_integration.file_hooks.ObjectStorageService") as service_class,
		):
			service_class.return_value.backend.head.return_value = None
			with self.assertRaises(frappe.ValidationError):
				file_hooks.lock_existing_object_reference(file_doc)

	def test_object_lock_release_failure_is_logged_without_failing_commit_callback(self):
		with (
			patch("erpnext_s3_integration.file_hooks.frappe.cache") as cache,
			patch("erpnext_s3_integration.file_hooks.frappe.log_error") as log_error,
		):
			cache.return_value.eval.side_effect = ConnectionError("Redis unavailable")
			file_hooks._release_object_storage_lock({"key": b"lock", "token": "token"})

		log_error.assert_called_once()

	def test_rollback_cleanup_keeps_object_lock_until_file_cleanup(self):
		cache = _MemoryObjectCache()
		after_commit = _CallbackQueue()
		after_rollback = _CallbackQueue()
		database = frappe._dict(after_commit=after_commit, after_rollback=after_rollback)
		cleanup_observations = []

		with (
			patch("erpnext_s3_integration.file_hooks.frappe.cache", return_value=cache),
			patch("erpnext_s3_integration.file_hooks.frappe.db", database),
			patch.object(frappe.local, "object_storage_object_locks", {}, create=True),
		):
			object_lock = file_hooks.hold_object_storage_lock("Attachments", "key")
			after_rollback.add(lambda: cleanup_observations.append(object_lock["key"] in cache.values))
			after_rollback.run()

		self.assertEqual(cleanup_observations, [True])
		self.assertNotIn(object_lock["key"], cache.values)

	def test_delete_job_deduplication_includes_storage_profile(self):
		after_commit = _CallbackQueue()
		with (
			patch("erpnext_s3_integration.file_hooks.frappe.db.get_single_value", return_value=1),
			patch("erpnext_s3_integration.file_hooks.frappe.db.after_commit", after_commit),
			patch("erpnext_s3_integration.file_hooks.frappe.enqueue") as enqueue,
		):
			for profile_name in ("Attachments", "Archive"):
				file_doc = frappe._dict(
					file_url="/s3/attachments/private/hash",
					object_storage_profile=profile_name,
					object_storage_key="attachments/private/hash",
					flags=frappe._dict(new_file=0),
				)
				file_hooks.delete_file_data_content(file_doc)
			after_commit.run()

		self.assertEqual(enqueue.call_count, 2)
		self.assertNotEqual(
			enqueue.call_args_list[0].kwargs["job_id"],
			enqueue.call_args_list[1].kwargs["job_id"],
		)

	def test_reclassification_job_deduplication_includes_storage_profile(self):
		from erpnext_s3_integration.object_storage.classification import (
			enqueue_shared_object_reclassification,
		)

		with patch("erpnext_s3_integration.object_storage.classification.frappe.enqueue") as enqueue:
			for profile_name in ("Attachments", "Archive"):
				enqueue_shared_object_reclassification(
					frappe._dict(object_storage_profile=profile_name, object_storage_key="same-key")
				)

		self.assertNotEqual(
			enqueue.call_args_list[0].kwargs["job_id"],
			enqueue.call_args_list[1].kwargs["job_id"],
		)

	def test_last_reference_delete_uses_provider_without_version_id(self):
		with (
			patch("erpnext_s3_integration.file_hooks._acquire_object_storage_lock", return_value={"key": b"lock", "token": "t"}),
			patch("erpnext_s3_integration.file_hooks._release_object_storage_lock") as release,
			patch("erpnext_s3_integration.file_hooks.ObjectStorageService") as service_class,
			patch("erpnext_s3_integration.file_hooks.frappe.db.exists", return_value=False),
		):
			_delete_if_unreferenced("Attachments", "key")
		service_class.assert_called_once_with("Attachments", require_enabled=False)
		service_class.return_value.backend.delete.assert_called_once_with("key")
		release.assert_called_once()

	def test_shared_reference_prevents_provider_delete(self):
		with (
			patch("erpnext_s3_integration.file_hooks._acquire_object_storage_lock", return_value={"key": b"lock", "token": "t"}),
			patch("erpnext_s3_integration.file_hooks._release_object_storage_lock") as release,
			patch("erpnext_s3_integration.file_hooks.ObjectStorageService") as service_class,
			patch("erpnext_s3_integration.file_hooks.frappe.db.exists", return_value=True),
		):
			_delete_if_unreferenced("Attachments", "key")
		service_class.assert_not_called()
		release.assert_called_once()

	def test_delete_waits_for_inflight_upload_lock_before_checking_references(self):
		cache = _MemoryObjectCache()
		with (
			patch("erpnext_s3_integration.file_hooks.frappe.cache", return_value=cache),
			patch("erpnext_s3_integration.file_hooks.OBJECT_LOCK_WAIT_SECONDS", 0),
			patch("erpnext_s3_integration.file_hooks.frappe.db.exists") as exists,
			patch("erpnext_s3_integration.file_hooks.ObjectStorageService") as service_class,
		):
			upload_lock = file_hooks._acquire_object_storage_lock("Attachments", "key")
			with self.assertRaises(frappe.ValidationError):
				_delete_if_unreferenced("Attachments", "key")
			exists.assert_not_called()
			service_class.assert_not_called()

			file_hooks._release_object_storage_lock(upload_lock)
			exists.return_value = True
			_delete_if_unreferenced("Attachments", "key")
			exists.assert_called_once()
			service_class.assert_not_called()


class TestClassification(UnitTestCase):
	def setUp(self):
		self.file = frappe._dict(
			file_name="合同.PDF",
			attached_to_doctype="Sales Invoice",
			attached_to_field="invoice_copy",
			retention_override=None,
		)

	def test_precedence_is_manual_then_field_then_doctype_then_mime(self):
		rules = [
			_rule("MIME Type", "archive-delete", mime_type="application/pdf", priority=1),
			_rule("DocType", "permanent-hot", reference_doctype="Sales Invoice", priority=1),
			_rule(
				"DocType and Field",
				"permanent-hot",
				reference_doctype="Sales Invoice",
				reference_field="invoice_copy",
				priority=50,
			),
		]
		self.assertEqual(classify_file(self.file, rules).policy, "permanent-hot")
		self.file.retention_override = "archive-delete"
		self.assertEqual(classify_file(self.file, rules).source, "Manual File Override")

	def test_unmatched_file_uses_configured_default(self):
		self.file.attached_to_doctype = "ToDo"
		self.assertEqual(classify_file(self.file, [], "unclassified").policy, "unclassified")

	def test_shared_object_uses_hottest_classification(self):
		classifications = [
			Classification("archive-delete", "DocType"),
			Classification("permanent-hot", "Manual File Override"),
			Classification("permanent-hot", "MIME Type"),
		]
		self.assertEqual(choose_hottest(classifications).policy, "permanent-hot")

	def test_all_unmatched_files_keep_safe_unclassified_default(self):
		settings = frappe._dict(default_retention_policy="unclassified")
		self.assertEqual(get_default_retention_policy(settings, "Attachments"), "unclassified")
		self.assertEqual(get_default_retention_policy(settings, "Backups"), "unclassified")


def _rule(scope, policy, priority=100, **values):
	return frappe._dict(
		enabled=1, scope=scope, retention_policy=policy, priority=priority, **values
	)


class TestRamPolicy(UnitTestCase):
	def test_backup_policy_is_prefix_scoped_without_wildcard_actions(self):
		from erpnext_s3_integration.object_storage.ram_policy import build_ram_policy

		profile = frappe._dict(
			provider="Alibaba Cloud OSS",
			purpose="Backups",
			bucket="private-backups",
			prefix="erpnext/site-a",
		)
		settings = frappe._dict(backup_retention_days=365, lifecycle_reviewed=1)
		policy = build_ram_policy(profile, settings)
		actions = [action for statement in policy["Statement"] for action in statement["Action"]]
		self.assertNotIn("oss:*", actions)
		self.assertIn("oss:RestoreObject", actions)
		self.assertIn("oss:GetBucketInfo", actions)
		self.assertEqual(
			policy["Statement"][1]["Condition"]["StringLike"]["oss:Prefix"], ["erpnext/site-a/*"]
		)

	def test_attachment_policy_skips_disabled_tag_delete_and_restore(self):
		from erpnext_s3_integration.object_storage.ram_policy import build_ram_policy

		profile = frappe._dict(purpose="Attachments", bucket="attachments", prefix="site-a")
		settings = frappe._dict(
			delete_on_last_reference=0,
			enable_auto_classification=0,
			enable_archive_restore=0,
		)
		policy = build_ram_policy(profile, settings)
		actions = policy["Statement"][0]["Action"]
		bucket_actions = policy["Statement"][-1]["Action"]
		self.assertNotIn("oss:DeleteObject", actions)
		self.assertNotIn("oss:PutObjectTagging", actions)
		self.assertNotIn("oss:RestoreObject", actions)
		self.assertNotIn("oss:ListObjects", actions)
		self.assertEqual(bucket_actions, ["oss:GetBucketInfo", "oss:GetBucketLifecycle"])


class TestSetupDefaults(UnitTestCase):
	@patch("erpnext_s3_integration.setup.frappe.db.set_single_value")
	@patch("erpnext_s3_integration.setup.frappe.get_meta")
	@patch("erpnext_s3_integration.setup.frappe.db.get_singles_dict")
	def test_missing_single_settings_receive_defaults(self, get_singles_dict, get_meta, set_single_value):
		from erpnext_s3_integration.setup import _seed_missing_settings_defaults

		get_singles_dict.return_value = {"restore_days": "7"}
		get_meta.return_value.fields = [
			frappe._dict(fieldname="restore_days", default="1"),
			frappe._dict(fieldname="restore_check_interval_minutes", default="15"),
			frappe._dict(fieldname="restore_retry_limit", default="3"),
			frappe._dict(fieldname="last_backup_sync", default=None),
		]

		_seed_missing_settings_defaults()

		set_single_value.assert_called_once_with(
			"Object Storage Settings",
			{
				"restore_check_interval_minutes": "15",
				"restore_retry_limit": "3",
			},
			update_modified=False,
		)

	def test_recommended_archive_defaults(self):
		from erpnext_s3_integration.setup import RECOMMENDED_ATTACHMENT_LIFECYCLE
		self.assertEqual(RECOMMENDED_ATTACHMENT_LIFECYCLE, (30, 90, 0, 365))


class TestSetupAssistantLifecycle(UnitTestCase):
	@patch("erpnext_s3_integration.object_storage.setup_assistant._profile")
	def test_attention_message_uses_fixed_archive_days(self, get_profile):
		from erpnext_s3_integration.object_storage.bucket_setup import (
			bucket_verification_fingerprint,
		)
		from erpnext_s3_integration.object_storage.setup_assistant import _attachment_archive

		profile = frappe._dict(
			name="Attachments",
			provider="Alibaba Cloud OSS",
			purpose="Attachments",
			environment="Production",
			region="ap-southeast-5",
			endpoint_url="https://oss-ap-southeast-5-internal.aliyuncs.com",
			bucket="attachments",
			prefix="",
		)
		profile.last_bucket_verification_fingerprint = bucket_verification_fingerprint(profile)
		get_profile.return_value = profile
		settings = frappe._dict(
			enable_attachment_storage=1,
			attachment_storage_profile=profile.name,
			attachment_lifecycle_reviewed=0,
			attachment_lifecycle_ia_days=20,
			attachment_lifecycle_archive_days=60,
			attachment_lifecycle_cold_archive_days=365,
			attachment_lifecycle_delete_days=0,
		)
		feature = _attachment_archive(settings)
		self.assertIn("30d IA → 90d Archive", feature["summary"])


	@patch("erpnext_s3_integration.object_storage.setup_assistant._profile")
	def test_lifecycle_snapshot_reads_verified_provider_rules(self, get_profile):
		import json

		from erpnext_s3_integration.object_storage.bucket_setup import (
			bucket_verification_fingerprint,
		)
		from erpnext_s3_integration.object_storage.setup_assistant import (
			_attachment_lifecycle_verification,
		)

		profile = frappe._dict(
			name="Attachments",
			provider="Alibaba Cloud OSS",
			purpose="Attachments",
			environment="Production",
			region="ap-southeast-5",
			endpoint_url="https://oss-ap-southeast-5-internal.aliyuncs.com",
			bucket="attachments",
			prefix="",
			last_bucket_verified_at="2026-11-01 10:00:00",
			last_bucket_verification_details=json.dumps(
				[
					{"code": "LIFECYCLE", "status": "Passed", "actual": "30d IA → 90d Archive → 730d Delete"},
					{"code": "LIFECYCLE_KEEP", "status": "Passed", "actual": "30d IA → 90d Archive → Never delete"},
				]
			),
		)
		profile.last_bucket_verification_fingerprint = bucket_verification_fingerprint(profile)
		get_profile.return_value = profile
		settings = frappe._dict(attachment_storage_profile="Attachments")
		snapshot = _attachment_lifecycle_verification(settings)
		self.assertEqual(snapshot["profile"], "Attachments")
		self.assertEqual(snapshot["checks"][0]["actual"], "30d IA → 90d Archive → 730d Delete")
		self.assertEqual(snapshot["checked_at"], "2026-11-01 10:00:00")
		self.assertEqual(snapshot["state"], "Verification Required")
		from erpnext_s3_integration.object_storage.setup_assistant import _attachment_archive

		settings.update({
			"enable_attachment_storage": 1,
			"attachment_lifecycle_reviewed": 1,
			"attachment_lifecycle_ia_days": 30,
			"attachment_lifecycle_archive_days": 90,
			"attachment_lifecycle_cold_archive_days": 0,
			"attachment_lifecycle_delete_days": 365,
		})
		feature = _attachment_archive(settings)
		self.assertEqual(feature["status"], "Available")
		self.assertEqual(_attachment_lifecycle_verification(settings)["state"], "Verified")
		checks = json.loads(profile.last_bucket_verification_details)
		checks.append({"code": "LIFECYCLE_SCOPE", "status": "Warning"})
		profile.last_bucket_verification_details = json.dumps(checks)
		self.assertEqual(_attachment_lifecycle_verification(settings)["state"], "Needs Attention")
		self.assertEqual(_attachment_archive(settings)["status"], "Needs Attention")
		profile.last_bucket_verification_details = json.dumps(checks[:2])
		self.assertIn("730d Delete", feature["summary"])
		self.assertNotIn("365d Delete", feature["summary"])


		profile.last_bucket_verification_fingerprint = "different"
		stale = _attachment_lifecycle_verification(settings)
		self.assertIsNone(stale["checked_at"])
		self.assertEqual(stale["checks"], [])
		self.assertEqual(stale["state"], "Verification Required")


class TestBucketSetup(UnitTestCase):
	@patch("erpnext_s3_integration.object_storage.bucket_setup.AlibabaOSSBackend")
	def test_production_bucket_requires_zrs_but_missing_lifecycle_is_only_a_warning(self, backend_class):
		import alibabacloud_oss_v2 as oss

		from erpnext_s3_integration.object_storage.bucket_setup import inspect_bucket_configuration

		backend_class.return_value.client.get_bucket_info.return_value = oss.GetBucketInfoResult(
			bucket_info=oss.BucketInfo(
				location="oss-ap-southeast-5",
				acl="private",
				block_public_access=True,
				data_redundancy_type="LRS",
			)
		)
		backend_class.return_value.client.get_bucket_lifecycle.return_value = oss.GetBucketLifecycleResult(
			lifecycle_configuration=oss.LifecycleConfiguration(rules=[])
		)
		profile = frappe._dict(
			provider="Alibaba Cloud OSS",
			purpose="Attachments",
			environment="Production",
			region="ap-southeast-5",
			endpoint_url="https://oss-ap-southeast-5-internal.aliyuncs.com",
			bucket="attachments",
			prefix="",
		)
		settings = frappe._dict(
			attachment_lifecycle_ia_days=30,
			attachment_lifecycle_archive_days=90,
			attachment_lifecycle_cold_archive_days=0,
			attachment_lifecycle_delete_days=0,
		)
		result = inspect_bucket_configuration(profile, settings)
		self.assertEqual(result["status"], "Failed")
		self.assertEqual(
			{item["code"]: item["status"] for item in result["checks"]},
			{
				"REGION": "Passed",
				"PRIVATE_BUCKET": "Passed",
				"BLOCK_PUBLIC_ACCESS": "Passed",
				"REDUNDANCY": "Failed",
				"LIFECYCLE": "Warning",
				"LIFECYCLE_KEEP": "Warning",
			},
		)

	def test_recommended_attachment_lifecycle_has_two_archive_rules(self):
		from erpnext_s3_integration.object_storage.bucket_setup import build_bucket_setup_plan

		profile = frappe._dict(region="ap-southeast-5", bucket="attachments", prefix="")
		settings = frappe._dict(
			attachment_lifecycle_ia_days=30,
			attachment_lifecycle_archive_days=90,
			attachment_lifecycle_cold_archive_days=0,
			attachment_lifecycle_delete_days=0,
		)
		plan = build_bucket_setup_plan(profile, settings)
		self.assertEqual(plan["prefix"], "attachments/")
		self.assertEqual((plan["tag_key"], plan["tag_value"]), ("retention", "archive-delete"))
		self.assertEqual(
			plan["transitions"],
			[
				{"days": 30, "storage_class": "IA"},
				{"days": 90, "storage_class": "Archive"},
			],
		)
		self.assertEqual(plan["summary"], "30d IA → 90d Archive → 365d Delete; archive-keep: Never delete")
		self.assertEqual(plan["expiration_days"], 365)

	def test_attachment_lifecycle_plan_uses_fixed_transitions(self):
		from erpnext_s3_integration.object_storage.bucket_setup import build_bucket_setup_plan

		profile = frappe._dict(region="ap-southeast-5", bucket="attachments", prefix="")
		settings = frappe._dict(
			attachment_lifecycle_ia_days=30,
			attachment_lifecycle_archive_days=180,
			attachment_lifecycle_cold_archive_days=0,
			attachment_lifecycle_delete_days=0,
		)
		plan = build_bucket_setup_plan(profile, settings)
		self.assertEqual(plan["summary"], "30d IA → 90d Archive → 365d Delete; archive-keep: Never delete")
		self.assertEqual(
			plan["transitions"],
			[
				{"days": 30, "storage_class": "IA"},
				{"days": 90, "storage_class": "Archive"},
			],
		)

	def test_bucket_lifecycle_rejects_matching_but_wrong_transition_days(self):
		from erpnext_s3_integration.object_storage.bucket_setup import _lifecycle_checks

		rules = [
			frappe._dict(
				id="wrong-delete",
				status="Enabled",
				prefix="attachments/",
				tags=[frappe._dict(key="retention", value="archive-delete")],
				transitions=[
					frappe._dict(days=20, storage_class="IA"),
					frappe._dict(days=60, storage_class="Archive"),
				],
				expiration=frappe._dict(days=365),
			),
			frappe._dict(
				id="wrong-keep",
				status="Enabled",
				prefix="attachments/",
				tags=[frappe._dict(key="retention", value="archive-keep")],
				transitions=[
					frappe._dict(days=20, storage_class="IA"),
					frappe._dict(days=60, storage_class="Archive"),
				],
				expiration=None,
			),
		]
		backend = MagicMock()
		backend.client.get_bucket_lifecycle.return_value = frappe._dict(
			lifecycle_configuration=frappe._dict(rules=rules)
		)
		profile = frappe._dict(bucket="attachments", prefix="")
		settings = frappe._dict(
			attachment_lifecycle_ia_days=30,
			attachment_lifecycle_archive_days=90,
		)

		checks = _lifecycle_checks(backend, profile, settings)
		statuses = {item["code"]: item["status"] for item in checks}

		self.assertEqual(statuses["LIFECYCLE"], "Warning")
		self.assertEqual(statuses["LIFECYCLE_KEEP"], "Warning")

	def test_bucket_security_fingerprint_does_not_expire_when_lifecycle_days_change(self):
		from erpnext_s3_integration.object_storage.bucket_setup import bucket_verification_fingerprint

		profile = frappe._dict(
			provider="Alibaba Cloud OSS",
			purpose="Attachments",
			environment="Production",
			region="ap-southeast-5",
			endpoint_url="https://oss-ap-southeast-5-internal.aliyuncs.com",
			bucket="attachments",
			prefix="",
		)
		before = frappe._dict(attachment_lifecycle_ia_days=30)
		after = frappe._dict(attachment_lifecycle_ia_days=60)
		self.assertEqual(
			bucket_verification_fingerprint(profile, before),
			bucket_verification_fingerprint(profile, after),
		)

	def test_both_safe_archive_rules_are_required(self):
		from erpnext_s3_integration.object_storage.bucket_setup import attachment_lifecycle_ready

		delete = {"code": "LIFECYCLE", "status": "Passed"}
		keep = {"code": "LIFECYCLE_KEEP", "status": "Passed"}
		self.assertFalse(attachment_lifecycle_ready([delete]))
		self.assertFalse(attachment_lifecycle_ready([keep]))
		self.assertTrue(attachment_lifecycle_ready([delete, keep]))
		for code in ("LIFECYCLE_SCOPE", "LIFECYCLE_TRANSITIONS", "LIFECYCLE_READ_FAILED"):
			self.assertFalse(attachment_lifecycle_ready([delete, keep, {"code": code, "status": "Warning"}]))

	def test_lifecycle_match_accepts_sdk_storage_class_enums(self):
		import alibabacloud_oss_v2 as oss

		from erpnext_s3_integration.object_storage.bucket_setup import _rule_matches

		rule = oss.LifecycleRule(
			prefix="attachments/",
			status="Enabled",
			tags=[oss.Tag(key="retention", value="archive-keep")],
			transitions=[
				oss.LifecycleRuleTransition(days=30, storage_class=oss.StorageClassType.IA),
				oss.LifecycleRuleTransition(days=90, storage_class=oss.StorageClassType.ARCHIVE),
			],
		)
		plan = {
			"prefix": "attachments/",
			"transitions": [
				{"days": 30, "storage_class": "IA"},
				{"days": 90, "storage_class": "Archive"},
			],
			"expiration_days": None,
			"tag_value": "archive-keep",
		}
		self.assertTrue(_rule_matches(rule, plan))


class TestStorageErrors(UnitTestCase):
	def test_boto_authorization_error(self):
		error = ClientError(
			{"Error": {"Code": "AccessDenied"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
			"PutObject",
		)
		details = classify_storage_error(error)
		self.assertEqual(details.category, "Authorization")
		self.assertFalse(details.retryable)

	def test_raw_provider_error_is_normalized_at_backend_boundary(self):
		from erpnext_s3_integration.object_storage.errors import (
			ObjectPermissionError,
			normalized_storage_error,
		)

		error = ClientError(
			{"Error": {"Code": "AccessDenied"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
			"GetObject",
		)
		normalized = normalized_storage_error(error, "get")
		self.assertIsInstance(normalized, ObjectPermissionError)
		self.assertEqual(normalized.code, "AccessDenied")

	def test_alibaba_operation_error_unwraps_service_error(self):
		from alibabacloud_oss_v2.exceptions import OperationError, ServiceError

		service_error = ServiceError(
			status_code=404,
			code="NoSuchKey",
			request_id="request-id",
			message="The specified key does not exist.",
			ec="0026-00000001",
			timestamp="2026-08-11T00:00:00Z",
			request_target="HEAD https://example.invalid/missing",
		)
		error = OperationError(name="HeadObject", error=service_error)

		details = classify_storage_error(error)
		self.assertEqual(details.category, "Not Found")
		self.assertEqual(details.code, "NoSuchKey")


class TestProviderAdapters(UnitTestCase):
	@patch("erpnext_s3_integration.object_storage.boto3_s3.boto3.client")
	def test_boto_put_is_private_and_uses_sse(self, boto_client):
		from erpnext_s3_integration.object_storage.boto3_s3 import Boto3S3Backend

		client = boto_client.return_value
		client.put_object.return_value = {"ETag": "etag"}
		profile = _profile(provider="AWS S3", credential_mode="Default Credential Chain")
		backend = Boto3S3Backend(profile)
		backend.put("key", io.BytesIO(b"data"), content_type="text/plain", content_length=4)
		params = client.put_object.call_args.kwargs
		self.assertNotIn("ACL", params)
		self.assertEqual(params["ServerSideEncryption"], "AES256")

	@patch("erpnext_s3_integration.object_storage.alibaba_oss.oss.Client")
	def test_alibaba_put_uses_native_sdk_model(self, oss_client):
		from erpnext_s3_integration.object_storage.alibaba_oss import AlibabaOSSBackend

		client = oss_client.return_value
		client.put_object.return_value = MagicMock(etag="etag")
		profile = _profile(provider="Alibaba Cloud OSS", credential_mode="AccessKey")
		backend = AlibabaOSSBackend(profile)
		backend.put("key", io.BytesIO(b"data"), content_type="text/plain", content_length=4)
		request = client.put_object.call_args.args[0]
		self.assertEqual(request.bucket, "private-bucket")
		self.assertEqual(request.key, "key")
		self.assertEqual(request.server_side_encryption, "AES256")

	@patch("erpnext_s3_integration.object_storage.alibaba_oss.oss.Client")
	def test_alibaba_backup_objects_force_sse_when_bucket_default_is_selected(self, oss_client):
		from erpnext_s3_integration.object_storage.alibaba_oss import AlibabaOSSBackend

		profile = _profile(
			provider="Alibaba Cloud OSS",
			purpose="Backups",
			credential_mode="AccessKey",
			server_side_encryption="Bucket Default",
		)
		backend = AlibabaOSSBackend(profile)
		self.assertEqual(backend.server_side_encryption, "AES256")

	@patch("erpnext_s3_integration.object_storage.alibaba_oss.oss.Client")
	def test_alibaba_get_adapts_no_size_reader(self, oss_client):
		from erpnext_s3_integration.object_storage.alibaba_oss import AlibabaOSSBackend

		body = NoSizeOSSBody([b"first-", b"second", b"-third"])
		oss_client.return_value.get_object.return_value = _alibaba_get_result(body, 18)
		backend = AlibabaOSSBackend(_profile(provider="Alibaba Cloud OSS", credential_mode="AccessKey"))

		stream = backend.get("key")
		self.assertEqual(stream.read(), b"first-second-third")
		self.assertEqual(stream.read(), b"")
		self.assertEqual(body.read_calls, 0)

	@patch("erpnext_s3_integration.object_storage.alibaba_oss.oss.Client")
	def test_alibaba_get_supports_sized_and_remaining_reads(self, oss_client):
		from erpnext_s3_integration.object_storage.alibaba_oss import AlibabaOSSBackend

		body = NoSizeOSSBody([b"abc", b"defgh", b"ijkl"])
		oss_client.return_value.get_object.return_value = _alibaba_get_result(body, 12)
		stream = AlibabaOSSBackend(_profile(provider="Alibaba Cloud OSS", credential_mode="AccessKey")).get(
			"key"
		)

		self.assertEqual(stream.read(0), b"")
		self.assertEqual(stream.read(8), b"abcdefgh")
		self.assertEqual(stream.read(), b"ijkl")
		self.assertEqual(stream.read(8), b"")
		self.assertEqual(body.read_calls, 0)

	@patch("erpnext_s3_integration.object_storage.alibaba_oss.oss.Client")
	def test_alibaba_get_streams_through_werkzeug_and_closes_once(self, oss_client):
		from erpnext_s3_integration.object_storage.alibaba_oss import AlibabaOSSBackend

		payload = b"a" * 8_192 + b"b" * 8_192 + b"tail"
		body = NoSizeOSSBody([payload[:5_000], payload[5_000:12_000], payload[12_000:]])
		oss_client.return_value.get_object.return_value = _alibaba_get_result(body, len(payload))
		stream = AlibabaOSSBackend(_profile(provider="Alibaba Cloud OSS", credential_mode="AccessKey")).get(
			"key", (0, len(payload) - 1)
		)

		wrapper = FileWrapper(stream, buffer_size=8_192)
		self.assertEqual(b"".join(wrapper), payload)
		wrapper.close()
		stream.close()
		self.assertEqual(body.close_calls, 1)
		self.assertEqual(body.read_calls, 0)
		request = oss_client.return_value.get_object.call_args.args[0]
		self.assertEqual(request.range_header, f"bytes=0-{len(payload) - 1}")

	@patch("erpnext_s3_integration.object_storage.alibaba_oss.oss.Client")
	def test_alibaba_stream_errors_are_normalized(self, oss_client):
		from erpnext_s3_integration.object_storage.alibaba_oss import AlibabaOSSBackend
		from erpnext_s3_integration.object_storage.errors import ObjectNetworkError

		body = FailingOSSBody()
		oss_client.return_value.get_object.return_value = _alibaba_get_result(body, 8)
		stream = AlibabaOSSBackend(_profile(provider="Alibaba Cloud OSS", credential_mode="AccessKey")).get(
			"key"
		)

		with self.assertRaises(ObjectNetworkError):
			stream.read()


class TestServiceCache(UnitTestCase):
	@patch("erpnext_s3_integration.object_storage.service.get_backend")
	@patch("erpnext_s3_integration.object_storage.service.frappe.get_doc")
	def test_backend_reused_by_profile_fingerprint_and_invalidated(self, get_doc, get_backend):
		from erpnext_s3_integration.object_storage.service import (
			ObjectStorageService,
			clear_backend_cache,
		)

		fingerprint = {"value": "fingerprint-1"}
		profile = frappe._dict(name="Profile", enabled=1, prefix="site-a")
		profile.config_fingerprint = lambda: fingerprint["value"]
		get_doc.return_value = profile
		get_backend.side_effect = [object(), object()]
		clear_backend_cache()

		first = ObjectStorageService("Profile").backend
		second = ObjectStorageService("Profile").backend
		self.assertIs(first, second)
		get_backend.assert_called_once()

		fingerprint["value"] = "fingerprint-2"
		third = ObjectStorageService("Profile").backend
		self.assertIsNot(first, third)
		self.assertEqual(get_backend.call_count, 2)
		clear_backend_cache()


class TestGuidedSetup(UnitTestCase):
	@patch(
		"erpnext_s3_integration.erpnext_s3_integration.doctype.object_storage_profile.object_storage_profile.frappe.only_for"
	)
	def test_jakarta_recommendations_match_environment(self, _only_for):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_storage_profile.object_storage_profile import (
			apply_recommended_jakarta_settings,
		)

		production = apply_recommended_jakarta_settings("Production")
		development = apply_recommended_jakarta_settings("Development")
		self.assertEqual(production["endpoint_url"], "https://oss-ap-southeast-5-internal.aliyuncs.com")
		self.assertEqual(production["credential_mode"], "ECS Instance RAM Role")
		self.assertEqual(development["endpoint_url"], "https://oss-ap-southeast-5.aliyuncs.com")
		self.assertEqual(development["credential_mode"], "AccessKey")

	def test_review_confirmations_do_not_change_profile_fingerprint(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_storage_profile.object_storage_profile import (
			ObjectStorageProfile,
		)

		profile = ObjectStorageProfile(
			{
				"doctype": "Object Storage Profile",
				"profile_name": "Fingerprint",
				"provider": "Alibaba Cloud OSS",
				"purpose": "Attachments",
				"environment": "Development",
				"credential_mode": "ECS Instance RAM Role",
				"region": "ap-southeast-5",
				"endpoint_url": "https://oss-ap-southeast-5.aliyuncs.com",
				"bucket": "attachments",
			}
		)
		settings = frappe._dict(
			delete_on_last_reference=1,
			enable_auto_classification=1,
			enable_archive_restore=0,
			retention_rules_reviewed=0,
			attachment_lifecycle_reviewed=0,
		)
		before = profile.config_fingerprint(settings)
		settings.retention_rules_reviewed = 1
		settings.attachment_lifecycle_reviewed = 1
		self.assertEqual(profile.config_fingerprint(settings), before)

	def test_failed_test_detail_is_shown_as_profile_blocker(self):
		from erpnext_s3_integration.erpnext_s3_integration.doctype.object_storage_settings.object_storage_settings import (
			_profile_blockers,
		)

		profile = frappe._dict(
			purpose="Backups",
			bucket="backups",
			provider="Alibaba Cloud OSS",
			environment="Development",
			confirm_private_bucket=1,
			confirm_block_public_access=1,
			last_test_status="Failed",
			last_test_details='[{"status":"Failed","title":"Delete object","detail":"AccessDenied: oss:DeleteObject"}]',
			enabled=0,
		)
		blockers = _profile_blockers(profile, "Backups")
		self.assertIn("AccessDenied: oss:DeleteObject", blockers[0]["message"])


def _profile(**overrides):
	values = {
		"bucket": "private-bucket",
		"region": "ap-southeast-5",
		"endpoint_url": "https://oss-ap-southeast-5-internal.aliyuncs.com",
		"use_internal_endpoint": 1,
		"addressing_style": "Auto",
		"server_side_encryption": "AES256",
		"ram_role_name": "ERPNextRole",
	}
	values.update(overrides)
	profile = frappe._dict(values)
	profile.get_password = lambda fieldname: {"access_key_id": "key-id", "access_key_secret": "secret"}[
		fieldname
	]
	return profile


def _alibaba_get_result(body, content_length):
	return MagicMock(
		body=body,
		content_length=content_length,
		content_type="application/octet-stream",
		etag="etag",
		last_modified=None,
		metadata={},
		storage_class="Standard",
		restore=None,
		content_range=None,
	)


class NoSizeOSSBody:
	def __init__(self, chunks):
		self.chunks = chunks
		self.read_calls = 0
		self.close_calls = 0

	def read(self):
		self.read_calls += 1
		return b"".join(self.chunks)

	def iter_bytes(self):
		yield from self.chunks

	def close(self):
		self.close_calls += 1


class FailingOSSBody(NoSizeOSSBody):
	def __init__(self):
		super().__init__([])

	def iter_bytes(self):
		yield b"partial"
		raise ConnectionError("stream interrupted")


class TestFullHealthCheck(UnitTestCase):
	@patch("erpnext_s3_integration.object_storage.healthcheck._set_result")
	@patch("erpnext_s3_integration.object_storage.healthcheck.ObjectStorageService")
	@patch("erpnext_s3_integration.object_storage.healthcheck.frappe.get_doc")
	@patch("erpnext_s3_integration.object_storage.healthcheck.frappe.only_for")
	def test_full_test_covers_range_tags_and_delete(self, _only_for, get_doc, service_class, set_result):
		from erpnext_s3_integration.object_storage.healthcheck import run_full_test

		profile = MagicMock(environment="Production", purpose="Attachments")
		get_doc.return_value = profile
		backend = InMemoryBackend()
		service = service_class.return_value
		service.key.return_value = "prefix/.erpnext-storage-test/test.txt"
		service.backend = backend
		result = run_full_test("Profile")
		self.assertEqual(result["status"], "Passed")
		self.assertTrue(
			any(step["title"] == "Range download for HTTP 206 support" for step in result["steps"])
		)
		self.assertFalse(backend.present)
		set_result.assert_called_once()

	def test_failed_full_test_disables_profile(self):
		from erpnext_s3_integration.object_storage.healthcheck import _set_result

		profile = MagicMock()
		profile.config_fingerprint.return_value = "fingerprint"
		_set_result(profile, "Failed", [{"status": "Failed"}], frappe._dict())
		values = profile.db_set.call_args.args[0]
		self.assertEqual(values["enabled"], 0)


class InMemoryBackend:
	def __init__(self):
		self.present = False
		self.payload = b""
		self.tags = {}

	def put(self, key, body, **kwargs):
		self.present = True
		self.payload = body.read()

	def head(self, key):
		if not self.present:
			return None
		return ObjectInfo(key, len(self.payload), "text/plain; charset=utf-8")

	def get(self, key, byte_range=None):
		payload = self.payload
		if byte_range:
			payload = payload[byte_range[0] : byte_range[1] + 1]
		return ObjectStream(io.BytesIO(payload), ObjectInfo(key, len(payload), "text/plain"))

	def put_tags(self, key, tags):
		self.tags = dict(tags)

	def get_tags(self, key):
		return self.tags

	def delete(self, key):
		self.present = False

	def exists(self, key):
		return self.present

	def list(self, prefix):
		if self.present:
			yield ObjectInfo("prefix/.erpnext-storage-test/test.txt", len(self.payload))


class TestRestoreHeaders(UnitTestCase):
	def test_restore_expiry_header_is_parsed(self):
		from erpnext_s3_integration.object_storage.restore import _expiry_from_restore_header

		value = 'ongoing-request="false", expiry-date="Sun, 09 Aug 2026 12:00:00 GMT"'
		self.assertEqual(_expiry_from_restore_header(value), datetime.datetime(2026, 8, 9, 12, 0))

	def test_restoring_header_changes_request_to_ready(self):
		from erpnext_s3_integration.object_storage.restore import _update_restoring

		doc = frappe._dict(status="Restoring", ready_at=None, expires_at=None, restore_days=1)
		info = ObjectInfo(
			"key",
			storage_class="Archive",
			restore_status='ongoing-request="false", expiry-date="Sun, 09 Aug 2026 12:00:00 GMT"',
		)
		_update_restoring(doc, info)
		self.assertEqual(doc.status, "Ready")
		self.assertEqual(doc.expires_at, datetime.datetime(2026, 8, 9, 12, 0))


class TestBackupRetention(UnitTestCase):
	def test_cleanup_keeps_latest_successful_daily_restore_points(self):
		from erpnext_s3_integration.backup_hooks import cleanup_old_backups

		service = MagicMock()
		now = datetime.datetime.now(datetime.UTC)
		service.backend.list.return_value = [
			ObjectInfo("prefix/2026-08-09/0900-database.sql.gz", last_modified=now),
			ObjectInfo("prefix/2026-08-09/0900-site_config_backup.json", last_modified=now),
			ObjectInfo("prefix/2026-08-10/0900-database.sql.gz", last_modified=now),
			ObjectInfo("prefix/2026-08-10/0900-site_config_backup.json", last_modified=now),
			ObjectInfo("prefix/2026-08-11/0800-database.sql.gz", last_modified=now),
			ObjectInfo("prefix/2026-08-11/0800-site_config_backup.json", last_modified=now),
			ObjectInfo(
				"prefix/2026-08-11/0900-database.sql.gz", last_modified=now + datetime.timedelta(seconds=1)
			),
			ObjectInfo(
				"prefix/2026-08-11/0900-site_config_backup.json",
				last_modified=now + datetime.timedelta(seconds=1),
			),
		]
		self.assertEqual(cleanup_old_backups(service, "prefix", 2, {"database", "site-config"}), 4)
		self.assertEqual(
			{call.args[0] for call in service.backend.delete.call_args_list},
			{
				"prefix/2026-08-09/0900-database.sql.gz",
				"prefix/2026-08-09/0900-site_config_backup.json",
				"prefix/2026-08-11/0800-database.sql.gz",
				"prefix/2026-08-11/0800-site_config_backup.json",
			},
		)

	def test_failed_date_does_not_count_as_restore_point(self):
		from erpnext_s3_integration.backup_hooks import cleanup_old_backups

		service = MagicMock()
		now = datetime.datetime.now(datetime.UTC)
		service.backend.list.return_value = [
			ObjectInfo("prefix/2026-08-09/0900-database.sql.gz", last_modified=now),
			ObjectInfo("prefix/2026-08-09/0900-site_config_backup.json", last_modified=now),
			ObjectInfo("prefix/2026-08-09/0900-backup_complete.json", last_modified=now),
			ObjectInfo("prefix/2026-08-10/0900-database.sql.gz", last_modified=now),
			ObjectInfo("prefix/2026-08-11/0900-database.sql.gz", last_modified=now),
			ObjectInfo("prefix/2026-08-11/0900-site_config_backup.json", last_modified=now),
			ObjectInfo("prefix/2026-08-11/0900-backup_complete.json", last_modified=now),
		]
		self.assertEqual(cleanup_old_backups(service, "prefix", 2, {"database", "site-config"}), 1)
		service.backend.delete.assert_called_once_with("prefix/2026-08-10/0900-database.sql.gz")

	def test_database_backup_includes_matching_site_configuration(self):
		from erpnext_s3_integration.backup_hooks import _paths_from_result

		settings = frappe._dict(
			upload_database_backup=1,
			upload_public_files_backup=0,
			upload_private_files_backup=0,
		)
		paths = _paths_from_result(
			{
				"backup_path_db": "/tmp/20260811_020000-site-database.sql.gz",
				"backup_path_conf": "/tmp/20260811_020000-site-site_config_backup.json",
			},
			settings,
		)
		self.assertEqual(
			paths,
			[
				"/tmp/20260811_020000-site-database.sql.gz",
				"/tmp/20260811_020000-site-site_config_backup.json",
			],
		)

	@patch("frappe.utils.backups.BackupGenerator")
	def test_backup_generator_returns_site_configuration_without_temp_cleanup(self, generator_class):
		from erpnext_s3_integration.backup_hooks import _create_backup

		generator = generator_class.return_value
		generator.backup_path_db = "/tmp/run-database.sql.gz"
		generator.backup_path_conf = "/tmp/run-site_config_backup.json"
		generator.backup_path_files = "/tmp/run-files.tar"
		generator.backup_path_private_files = "/tmp/run-private-files.tar"
		result = _create_backup(include_files=False)
		generator.get_backup.assert_called_once_with(older_than=6, ignore_files=True, force=True)
		self.assertEqual(result["backup_path_conf"], generator.backup_path_conf)

	@patch("frappe.desk.page.backups.backups.delete_downloadable_backups")
	def test_local_cleanup_uses_frappe_backup_limit_logic(self, delete_downloadable_backups):
		from erpnext_s3_integration.backup_hooks import _cleanup_local_backups

		self.assertTrue(_cleanup_local_backups())
		delete_downloadable_backups.assert_called_once_with()

	def test_frappe_local_cleanup_deletes_only_the_oldest_complete_group(self):
		from frappe.desk.page.backups import backups

		site_slug = frappe.local.site.replace(".", "_")
		with tempfile.TemporaryDirectory() as backup_dir:
			for day in range(1, 5):
				prefix = f"202608{day:02d}_020000-{site_slug}"
				Path(backup_dir, f"{prefix}-database.sql.gz").touch()
				Path(backup_dir, f"{prefix}-site_config_backup.json").touch()
				if day < 4:
					time.sleep(1.1)
			with (
				patch.object(backups, "get_site_path", return_value=backup_dir),
				patch.object(backups.frappe, "get_system_settings", return_value=3),
			):
				backups.delete_downloadable_backups()
			remaining = {path.name for path in Path(backup_dir).iterdir()}
			self.assertEqual(len(remaining), 6)
			self.assertFalse(any(name.startswith("20260801_020000") for name in remaining))
			for day in range(2, 5):
				self.assertEqual(
					len([name for name in remaining if name.startswith(f"202608{day:02d}_020000")]),
					2,
				)

	@patch("erpnext_s3_integration.backup_hooks.log_storage_sync")
	@patch("erpnext_s3_integration.backup_hooks._cleanup_remote_backups")
	@patch("erpnext_s3_integration.backup_hooks._upload_backup", side_effect=[True, False])
	@patch("erpnext_s3_integration.backup_hooks.ObjectStorageService")
	@patch("erpnext_s3_integration.backup_hooks.frappe.get_single")
	def test_upload_failure_skips_oss_cleanup(self, get_single, _service_class, _upload, cleanup, _log):
		from erpnext_s3_integration.backup_hooks import sync_backup_files

		get_single.return_value = self._backup_settings()
		self.assertFalse(sync_backup_files(self._complete_backup_result()))
		cleanup.assert_not_called()

	@patch("erpnext_s3_integration.backup_hooks.log_storage_sync")
	@patch("erpnext_s3_integration.backup_hooks._cleanup_remote_backups", return_value=False)
	@patch("erpnext_s3_integration.backup_hooks._upload_completion_marker", return_value=True)
	@patch("erpnext_s3_integration.backup_hooks._upload_backup", return_value=True)
	@patch("erpnext_s3_integration.backup_hooks.ObjectStorageService")
	@patch("erpnext_s3_integration.backup_hooks.frappe.get_single")
	def test_oss_cleanup_failure_does_not_fail_new_restore_point(
		self, get_single, _service_class, _upload, _marker, cleanup, _log
	):
		from erpnext_s3_integration.backup_hooks import sync_backup_files

		get_single.return_value = self._backup_settings()
		self.assertTrue(sync_backup_files(self._complete_backup_result()))
		cleanup.assert_called_once()

	@staticmethod
	def _backup_settings():
		return frappe._dict(
			enable_backup_storage=1,
			backup_storage_profile="Backups",
			backup_retention_days=30,
			upload_database_backup=1,
			upload_public_files_backup=0,
			upload_private_files_backup=0,
		)

	@staticmethod
	def _complete_backup_result():
		return {
			"backup_path_db": "/tmp/20260811_020000-site-database.sql.gz",
			"backup_path_conf": "/tmp/20260811_020000-site-site_config_backup.json",
		}

	def test_private_folder_archive_is_separate_from_object_backed_attachments(self):
		from erpnext_s3_integration.backup_hooks import _paths_from_result

		settings = frappe._dict(
			upload_database_backup=0,
			upload_public_files_backup=0,
			upload_private_files_backup=1,
		)
		paths = _paths_from_result(
			{
				"backup_path_db": "/tmp/20260811-database.sql.gz",
				"backup_path_files": "/tmp/20260811-files.tar",
				"backup_path_private_files": "/tmp/20260811-private-files.tar",
			},
			settings,
		)
		self.assertEqual(paths, ["/tmp/20260811-private-files.tar"])

	@patch("erpnext_s3_integration.backup_hooks._local_backup_space_is_low", return_value=False)
	def test_backup_capacity_thresholds(self, _space_is_low):
		from erpnext_s3_integration.backup_hooks import _backup_health

		now = frappe.utils.now_datetime()
		self.assertEqual(_backup_health(now, 10 * 1024**3, 0)[0], "Warning")
		self.assertEqual(_backup_health(now - datetime.timedelta(hours=37), 1024, 0)[0], "Critical")

class TestProtectedArchivePolicies(UnitTestCase):
	def test_shared_object_protection(self):
		self.assertEqual(choose_hottest([
			Classification("archive-delete", "DocType"),
			Classification("archive-keep", "Hook"),
		]).policy, "archive-keep")
		self.assertEqual(choose_hottest([
			Classification("archive-delete", "DocType"),
			Classification("unclassified", "Default"),
		]).policy, "unclassified")

	def test_delete_expiry_is_configured_by_oss(self):
		from erpnext_s3_integration.object_storage.bucket_setup import _rule_matches
		rule = frappe._dict(
			status="Enabled", prefix="attachments/",
			tags=[frappe._dict(key="retention", value="archive-delete")],
			transitions=[
				frappe._dict(days=30, storage_class="IA"),
				frappe._dict(days=90, storage_class="Archive"),
			],
			expiration=frappe._dict(days=730),
		)
		self.assertTrue(_rule_matches(rule, {"prefix": "attachments/", "tag_value": "archive-delete"}))
		rule.expiration = None
		self.assertFalse(_rule_matches(rule, {"prefix": "attachments/", "tag_value": "archive-delete"}))

	def test_business_resolver_is_optional_and_never_imports_business_app(self):
		from erpnext_s3_integration.object_storage.classification import classify_file

		file_doc = frappe._dict(
			file_name="evidence.pdf",
			attached_to_doctype="Sales Order",
			attached_to_name="SO-1",
			attached_to_field=None,
			retention_override=None,
		)
		with (
			patch(
				"erpnext_s3_integration.object_storage.classification.frappe.get_hooks",
				side_effect=lambda key, default: ["business.order_policy"] if key == "object_storage_retention_resolvers" else [],
			),
			patch(
				"erpnext_s3_integration.object_storage.classification.frappe.get_attr",
				return_value=lambda ref: "archive-keep",
			),
		):
			base_rule = _rule("DocType", "archive-delete", reference_doctype="Sales Order")
			classification = classify_file(file_doc, [base_rule])
		self.assertEqual(classification.policy, "archive-keep")
		self.assertEqual(classification.source, "business.order_policy")
		self.assertEqual(classification.base_policy, "archive-delete")

	def test_refresh_document_retention_failure_tolerance(self):
		from erpnext_s3_integration.object_storage.classification import refresh_document_retention
		with (
			patch("erpnext_s3_integration.object_storage.classification.frappe.db.get_single_value", return_value=1),
			patch("erpnext_s3_integration.object_storage.classification.frappe.get_all", return_value=[
				frappe._dict(name="FILE-1", object_storage_profile="p", object_storage_key="key"),
			]),
			patch("erpnext_s3_integration.object_storage.classification.tag_file_object") as tag,
			patch("erpnext_s3_integration.object_storage.classification.frappe.db.get_value", return_value="Passed"),
		):
			self.assertEqual(refresh_document_retention("Sales Order", "SO-1", True)["failed"], 0)
			self.assertTrue(tag.call_args.kwargs["raise_on_error"])
			refresh_document_retention("Sales Order", "SO-1", False)
			self.assertFalse(tag.call_args.kwargs["raise_on_error"])


class TestUnifiedRetentionRules(UnitTestCase):
	def test_defaults_are_merged_and_field_specific_images_remain(self):
		from erpnext_s3_integration.object_storage.default_rules import DEFAULT_RULES

		self.assertEqual(len(DEFAULT_RULES), 23)
		self.assertEqual(sum(rule.policy == "permanent-hot" for rule in DEFAULT_RULES), 12)
		self.assertEqual(sum(rule.policy == "archive-delete" for rule in DEFAULT_RULES), 11)
		for doctype in ("Item", "CRM Lead", "CRM Deal", "CRM Organization"):
			rules = [rule for rule in DEFAULT_RULES if rule.doctype == doctype]
			self.assertEqual(len(rules), 1)
			self.assertIsNone(rules[0].fieldname)
		for doctype in ("User", "Employee", "Company", "Customer", "Contact"):
			rules = [rule for rule in DEFAULT_RULES if rule.doctype == doctype]
			self.assertEqual(len(rules), 1)
			self.assertTrue(rules[0].fieldname)

	def test_optional_app_defaults_are_editable_and_preserved_on_sync(self):
		from erpnext_s3_integration.object_storage import default_rules

		app_defaults = [
			{"key": "app-ps", "name": "PS", "policy": "permanent-hot", "doctype": "Product Specification"},
			{"key": "app-fs", "name": "FS", "policy": "permanent-hot", "doctype": "Forming Specification"},
		]
		class Rule(frappe._dict):
			def set(self, fieldname, value):
				self[fieldname] = value

		class Settings:
			def __init__(self):
				self.retention_rules = []

			def append(self, fieldname, values):
				row = Rule(values)
				self.retention_rules.append(row)
				return row

			def remove(self, row):
				self.retention_rules.remove(row)

		settings = Settings()
		settings.append("retention_rules", {"default_rule_key": "item-main-image"})
		custom = settings.append("retention_rules", {"rule_name": "Custom"})
		with (
			patch.object(frappe, "get_hooks", return_value=["app.defaults"]),
			patch.object(frappe, "get_attr", return_value=lambda: app_defaults),
			patch.object(default_rules, "_rule_target_exists", return_value=True),
		):
			self.assertTrue(default_rules.sync_default_rules(settings))
			self.assertEqual(len(settings.retention_rules), 26)
			self.assertNotIn("item-main-image", [r.default_rule_key for r in settings.retention_rules])
			ps = next(r for r in settings.retention_rules if r.default_rule_key == "app-ps")
			self.assertEqual(ps.scope, "DocType")
			self.assertEqual(ps.retention_policy, "permanent-hot")
			ps.enabled = 0
			self.assertFalse(default_rules.sync_default_rules(settings))
			self.assertEqual(ps.enabled, 0)
			self.assertTrue(default_rules.sync_default_rules(settings, reset=True))
			self.assertEqual(ps.enabled, 1)
			self.assertIn(custom, settings.retention_rules)

	def test_read_only_description_explains_dynamic_promotion(self):
		from erpnext_s3_integration.object_storage import classification

		resolver = "app.problem"
		description = {
			"resolver": resolver,
			"rule_name": "Problem Order",
			"reference_doctype": "Sales Order",
			"condition": "Problem Order = Yes",
			"retention_policy": "archive-keep",
		}
		hooks = {
			"object_storage_retention_resolvers": [resolver],
			"object_storage_retention_rule_descriptions": ["app.description"],
		}
		methods = {resolver: lambda file_doc: "archive-keep", "app.description": lambda: [description]}
		file_doc = frappe._dict(attached_to_doctype="Sales Order", file_name="test.pdf")
		rule = _rule("DocType", "archive-delete", reference_doctype="Sales Order", rule_name="Sales Order archive")
		with (
			patch.object(frappe, "get_hooks", side_effect=lambda key, default: hooks.get(key, default)),
			patch.object(frappe, "get_attr", side_effect=methods.__getitem__),
		):
			result = classification.classify_file(file_doc, [rule])
			details = classification._classification_dict(result)
		self.assertEqual(details["base_policy"], "archive-delete")
		self.assertEqual(details["base_source"], "Sales Order archive")
		self.assertEqual(details["policy"], "archive-keep")
		self.assertEqual(details["source"], "Problem Order")
		self.assertEqual(details["condition"], "Problem Order = Yes")

	def test_rule_overview_requires_manager_and_lists_undocumented_resolvers(self):
		from erpnext_s3_integration.object_storage import classification

		with (
			patch.object(frappe, "session", frappe._dict(user="test@example.test")),
			patch.object(frappe, "get_roles", return_value=["Sales User"]),
		):
			with self.assertRaises(frappe.PermissionError):
				classification.get_rule_details()
		hooks = {"object_storage_retention_resolvers": ["app.undocumented"]}
		with (
			patch.object(classification, "_require_storage_manager"),
			patch.object(frappe, "get_hooks", side_effect=lambda key, default: hooks.get(key, default)),
			patch.object(frappe, "get_single", return_value=frappe._dict(retention_rules=[])),
		):
			result = classification.get_rule_details()
		self.assertEqual(result["undocumented_resolvers"], ["app.undocumented"])
		self.assertEqual(result["business_rules"], [])
		self.assertEqual(len(result["storage_exceptions"]), 6)

	def test_preview_checks_file_read_and_keeps_local_exception_out_of_classification(self):
		from erpnext_s3_integration.object_storage import classification

		file_doc = MagicMock()
		file_doc.attached_to_doctype = "Prepared Report"
		file_doc.get.side_effect = lambda key: "Prepared Report" if key == "attached_to_doctype" else None
		with (
			patch.object(classification, "_require_storage_manager"),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch.object(classification, "classify_file") as classify,
			patch.object(classification, "ObjectStorageService") as storage,
		):
			result = classification.preview_classification("FILE-1")
		file_doc.check_permission.assert_called_once_with("read")
		classify.assert_not_called()
		storage.assert_not_called()
		self.assertEqual(result["storage_target"], "LOCAL_TEMPORARY")
		self.assertIsNone(result["object"])

	def test_preview_reports_saved_status_separately_from_expected_shared_policy(self):
		from erpnext_s3_integration.object_storage import classification

		file_doc = MagicMock()
		file_doc.attached_to_doctype = "Sales Invoice"
		file_doc.get.side_effect = {
			"attached_to_doctype": "Sales Invoice",
			"object_storage_key": "object-key",
			"effective_retention_policy": "archive-delete",
			"object_tag_status": "Pending",
			"object_tagged_at": None,
		}.get
		with (
			patch.object(classification, "_require_storage_manager"),
			patch.object(frappe, "get_doc", return_value=file_doc),
			patch.object(frappe, "get_single", return_value=frappe._dict(retention_rules=[])),
			patch.object(classification, "classify_file", return_value=Classification("archive-delete", "Invoice")),
			patch.object(classification, "_shared_classifications", return_value=[
				Classification("archive-delete", "Invoice"),
				Classification("permanent-hot", "Another rule"),
			]),
			patch.object(classification, "ObjectStorageService") as storage,
		):
			result = classification.preview_classification("FILE-1")
		storage.assert_not_called()
		self.assertEqual(result["object"], {"policy": "permanent-hot"})
		self.assertEqual(result["applied_policy"], "archive-delete")
		self.assertEqual(result["tag_status"], "Pending")
		self.assertEqual(result["shared_references"], 2)

	def test_attachment_tags_keep_only_retention_and_context(self):
		from erpnext_s3_integration.object_storage import classification

		ref = frappe._dict(name="FILE-1")
		file_doc = frappe._dict(object_storage_key="key", object_storage_profile="profile")
		profile = frappe._dict(environment="Development")
		settings = frappe._dict(default_retention_policy="unclassified", retention_rules=[])
		with (
			patch.object(frappe, "get_doc", side_effect=[file_doc, profile]),
			patch.object(frappe, "get_all", return_value=[ref]),
			patch.object(frappe, "get_single", return_value=settings),
			patch.object(frappe, "db") as db,
			patch.object(frappe, "local", frappe._dict(site="test-site")),
			patch.object(classification, "classify_file", return_value=Classification("permanent-hot", "Item")),
			patch.object(classification, "ObjectStorageService") as service,
			patch.object(classification, "now_datetime", return_value="2026-01-01 00:00:00"),
		):
			classification.tag_file_object("FILE-1")
		tags = service.return_value.backend.put_tags.call_args.args[1]
		self.assertEqual(set(tags), {"retention", "application", "environment", "site"})
		self.assertEqual(tags["retention"], "permanent-hot")
		values = db.set_value.call_args.args[2]
		self.assertNotIn("retention_category", values)
		self.assertEqual(values["retention_source"], "Item")
