import hashlib
import io
import mimetypes
import time
from uuid import uuid4

import frappe
from frappe import _
from frappe.core.doctype.file.utils import get_content_hash
from frappe.utils import cint

from erpnext_s3_integration.object_storage.service import ObjectStorageService
from erpnext_s3_integration.object_urls import (
	build_object_url,
	is_object_url,
	object_key_candidates,
)
from erpnext_s3_integration.storage_policy import StorageTarget, get_storage_target

OBJECT_LOCK_LEASE_SECONDS = 3600
OBJECT_LOCK_WAIT_SECONDS = 30
OBJECT_LOCK_POLL_SECONDS = 0.1
_RELEASE_OBJECT_LOCK = (
	"if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
)


def attachment_storage_enabled() -> bool:
	return bool(
		frappe.db.exists("DocType", "Object Storage Settings")
		and frappe.db.get_single_value("Object Storage Settings", "enable_attachment_storage")
	)


def generate_object_key(content_hash: str, is_private: bool, prefix: str = "") -> str:
	content_hash = (content_hash or "").strip().lower()
	if len(content_hash) < 4:
		raise ValueError("A content hash is required to generate an object key")
	visibility = "private" if is_private else "public"
	relative = f"attachments/{visibility}/{content_hash[:2]}/{content_hash[2:4]}/{content_hash}"
	return "/".join(part for part in (prefix.strip("/"), relative) if part)


def _content(file_doc) -> bytes | None:
	content = getattr(file_doc, "_content", None) or file_doc.get("content")
	return content.encode() if isinstance(content, str) else content


def _write_file_doc(file_doc, storage_target: StorageTarget):
	if storage_target != StorageTarget.OBJECT_STORAGE or not attachment_storage_enabled():
		return file_doc.save_file_on_filesystem()

	settings = frappe.get_single("Object Storage Settings")
	profile_name = settings.attachment_storage_profile
	service = ObjectStorageService(profile_name)
	content = _content(file_doc)
	if not content:
		frappe.throw(_("File content is required before uploading to object storage."))

	key = generate_object_key(file_doc.content_hash, cint(file_doc.is_private), service.profile.prefix)
	content_type = file_doc.get("content_type") or mimetypes.guess_type(file_doc.file_name or "")[0]
	object_lock = hold_object_storage_lock(profile_name, key)
	if not getattr(file_doc, "flags", None):
		file_doc.flags = frappe._dict()
	file_doc.flags.object_storage_lock = object_lock
	try:
		service.put(
			key,
			io.BytesIO(content),
			content_type=content_type,
			content_length=len(content),
			metadata={"content-hash": file_doc.content_hash},
		)
	except Exception:
		try:
			_delete_if_unreferenced(profile_name, key, object_lock=object_lock)
		except Exception:
			frappe.log_error(title="Object Storage Upload Cleanup", message=frappe.get_traceback())
		raise
	file_doc.object_storage_profile = profile_name
	file_doc.object_storage_key = key
	_allow_storage_fields(file_doc)
	file_doc.file_url = build_object_url(key, file_doc.file_name)
	file_doc.content = None
	return {
		"file_name": file_doc.file_name,
		"file_url": file_doc.file_url,
		"object_storage_profile": profile_name,
		"object_storage_key": key,
	}


def write_file_to_object_storage(file_or_name, content=None, content_type=None, is_private=0):
	"""Store File content using the active attachment profile."""
	storage_target = get_storage_target(file_or_name if getattr(file_or_name, "doctype", None) else None)
	if getattr(file_or_name, "doctype", None) == "File":
		return _write_file_doc(file_or_name, storage_target)

	if storage_target != StorageTarget.OBJECT_STORAGE or not attachment_storage_enabled():
		from frappe.utils.file_manager import save_file_on_filesystem

		return save_file_on_filesystem(
			file_or_name, content, content_type=content_type, is_private=is_private
		)
	return _write_legacy_file(file_or_name, content, content_type, is_private)


def _write_legacy_file(file_name, content, content_type, is_private) -> dict:
	content = content.encode() if isinstance(content, str) else content
	if content is None:
		frappe.throw(_("File content is required before uploading to object storage."))
	settings = frappe.get_single("Object Storage Settings")
	service = ObjectStorageService(settings.attachment_storage_profile)
	content_hash = get_content_hash(content)
	key = generate_object_key(content_hash, cint(is_private), service.profile.prefix)
	profile_name = service.profile.name
	object_lock = hold_object_storage_lock(profile_name, key)
	try:
		service.put(
			key,
			io.BytesIO(content),
			content_type=content_type or mimetypes.guess_type(file_name or "")[0],
			content_length=len(content),
			metadata={"content-hash": content_hash},
		)
	except Exception:
		try:
			_delete_if_unreferenced(profile_name, key, object_lock=object_lock)
		except Exception:
			frappe.log_error(title="Object Storage Upload Cleanup", message=frappe.get_traceback())
		raise
	_register_rollback_cleanup(profile_name, key, object_lock)
	return {
		"file_name": file_name,
		"file_url": build_object_url(key, file_name),
		"object_storage_profile": profile_name,
		"object_storage_key": key,
	}


def copy_object_reference(file_doc, method=None):
	if not is_object_url(file_doc.file_url):
		return
	lock_existing_object_reference(file_doc)


def lock_existing_object_reference(file_doc) -> None:
	"""Hold the object lock before a new File row can reference an existing object."""
	if not is_object_url(file_doc.file_url):
		return
	_allow_storage_fields(file_doc)
	if file_doc.object_storage_key and file_doc.object_storage_profile:
		if file_doc.flags.get("object_storage_lock"):
			return
		profile_name = file_doc.object_storage_profile
		object_key = file_doc.object_storage_key
	else:
		profile_name = None
		object_key = None
		existing = frappe.db.get_value(
			"File",
			{"file_url": file_doc.file_url},
			["object_storage_profile", "object_storage_key"],
			as_dict=True,
		)
		if existing:
			profile_name = existing.object_storage_profile
			object_key = existing.object_storage_key
		if not object_key:
			identifier = file_doc.file_url.removeprefix("/s3/")
			for candidate in object_key_candidates(identifier):
				existing = frappe.db.get_value(
					"File",
					{"object_storage_key": candidate},
					["object_storage_profile", "object_storage_key"],
					as_dict=True,
				)
				if existing:
					profile_name = existing.object_storage_profile
					object_key = existing.object_storage_key
					break
	if not profile_name or not object_key:
		return
	file_doc.object_storage_profile = profile_name
	file_doc.object_storage_key = object_key
	object_lock = hold_object_storage_lock(profile_name, object_key)
	file_doc.flags.object_storage_lock = object_lock
	if ObjectStorageService(profile_name, require_enabled=False).backend.head(object_key) is None:
		frappe.throw(_("The referenced object is no longer available."), frappe.ValidationError)


def hold_object_storage_lock(profile_name: str, object_key: str) -> dict:
	"""Keep one object locked until the File or migration transaction ends."""
	identity = (profile_name, object_key)
	held_locks = getattr(frappe.local, "object_storage_object_locks", None)
	if held_locks is None:
		held_locks = {}
		frappe.local.object_storage_object_locks = held_locks
	if identity in held_locks:
		return held_locks[identity]

	object_lock = _acquire_object_storage_lock(profile_name, object_key)
	object_lock["identity"] = identity
	held_locks[identity] = object_lock
	frappe.db.after_commit.add(lambda: _release_object_storage_lock(object_lock))

	def release_after_rollback():
		# File.on_rollback may still need the lock to clean up a new upload.
		frappe.db.after_rollback.add(lambda: _release_object_storage_lock(object_lock))

	frappe.db.after_rollback.add(release_after_rollback)
	return object_lock


def _acquire_object_storage_lock(profile_name: str, object_key: str) -> dict:
	cache = frappe.cache()
	identity = hashlib.sha256(f"{profile_name}\0{object_key}".encode()).hexdigest()
	lock_key = cache.make_key(f"object-storage-object:{identity}")
	token = uuid4().hex
	deadline = time.monotonic() + OBJECT_LOCK_WAIT_SECONDS
	while True:
		if cache.set(lock_key, token, nx=True, ex=OBJECT_LOCK_LEASE_SECONDS):
			return {"key": lock_key, "token": token}
		if time.monotonic() >= deadline:
			frappe.throw(_("This file is being updated. Please retry shortly."), frappe.ValidationError)
		time.sleep(OBJECT_LOCK_POLL_SECONDS)


def _release_object_storage_lock(object_lock: dict) -> None:
	try:
		frappe.cache().eval(_RELEASE_OBJECT_LOCK, 1, object_lock["key"], object_lock["token"])
	except Exception:
		# The lease expires if Redis is unavailable after the database transaction ends.
		frappe.log_error(title="Object Storage Lock Release", message=frappe.get_traceback())
	finally:
		identity = object_lock.get("identity")
		held_locks = getattr(frappe.local, "object_storage_object_locks", {})
		if identity and held_locks.get(identity) is object_lock:
			held_locks.pop(identity)


def _allow_storage_fields(file_doc) -> None:
	if not getattr(file_doc, "flags", None):
		file_doc.flags = frappe._dict()
	fields = file_doc.flags.get("ignore_permlevel_for_fields", [])
	file_doc.flags.ignore_permlevel_for_fields = list(
		dict.fromkeys([*fields, "object_storage_profile", "object_storage_key"])
	)


def _register_rollback_cleanup(profile_name: str, key: str, object_lock: dict) -> None:
	frappe.db.after_rollback.add(lambda: _cleanup_rolled_back_upload(profile_name, key, object_lock))


def delete_file_data_content(file_doc, only_thumbnail=False):
	"""Schedule object deletion only after the surrounding database transaction commits."""
	if not is_object_url(file_doc.file_url):
		return _delete_local(file_doc, only_thumbnail)
	_delete_local_thumbnail(file_doc)
	if only_thumbnail:
		return
	if not file_doc.object_storage_profile or not file_doc.object_storage_key:
		frappe.log_error("Object-backed File is missing profile or key", "Object Storage Delete")
		return

	profile_name = file_doc.object_storage_profile
	key = file_doc.object_storage_key
	if file_doc.flags.new_file:
		try:
			_delete_if_unreferenced(profile_name, key, object_lock=file_doc.flags.get("object_storage_lock"))
		except Exception:
			frappe.log_error(title="Object Storage Rollback Cleanup", message=frappe.get_traceback())
		return
	if not frappe.db.get_single_value("Object Storage Settings", "delete_on_last_reference"):
		return

	object_identity = f"{profile_name}\0{key}"

	def enqueue_delete():
		frappe.enqueue(
			"erpnext_s3_integration.file_hooks.delete_object_if_unreferenced",
			queue="short",
			deduplicate=True,
			job_id=f"object-delete-{frappe.generate_hash(object_identity, 16)}",
			profile_name=profile_name,
			key=key,
		)

	frappe.db.after_commit.add(enqueue_delete)


def delete_object_if_unreferenced(profile_name: str, key: str, attempt: int = 0) -> None:
	try:
		_delete_if_unreferenced(profile_name, key)
	except Exception:
		if attempt < 2:
			frappe.enqueue(
				"erpnext_s3_integration.file_hooks.delete_object_if_unreferenced",
				queue="short",
				profile_name=profile_name,
				key=key,
				attempt=attempt + 1,
			)
		else:
			frappe.log_error(title="Object Storage Delete", message=frappe.get_traceback())


def _delete_if_unreferenced(profile_name: str, key: str, *, object_lock: dict | None = None) -> None:
	owned_lock = object_lock is None
	if owned_lock:
		object_lock = _acquire_object_storage_lock(profile_name, key)
	try:
		if frappe.db.exists("File", {"object_storage_profile": profile_name, "object_storage_key": key}):
			return
		ObjectStorageService(profile_name, require_enabled=False).backend.delete(key)
	finally:
		if owned_lock:
			_release_object_storage_lock(object_lock)


def _cleanup_rolled_back_upload(profile_name: str, key: str, object_lock: dict) -> None:
	try:
		_delete_if_unreferenced(profile_name, key, object_lock=object_lock)
	except Exception:
		frappe.log_error(title="Object Storage Rollback Cleanup", message=frappe.get_traceback())


def _delete_local_thumbnail(file_doc) -> None:
	thumbnail_url = file_doc.thumbnail_url
	if thumbnail_url and not thumbnail_url.startswith(("http://", "https://", "/s3/")):
		from frappe.utils.file_manager import delete_file

		delete_file(thumbnail_url)


def _delete_local(file_doc, only_thumbnail: bool):
	from frappe.utils.file_manager import delete_file

	urls = [file_doc.thumbnail_url] if only_thumbnail else [file_doc.file_url, file_doc.thumbnail_url]
	for file_url in urls:
		if file_url and not file_url.startswith(("http://", "https://", "/s3/")):
			delete_file(file_url)
