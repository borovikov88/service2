"""Real upgrades from both release histories preserve their existing records."""
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from importlib import import_module
from types import SimpleNamespace
from django.utils import timezone


class CrmReleaseMigrationTests(TransactionTestCase):
    release = [('pool_service', '0222_agreement_template_library')]
    production = [('pool_service', '0182_merge_onec_review_crm_contact')]
    prepared = [('pool_service', '0185_crm_failure_stage')]

    def upgrade(self, source):
        executor = MigrationExecutor(connection)
        self.assertEqual(executor.loader.detect_conflicts(), {})
        self.assertEqual(executor.loader.graph.leaf_nodes('pool_service'), self.release)
        # Remove both parallel branches, not just descendants of one leaf.
        executor.migrate([('pool_service', '0171_merge_materials_board')])
        executor = MigrationExecutor(connection); executor.migrate(source)
        old = executor.loader.project_state(source).apps
        Org = old.get_model('pool_service', 'Organization')
        org = Org.objects.create(pk=1, name='Synthetic CRM release', crm_v2_read=True, crm_v2_write=True)
        other = Org.objects.create(pk=2, name='Synthetic excluded organization', crm_v2_read=True, crm_v2_write=True)
        user = old.get_model('auth', 'User').objects.create(username='synthetic-release')
        Client = old.get_model('pool_service', 'Client')
        company = Client.objects.create(organization_id=org.pk, client_type='legal', name='Synthetic company')
        person = Client.objects.create(organization_id=org.pk, client_type='private', name='Synthetic person')
        pipeline = old.get_model('pool_service', 'CrmPipeline').objects.create(
            organization_id=org.pk, code='construction', name='Synthetic pipeline')
        stage = old.get_model('pool_service', 'CrmStage').objects.create(
            pipeline_id=pipeline.pk, code='need', name='Synthetic need', position=12)
        deal = old.get_model('pool_service', 'CrmDeal').objects.create(
            organization_id=org.pk, manager_id=user.pk, pipeline_id=pipeline.pk, stage_id=stage.pk,
            client_id=company.pk, contact_id=person.pk, title='Synthetic historical loss',
            outcome='lost', close_reason='Synthetic refusal', closed_at=timezone.now())
        lead = old.get_model('pool_service', 'CrmLead').objects.create(
            organization_id=org.pk, assignee_id=user.pk, client_id=company.pk, contact_id=person.pk,
            title='Synthetic completed lead', status='closed',
            result='customer_saved' if source == self.prepared else 'qualified')
        grant = old.get_model('pool_service', 'CrmAccess').objects.create(organization_id=org.pk,
            user_id=user.pk, transition_own_deals=True, manage_own_next_action=True)
        objects = [('Organization', org.pk), ('Organization', other.pk), ('CrmAccess', grant.pk), ('Client', company.pk), ('Client', person.pk),
            ('CrmDeal', deal.pk), ('CrmLead', lead.pk)]
        if source == self.production:
            candidate = old.get_model('pool_service', 'ClientImportCandidate').objects.create(
                organization_id=org.pk, source_ref='11111111-2222-4333-8444-555555555555',
                source_kind='private', name='Synthetic reviewed person', matched_client_id=person.pk,
                status='imported', review_state={'source_version': 4}, source_available=True)
            proposal = old.get_model('pool_service', 'ClientImportProposal').objects.create(
                candidate_id=candidate.pk, client_id=person.pk, field='name', source_version=4,
                before='Synthetic person', after='Synthetic reviewed person')
            objects.extend([('ClientImportCandidate', candidate.pk), ('ClientImportProposal', proposal.pk)])
        snapshots = [(name, pk, old.get_model('pool_service', name).objects.filter(pk=pk).values().get())
            for name, pk in objects]
        executor = MigrationExecutor(connection)
        plan = [migration.name for migration, backwards in executor.migration_plan(self.release) if not backwards]
        if source == self.production:
            self.assertEqual(plan, ['0182_lead_customer_completion', '0183_crm_order_finance',
                '0184_crm_assignment_delivery', '0185_crm_failure_stage', '0186_merge_crm_release', '0187_enable_aqualine_crm_close', '0188_crm_card_comments', '0189_contact_management',
                '0190_staff_call_control', '0191_telephone_assignment_revocation',
                '0192_call_privacy_phone_index', '0193_call_privacy_owner_holds', '0194_call_private_number_removal_boundary',
                '0195_crm_lead_identity_origin', '0196_crm_outbound_intake_boundary', '0197_crm_role_policy',
                '0198_crm_workflow_documents_and_routing', '0199_confirmed_internal_contact_numbers', '0200_staff_departments',
                '0201_max_communication_channel', '0202_max_text_replies', '0203_max_media_and_contact',
                '0204_customer_reminders', '0205_reminder_recipient_roles',
                '0206_onec_personal_draft_requests', '0207_onec_write_approvals',
                '0208_onec_ticketless_drafts', '0209_crm_mailbox', '0210_onec_chat_identity', '0211_mailbox_accounts',
                '0212_mail_reader_workspace', '0213_mail_attachment_indicator', '0214_mail_rich_content',
                '0215_website_callback_tasks', '0216_website_message_page', '0217_onec_counterparty_drafts',
                '0218_customer_agreement_drafts', '0219_customer_agreement_profiles', '0220_pool_design_projects',
                '0221_agreement_issuers', '0222_agreement_template_library'])
        else:
            self.assertEqual(plan, ['0172_clientimportcandidate_review_state_and_more',
                '0182_merge_onec_review_crm_contact', '0186_merge_crm_release', '0187_enable_aqualine_crm_close', '0188_crm_card_comments', '0189_contact_management',
                '0190_staff_call_control', '0191_telephone_assignment_revocation',
                '0192_call_privacy_phone_index', '0193_call_privacy_owner_holds', '0194_call_private_number_removal_boundary',
                '0195_crm_lead_identity_origin', '0196_crm_outbound_intake_boundary', '0197_crm_role_policy',
                '0198_crm_workflow_documents_and_routing', '0199_confirmed_internal_contact_numbers', '0200_staff_departments',
                '0201_max_communication_channel', '0202_max_text_replies', '0203_max_media_and_contact',
                '0204_customer_reminders', '0205_reminder_recipient_roles',
                '0206_onec_personal_draft_requests', '0207_onec_write_approvals',
                '0208_onec_ticketless_drafts', '0209_crm_mailbox', '0210_onec_chat_identity', '0211_mailbox_accounts',
                '0212_mail_reader_workspace', '0213_mail_attachment_indicator', '0214_mail_rich_content',
                '0215_website_callback_tasks', '0216_website_message_page', '0217_onec_counterparty_drafts',
                '0218_customer_agreement_drafts', '0219_customer_agreement_profiles', '0220_pool_design_projects',
                '0221_agreement_issuers', '0222_agreement_template_library'])
        executor.migrate(self.release)
        new = executor.loader.project_state(self.release).apps
        self.assertFalse(new.get_model("pool_service", "CrmMailbox").objects.exists())
        self.assertFalse(new.get_model("pool_service", "CustomerReminderPolicy").objects.exists())
        self.assertFalse(new.get_model("pool_service", "OneCDraftRequest").objects.exists())
        self.assertFalse(new.get_model("pool_service", "OneCWriteFence").objects.exists())
        self.assertFalse(new.get_model("pool_service", "OneCChatIdentity").objects.exists())
        self.assertFalse(new.get_model("pool_service", "CustomerAgreementDraft").objects.exists())
        for model in ("AgreementCustomerProfile", "AgreementSupplierProfile", "AgreementVatPolicy", "AgreementIssuer",
                      "AgreementTemplate", "AgreementTemplateRevision", "ClientAgreementDefault", "MadouAgreementDefault"):
            self.assertFalse(new.get_model("pool_service", model).objects.exists())
        for name, pk, snapshot in snapshots:
            current = new.get_model('pool_service', name).objects.filter(pk=pk).values().get()
            for field, value in snapshot.items():
                if name == 'Organization' and pk == 1 and field == 'crm_close':
                    self.assertTrue(current[field])
                    continue
                self.assertEqual(current[field], value, (name, field))
        self.assertEqual(new.get_model('pool_service', 'DataAuditLog').objects.filter(
            organization_id=1, entity_type='crm_release_activation').count(), 1)
        if source == self.production:
            self.assertEqual(new.get_model('pool_service', 'CrmStage').objects.get(
                pipeline_id=pipeline.pk, code='failed').position, 13)
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.release), [])
        new.get_model('pool_service', 'CrmLead').objects.create(organization_id=org.pk,
            title='Synthetic lost lead', status='closed', result='lost', reason='Synthetic refusal')
        # Both branches' newly introduced tables are available without fake migrations.
        self.assertEqual(new.get_model('pool_service', 'CrmAssignmentDelivery').objects.count(), 0)
        self.assertEqual(new.get_model('pool_service', 'CrmOneCOrder').objects.count(), 0)
        self.assertEqual(new.get_model('pool_service', 'CrmCardComment').objects.count(), 0)
        # Schema-only policy migration must not enroll or grant existing members.
        self.assertEqual(new.get_model('pool_service', 'CrmRolePolicy').objects.count(), 0)

    def test_existing_mailbox_keeps_credential_folders_letter_and_receipt(self):
        from uuid import uuid4
        source = [("pool_service", "0210_onec_chat_identity")]
        executor = MigrationExecutor(connection)
        executor.migrate(source)
        try:
            apps = executor.loader.project_state(source).apps
            org = apps.get_model("pool_service", "Organization").objects.create(name="Original organization")
            actor = apps.get_model("auth", "User").objects.create(username="archive-owner")
            box = apps.get_model("pool_service", "CrmMailbox").objects.create(
                organization_id=org.pk, address="old@example.org", credential="synthetic-ciphertext",
                last_sync_at=timezone.now())
            letter = apps.get_model("pool_service", "MailLetter").objects.create(
                mailbox_id=box.pk, fingerprint="1"*64, subject="Saved", body="Previously cached", body_loaded=True, sent_at=timezone.now())
            folder = apps.get_model("pool_service", "MailFolder").objects.create(
                mailbox_id=box.pk, key="f", name="Inbox", wire_name="INBOX", generation=7, latest_uid=12)
            receipt = apps.get_model("pool_service", "MailSubmission").objects.create(
                token=uuid4(), mailbox_id=box.pk, actor_id=actor.pk, letter_id=letter.pk, status="sent")
            self.restore_release()
            apps = MigrationExecutor(connection).loader.project_state(self.release).apps
            model = apps.get_model("pool_service", "CrmMailbox")
            current = model.objects.get(pk=box.pk)
            self.assertEqual((current.credential, current.connected_at, current.last_sync_at, current.enabled),
                             (box.credential, box.connected_at, box.last_sync_at, True))
            self.assertEqual((current.provider, current.imap_host, current.smtp_host, current.login),
                             ("mailru", "imap.mail.ru", "smtp.mail.ru", ""))
            self.assertEqual(current.folders.get(pk=folder.pk).latest_uid, 12)
            saved = current.letters.get(pk=letter.pk)
            self.assertEqual((saved.subject, saved.body, saved.body_loaded, saved.preview, saved.content_version),
                             ("Saved", "Previously cached", True, None, 0))
            self.assertFalse(apps.get_model("pool_service", "MailReadReceipt").objects.exists())
            self.assertFalse(apps.get_model("pool_service", "MailSignature").objects.exists())
            self.assertEqual(apps.get_model("pool_service", "MailSubmission").objects.get(pk=receipt.pk).letter_id, letter.pk)
            model.objects.create(organization_id=org.pk, address="second@example.org")
            self.assertEqual(model.objects.filter(organization_id=org.pk).count(), 2)
        finally:
            self.restore_release()

    def restore_release(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_deployed_0182_to_release_preserves_review_and_explicit_contacts(self):
        try:
            self.upgrade(self.production)
        finally:
            self.restore_release()

    def test_prepared_0185_to_release_preserves_completed_leads_and_contacts(self):
        try:
            self.upgrade(self.prepared)
        finally:
            self.restore_release()


class CrmReleaseActivationTests(TestCase):
    def apply(self):
        apps = MigrationExecutor(connection).loader.project_state(CrmReleaseMigrationTests.release).apps
        import_module('pool_service.migrations.0187_enable_aqualine_crm_close').enable_negative_close(
            apps, SimpleNamespace(connection=connection))

    def test_does_not_grant_access_to_disabled_crm_or_other_organizations(self):
        from pool_service.models import Organization, DataAuditLog
        for pk, read, write in ((1, True, False), (2, True, True)):
            Organization.objects.create(pk=pk, name='Synthetic activation scope '+str(pk), crm_v2_read=read, crm_v2_write=write)
        self.apply()
        self.assertFalse(Organization.objects.filter(crm_close=True).exists())
        self.assertEqual(DataAuditLog.objects.filter(entity_type='crm_release_activation').count(), 0)

    def test_activation_is_audited_once_and_does_not_restore_revoked_flag(self):
        from pool_service.models import Organization, DataAuditLog
        org = Organization.objects.create(pk=1, name='Synthetic permitted CRM', crm_v2_read=True, crm_v2_write=True)
        self.apply(); self.apply()
        org.refresh_from_db(); self.assertTrue(org.crm_close)
        self.assertEqual(DataAuditLog.objects.filter(entity_type='crm_release_activation').count(), 1)
        org.crm_close = False; org.save(update_fields=['crm_close'])
        self.apply(); org.refresh_from_db(); self.assertFalse(org.crm_close)

    def test_already_enabled_scope_also_records_activation_without_overriding_later_revocation(self):
        from pool_service.models import Organization, DataAuditLog
        org = Organization.objects.create(pk=1, name='Synthetic existing close',
            crm_v2_read=True, crm_v2_write=True, crm_close=True)
        self.apply()
        audit = DataAuditLog.objects.get(entity_type='crm_release_activation')
        self.assertEqual((audit.before, audit.changed_fields), ({'crm_close': True}, []))
        org.crm_close = False; org.save(update_fields=['crm_close'])
        self.apply(); org.refresh_from_db(); self.assertFalse(org.crm_close)

