import io
import os
import zipfile

import frappe
from frappe import _

from erpnext_s3_integration.object_storage.service import ObjectStorageService
from erpnext_s3_integration.object_urls import is_object_url


class S3FileMixin:
	def before_insert(self):
		from erpnext_s3_integration.file_hooks import lock_existing_object_reference

		lock_existing_object_reference(self)
		return super().before_insert()

	@property
	def is_remote_file(self):
		if is_object_url(self.file_url):
			return True
		return super().is_remote_file

	def save_file(
		self,
		content=None,
		decode=False,
		ignore_existing_file_check=False,
		overwrite=False,
	):
		from erpnext_s3_integration.file_hooks import attachment_storage_enabled

		return super().save_file(
			content=content,
			decode=decode,
			ignore_existing_file_check=ignore_existing_file_check or attachment_storage_enabled(),
			overwrite=overwrite,
		)

	def get_content(self, encodings=None) -> bytes | str:
		if self.is_folder:
			frappe.throw(_("Cannot get file contents of a Folder"))
		if not is_object_url(self.file_url):
			return super().get_content(encodings)
		if self.get("content"):
			self._content = self.content
			return self._content
		if self.is_new() and not self.flags.copy_from_existing_file:
			frappe.throw(
				_("A new File cannot read content from an arbitrary object storage URL."),
				exc=frappe.PermissionError,
			)

		service = ObjectStorageService(self.object_storage_profile)
		stream = service.backend.get(self.object_storage_key)
		try:
			self._content = stream.read()
		finally:
			stream.close()

		if encodings is None:
			from frappe.core.doctype.file.file import FILE_ENCODING_OPTIONS

			encodings = FILE_ENCODING_OPTIONS
		for encoding in encodings:
			try:
				self._content = self._content.decode(encoding)
				break
			except UnicodeDecodeError:
				continue
		return self._content

	def get_full_path(self):
		if is_object_url(self.file_url):
			return self.file_url
		return super().get_full_path()

	def validate_file_path(self):
		if not is_object_url(self.file_url):
			return super().validate_file_path()

	def validate_file_url(self):
		if not is_object_url(self.file_url):
			return super().validate_file_url()

	def exists_on_disk(self):
		if not is_object_url(self.file_url):
			return super().exists_on_disk()
		if not self.object_storage_profile or not self.object_storage_key:
			return False
		return (
			ObjectStorageService(self.object_storage_profile).backend.head(self.object_storage_key)
			is not None
		)

	def validate_file_on_disk(self):
		if is_object_url(self.file_url):
			return True
		return super().validate_file_on_disk()

	def _delete_file_on_disk(self):
		if not is_object_url(self.file_url):
			return super()._delete_file_on_disk()
		shared = frappe.db.exists(
			"File",
			{
				"object_storage_profile": self.object_storage_profile,
				"object_storage_key": self.object_storage_key,
				"name": ["!=", self.name],
			},
		)
		self.delete_file_data_content(only_thumbnail=bool(shared))

	def generate_content_hash(self):
		if not is_object_url(self.file_url):
			return super().generate_content_hash()

	def handle_is_private_changed(self):
		if is_object_url(self.file_url):
			frappe.throw(
				_("Changing object storage visibility is not supported. Re-upload the File instead."),
				exc=frappe.ValidationError,
			)
		return super().handle_is_private_changed()

	def unzip(self):
		if not is_object_url(self.file_url):
			return super().unzip()
		self.check_permission("read")
		if not (self.file_name or "").lower().endswith(".zip"):
			frappe.throw(_("{0} is not a zip file").format(self.file_name))

		from frappe.core.api.file import get_max_extract_size

		content = self.get_content(encodings=())
		if isinstance(content, str):
			content = content.encode()
		max_extracted_size = get_max_extract_size()
		files = []
		total_extracted_size = 0

		try:
			archive = zipfile.ZipFile(io.BytesIO(content))
		except zipfile.BadZipFile:
			frappe.throw(_("{0} is a not a valid zip file").format(self.file_name))

		with archive:
			members = [
				member
				for member in archive.filelist
				if not (member.is_dir() or member.filename.startswith("__MACOSX/"))
				and not os.path.basename(member.filename).startswith(".")
			]
			declared_total_size = sum(member.file_size for member in members)
			if declared_total_size > max_extracted_size:
				frappe.throw(
					_("Zip file extracts to more than the maximum allowed size of {0} MB").format(
						max_extracted_size // 1048576
					)
				)

			try:
				for member in members:
					file_doc = frappe.new_doc("File")
					try:
						member_content = archive.read(member.filename)
					except zipfile.BadZipFile:
						frappe.throw(_("{0} is a not a valid zip file").format(self.file_name))

					total_extracted_size += len(member_content)
					if total_extracted_size > max_extracted_size:
						frappe.throw(
							_("Zip file extracts to more than the maximum allowed size of {0} MB").format(
								max_extracted_size // 1048576
							)
						)

					file_doc.content = member_content
					file_doc.file_name = os.path.basename(member.filename)
					file_doc.folder = self.folder
					file_doc.is_private = self.is_private
					file_doc.attached_to_doctype = self.attached_to_doctype
					file_doc.attached_to_name = self.attached_to_name
					file_doc.save()
					files.append(file_doc)
			except Exception:
				for file_doc in files:
					frappe.delete_doc("File", file_doc.name, ignore_permissions=True, force=True)
				raise

		frappe.delete_doc("File", self.name)
		return files
