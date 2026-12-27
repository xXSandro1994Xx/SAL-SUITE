import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

os.environ["DATABASE_URL"] = "sqlite://"

import main
from starlette.datastructures import FormData


class RequestWithForm:
    def __init__(self, cookies, fields=()):
        self.cookies = cookies
        self.headers = {}
        self._form_data = FormData(fields)

    async def form(self):
        return self._form_data


class InvoiceDraftTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        self.engine = create_engine("sqlite:///:memory:")
        main.Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.user = main.User(
            username="technician",
            password_hash="test-hash",
            role="edit",
            department="Technik01",
            allowed_views="work,invoices,list,cloud,repmix,waiting,stats,help",
            allowed_groups="Technik01",
        )
        self.db.add(self.user)
        self.db.add_all(
            main.Shop(name=name, support_channel=channel)
            for name, channel in main.DEFAULT_SHOPS
        )
        self.db.commit()
        self.request_cookies = {"ret_user": main.create_session_token(self.user)}

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_admin_sidebar_lists_all_open_invoices_with_owner(self):
        admin = main.User(username="admin", password_hash="hash", role="admin")
        self.db.add_all([
            admin,
            main.InvoiceDraft(created_by=self.user.username, draft_data='{"invoice_no":"OWN-1"}'),
            main.InvoiceDraft(created_by="colleague", draft_data='{"invoice_no":"OTHER-2"}'),
        ])
        self.db.commit()
        admin_request = RequestWithForm({"ret_user": main.create_session_token(admin)})
        employee_list = main.list_invoice_drafts(RequestWithForm(self.request_cookies), self.db)
        self.assertEqual([row["invoice_no"] for row in json.loads(employee_list.body)["drafts"]], ["OWN-1"])
        admin_list = main.list_invoice_drafts(admin_request, self.db)
        self.assertEqual(
            {row["invoice_no"]: row["created_by"] for row in json.loads(admin_list.body)["drafts"]},
            {"OWN-1": self.user.username, "OTHER-2": "colleague"},
        )
        sidebar = main.build_left_sidebar(self.db, user=admin)
        self.assertIn("In Bearbeitung von colleague", sidebar)
        self.assertNotIn('href="/?tab=invoices&draft_id=', sidebar)

    def test_admin_corrects_start_and_deletes_order_with_photos_and_timer(self):
        admin = main.User(username="admin", password_hash="hash", role="admin")
        build = main.InvoiceBuild(invoice_no="target", created_by=self.user.username)
        log = main.ReturnLog(invoice_no="TARGET", created_by=self.user.username)
        self.db.add_all([admin, build, log, main.InvoiceBuild(invoice_no="KEEP")])
        self.db.flush()
        self.db.add_all([
            main.InvoiceProcessing(invoice_no="TARGET", duration_seconds=12),
            main.ReturnImage(log_id=log.id, invoice_no="TARGET", filename="target.png"),
        ])
        self.db.commit()
        admin_request = RequestWithForm({"ret_user": main.create_session_token(admin)})
        original_time = build.created_at
        main.admin_edit_invoice_build(
            build_id=build.id, device_type="PC", quantity=1, ram_installed="-", ssd_installed="-",
            setup_type="Mit Konfiguration", notes="", started_at="2026-11-14T10:15:00",
            request=admin_request, db=self.db,
        )
        self.assertEqual(build.started_at, datetime(2026, 11, 14, 10, 15))
        self.assertEqual(build.created_at, original_time)
        with self.assertRaises(main.HTTPException) as denied:
            main.admin_delete_order("TARGET", RequestWithForm(self.request_cookies), self.db)
        self.assertEqual(denied.exception.status_code, 403)
        with TemporaryDirectory() as directory, patch.object(main, "UPLOADS_DIR", directory):
            photo = Path(directory) / "target.png"
            photo.write_bytes(b"photo")
            self.assertEqual(main.admin_delete_order("target", admin_request, self.db).status_code, 303)
            self.assertFalse(photo.exists())
        self.assertEqual([row.invoice_no for row in self.db.query(main.InvoiceBuild)], ["KEEP"])
        for model in (main.ReturnLog, main.ReturnImage, main.InvoiceProcessing):
            self.assertEqual(self.db.query(model).count(), 0)

    def test_netbios_name_uses_windows_compatible_length_and_characters(self):
        self.assertEqual(main.normalize_netbios_name("sal-suite"), "SAL-SUITE")
        self.assertEqual(main.normalize_netbios_name("A" * 15), "A" * 15)
        with self.assertRaises(ValueError):
            main.normalize_netbios_name("RETOUREN-ERFASSUNG")
        with self.assertRaises(ValueError):
            main.normalize_netbios_name("SAL SUITE")

    def test_http_setup_page_has_certificate_download_and_https_button(self):
        page = main.http_setup(
            SimpleNamespace(url=SimpleNamespace(hostname="SAL-SUITE")),
            self.db,
        )

        self.assertIn('href="/download_cert"', page)
        self.assertIn('href="https://sal-suite/"', page)
        self.assertIn("SHA-256-Dateihash", page)
        self.assertIn("kein Zertifikat automatisch", page)

    def test_invoice_page_starts_with_no_open_form(self):
        page = main.index(
            request=SimpleNamespace(cookies=self.request_cookies),
            tab="invoices",
            db=self.db,
        )

        self.assertIn('<div id="invoice-forms"></div>', page)
        self.assertIn('onclick="createInvoiceForm()"', page)
        self.assertIn('onclick="cancelInvoiceDraft(this)"', page)
        self.assertIn("Oineus", page)

    def test_draft_is_saved_and_elapsed_time_continues(self):
        request = RequestWithForm(self.request_cookies, [("invoice_no", "re-123")])
        created = asyncio.run(main.create_invoice_draft(request, self.db))
        payload = json.loads(created.body)
        draft = self.db.query(main.InvoiceDraft).filter_by(id=payload["id"]).one()

        draft.timer_started_at = datetime.now() - timedelta(seconds=6)
        self.db.commit()
        save_request = RequestWithForm(self.request_cookies, [
            ("draft_id", str(draft.id)),
            ("invoice_no", "RE-123"),
            ("notes", "Sonderzubehör"),
            ("device_type", "Laptop"),
            ("quantity", "2"),
            ("ram_installed", "16 GB"),
            ("ssd_installed", "512 GB"),
            ("setup_type", "Mit Konfiguration"),
        ])
        saved = asyncio.run(main.save_invoice_draft(draft.id, save_request, self.db))
        saved_payload = json.loads(saved.body)
        self.db.refresh(draft)

        self.assertEqual(created.status_code, 201)
        self.assertTrue(saved_payload["ok"])
        self.assertGreaterEqual(saved_payload["elapsed_seconds"], 6)
        self.assertEqual(json.loads(draft.draft_data)["devices"][0]["device_type"], "Laptop")
        self.assertEqual(json.loads(draft.draft_data)["invoice_no"], "RE-123")

    def test_open_draft_is_listed_under_return_panel_and_restorable(self):
        draft = main.InvoiceDraft(
            created_by=self.user.username,
            draft_data=json.dumps(main.default_invoice_draft_data("RE-456")),
            elapsed_seconds=9,
            timer_started_at=datetime.now(),
        )
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)

        sidebar = main.build_left_sidebar(self.db, user=self.user)
        page = main.index(
            request=SimpleNamespace(cookies=self.request_cookies),
            tab="invoices",
            draft_id=draft.id,
            db=self.db,
        )

        self.assertLess(sidebar.index("Offene Retouren"), sidebar.index("Offene Rechnungen"))
        self.assertIn(f'href="/?tab=invoices&draft_id={draft.id}"', sidebar)
        self.assertIn(f'onclick="cancelInvoiceDraftById({draft.id})"', sidebar)
        self.assertIn('value="RE-456"', page)
        self.assertIn('data-draft-id="1"', page)

    def test_draft_cannot_be_read_or_saved_by_another_user(self):
        draft = main.InvoiceDraft(
            created_by=self.user.username,
            draft_data=json.dumps(main.default_invoice_draft_data("RE-789")),
            elapsed_seconds=0,
            timer_started_at=datetime.now(),
        )
        other_user = main.User(
            username="another-technician",
            password_hash="test-hash",
            role="edit",
            allowed_views="work,invoices",
        )
        self.db.add_all([draft, other_user])
        self.db.commit()
        self.db.refresh(draft)
        other_request = RequestWithForm(
            {"ret_user": main.create_session_token(other_user)},
            [("invoice_no", "RE-CHANGED")],
        )

        response = asyncio.run(main.save_invoice_draft(draft.id, other_request, self.db))

        self.assertEqual(response.status_code, 404)
        self.assertEqual(json.loads(draft.draft_data)["invoice_no"], "RE-789")

    def test_invoice_draft_can_be_cancelled(self):
        draft = main.InvoiceDraft(
            created_by=self.user.username,
            draft_data=json.dumps(main.default_invoice_draft_data("RE-CANCEL")),
            elapsed_seconds=0,
            timer_started_at=datetime.now(),
        )
        self.db.add(draft)
        self.db.commit()
        self.db.refresh(draft)

        response = main.cancel_invoice_draft(
            draft.id,
            SimpleNamespace(cookies=self.request_cookies),
            self.db,
        )

        self.assertTrue(json.loads(response.body)["ok"])
        self.assertIsNone(self.db.query(main.InvoiceDraft).filter_by(id=draft.id).first())

    def test_return_cancellation_keeps_history_and_removes_sidebar_item(self):
        self.db.add(main.ReturnLog(
            invoice_no="RE-RETURN",
            shop=main.DEFAULT_SHOP_NAME,
            description="Prüfung läuft",
            status="open",
            created_by=self.user.username,
        ))
        self.db.commit()
        active_log = self.db.query(main.ReturnLog).one()
        sidebar_before_cancel = main.build_left_sidebar(self.db, user=self.user)

        response = main.cancel_return(
            active_log.id,
            SimpleNamespace(cookies=self.request_cookies),
            self.db,
        )
        logs = self.db.query(main.ReturnLog).order_by(main.ReturnLog.id.asc()).all()
        sidebar = main.build_left_sidebar(self.db, user=self.user)

        self.assertTrue(json.loads(response.body)["ok"])
        self.assertIn(f'onclick="cancelReturn({active_log.id})"', sidebar_before_cancel)
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[-1].status, "cancelled")
        self.assertTrue(logs[-1].is_final_closed)
        self.assertNotIn('href="/?tab=work&invoice_no=RE-RETURN"', sidebar)

    def test_admin_can_change_order_number_and_shop(self):
        admin = main.User(
            username="admin-editor",
            password_hash="test-hash",
            role="admin",
            allowed_views="work,invoices,list",
        )
        oineus = self.db.query(main.Shop).filter_by(name="Oineus").one()
        self.db.add_all([
            admin,
            main.InvoiceBuild(
                invoice_no="RE-OLD",
                shop=main.DEFAULT_SHOP_NAME,
                device_type="PC",
                created_by=self.user.username,
            ),
            main.InvoiceProcessing(
                invoice_no="RE-OLD",
                duration_seconds=30,
                created_by=self.user.username,
            ),
            main.ReturnLog(
                invoice_no="RE-OLD",
                shop=main.DEFAULT_SHOP_NAME,
                description="Prüfung",
                created_by=self.user.username,
            ),
        ])
        self.db.commit()
        self.db.refresh(admin)
        admin_request = SimpleNamespace(cookies={"ret_user": main.create_session_token(admin)})

        main.admin_edit_order(
            old_invoice_no="RE-OLD",
            invoice_no="RE-NEW",
            shop=oineus.name,
            request=admin_request,
            db=self.db,
        )

        order_page = main.index(
            request=admin_request,
            tab="list",
            db=self.db,
        )
        build = self.db.query(main.InvoiceBuild).one()
        log = self.db.query(main.ReturnLog).one()
        processing = self.db.query(main.InvoiceProcessing).one()
        main.admin_edit_order_return(
            log_id=log.id,
            shop="Oineus",
            status="waiting",
            description="Kundenrückfrage erforderlich",
            wait_reason="Kunden-PIN fehlt",
            has_psu="true",
            is_prio="true",
            to_technik02="false",
            request=admin_request,
            db=self.db,
        )
        self.db.refresh(log)

        self.assertIn("Rechnungsnummer / Shop bearbeiten", order_page)
        self.assertIn("vollständig bearbeiten", order_page)
        self.assertEqual(build.invoice_no, "RE-NEW")
        self.assertEqual(build.shop, "Oineus")
        self.assertEqual(log.invoice_no, "RE-NEW")
        self.assertEqual(log.shop, "Oineus")
        self.assertEqual(log.status, "waiting")
        self.assertEqual(log.wait_reason, "Kunden-PIN fehlt")
        self.assertTrue(log.has_psu)
        self.assertTrue(log.is_prio)
        self.assertEqual(processing.invoice_no, "RE-NEW")

    def test_admin_can_add_shop_and_edit_its_company_data(self):
        admin = main.User(
            username="shop-admin",
            password_hash="test-hash",
            role="admin",
            allowed_views="work,invoices,list",
        )
        self.db.add(admin)
        self.db.commit()
        self.db.refresh(admin)
        admin_request = SimpleNamespace(cookies={"ret_user": main.create_session_token(admin)})
        shops_page = main.index(
            request=admin_request,
            tab="admin",
            sec="shops",
            db=self.db,
        )
        company_data_page = main.index(
            request=admin_request,
            tab="admin",
            sec="company_data",
            db=self.db,
        )
        self.assertIn("Oineus", shops_page)
        self.assertIn("Firmendaten je Shop", shops_page)
        self.assertIn("Firmenname", company_data_page)

        main.admin_add_shop(
            shop_name="Neuer Shop",
            support_channel="Technik02",
            request=admin_request,
            db=self.db,
        )
        shop = self.db.query(main.Shop).filter_by(name="Neuer Shop").one()

        main.admin_update_shop_data(
            shop_id=shop.id,
            company_name="Neue Firma GmbH",
            street="Musterstraße 1",
            postal_code="12345",
            city="Musterstadt",
            phone="012345",
            email="info@example.de",
            website="https://example.de",
            tax_number="12/345/67890",
            vat_id="DE123456789",
            bank_name="Musterbank",
            iban="de00 0000 0000 0000 0000 00",
            bic="TESTDEFF",
            request=admin_request,
            db=self.db,
        )
        self.db.refresh(shop)

        self.assertEqual(shop.support_channel, "Technik02")
        self.assertEqual(shop.company_name, "Neue Firma GmbH")
        self.assertEqual(shop.iban, "DE00000000000000000000")
        self.assertEqual(shop.vat_id, "DE123456789")
        main.admin_update_shop_settings(
            shop_id=shop.id,
            support_channel="Support FBS (Softwarebilliger)",
            request=admin_request,
            db=self.db,
        )
        self.db.refresh(shop)
        self.assertEqual(shop.support_channel, "Support FBS (Softwarebilliger)")


if __name__ == "__main__":
    unittest.main()
