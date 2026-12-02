context("Object Storage Setup Assistant", () => {
	before(() => {
		cy.login();
		cy.visit("/app/object-storage-settings");
	});

	it("shows four clear feature states and International Alibaba Cloud console actions", () => {
		cy.findByText("Setup Assistant").click();
		cy.findByText("Attachment Storage");
		cy.findByText("Database Backups");
		cy.findByText("Attachment Archive");
		cy.findByText("Archive Restore");
		cy.findByRole("button", { name: "More" }).click();
		cy.findByText("Open OSS Console");
		cy.findByText("Open RAM Console");
	});

	it("switches between saved and editable retention rules without duplicating configured rows", () => {
		cy.findByText("Attachments").click();
		cy.findByText("Attachment Classification");
		cy.get("[data-fieldname=attachment_lifecycle_intro]").should("contain.text", "archive-keep");
		cy.findByText("Unmatched attachments");
		cy.get('[data-fieldname="classification_help"]').should("contain.text", "archive-keep");
		cy.get('[data-fieldname="classification_help"]').should("contain.text", "permanent-hot");
		cy.get('[data-fieldname="classification_help"]').should("contain.text", "archive-delete");
		cy.findByRole("button", { name: "Guided" }).should("not.exist");
		cy.findByRole("button", { name: "Advanced" }).should("not.exist");
		cy.get("[data-fieldname=retention_rule_overview]").should("be.visible").and("contain.text", "Retention Rules");
		cy.get("[data-fieldname=retention_rule_overview] th").should("not.contain.text", "Category");
		cy.get("[data-fieldname=retention_rule_overview]")
			.should("contain.text", "Scope:")
			.and("contain.text", "Priority:");
		cy.get("[data-fieldname=retention_rules]").should("not.be.visible");
		cy.get("[data-fieldname=retention_rule_overview]").within(() => {
			cy.findByRole("button", { name: "Edit", exact: true }).click();
		});
		cy.get("[data-fieldname=retention_rules]").should("be.visible");
		cy.get("[data-fieldname=retention_rule_overview]").then(wrapper => {
			wrapper.find("tbody tr").each((_index, row) => {
				expect(row.textContent).to.contain("Read Only");
			});
		});
		cy.window().then(win => {
			const frm = win.cur_frm;
			return frm.set_value("allow_manual_retention_override", Number(!Number(frm.doc.allow_manual_retention_override)));
		});
		cy.get("[data-fieldname=retention_rule_overview]").within(() => {
			cy.findByRole("button", { name: "Done" }).click();
		});
		cy.get("[data-fieldname=retention_rules]").should("not.be.visible");
		cy.get("[data-fieldname=retention_rule_overview]").should("contain.text", "Saved rules are shown");
		cy.findByRole("button", { name: "Preview an Attachment" }).click();
		cy.findByText("Save your settings before running this action.").should("be.visible");
		cy.window().then(win => {
			expect(win.cur_frm.is_dirty()).to.equal(true);
			// Test-only cleanup: no settings are saved.
			win.cur_frm.doc.__unsaved = 0;
		});
		cy.reload();
	});

	it("uses clear backup names without a duplicate bucket field", () => {
		cy.findByText("Backups").click();
		cy.findByText("Database and Site Configuration Backup");
		cy.findByText("Local Public Files Folder Backup");
		cy.findByText("Local Private Files Folder Backup");
		cy.get("[data-fieldname=backup_bucket]").should("not.exist");
	});

	it("recommends the Jakarta public endpoint for a development profile", () => {
		cy.visit("/app/object-storage-profile/new-object-storage-profile");
		cy.get("[data-fieldname=environment] select").select("Development");
		cy.get("[data-fieldname=provider]").should("contain", "Alibaba Cloud OSS");
		cy.get("[data-fieldname=region]").should("contain", "ap-southeast-5");
		cy.get("[data-fieldname=use_internal_endpoint] input").should("not.be.checked");
		cy.get("[data-fieldname=endpoint_url] input").should(
			"have.value",
			"https://oss-ap-southeast-5.aliyuncs.com"
		);
	});
});
