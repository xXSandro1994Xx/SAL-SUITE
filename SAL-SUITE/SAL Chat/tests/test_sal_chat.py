"""End-to-End Integration Tests for SAL Chat (SPA AJAX APIs, Inline Edits, Groups, Threads, WebRTC Calls & Platform APIs)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

CHAT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CHAT_ROOT))


class SalChatIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        self.tmp.close()
        os.environ["SAL_CHAT_SQLITE_PATH"] = self.tmp.name
        os.environ["CHAT_INVITE"] = "test-invite-2026"
        os.environ["SAL_CHAT_VIDEO_KEY"] = "secret-video-key"

        from fastapi.testclient import TestClient
        from app.db import init_db
        from app.main import app

        init_db()
        self.app = app
        self.TestClient = TestClient

    def tearDown(self) -> None:
        try:
            os.unlink(self.tmp.name)
        except OSError:
            pass

    def _register_client(self, username: str):
        client = self.TestClient(self.app)
        res = client.post(
            "/api/auth/register",
            json={"name": username, "password": "StrongPassword123!", "invite": "test-invite-2026"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        boot = client.get("/api/bootstrap").json()
        self.assertTrue(boot["authenticated"])
        return client, boot["me"]["id"]

    def test_direct_chat_inline_edit_reactions_threads_and_spaces(self) -> None:
        c_alice, alice_id = self._register_client("alice")
        c_bob, bob_id = self._register_client("bob")

        # Inline profile update without page reload
        prof = c_alice.patch(
            "/api/profile",
            json={"title": "Empathic Leon", "handle": "empathic_leon", "bio": "SAL Music Artist"},
        )
        self.assertEqual(prof.status_code, 200, prof.text)
        self.assertEqual(prof.json()["name"], "Empathic Leon")
        self.assertEqual(prof.json()["handle"], "empathic_leon")

        # Send direct message
        sent = c_alice.post(
            "/api/messages",
            json={"scope": "direct", "target_id": bob_id, "body": "Hallo Bob!"},
        )
        self.assertEqual(sent.status_code, 200, sent.text)
        msg_id = sent.json()["message"]["id"]

        # Inline edit message via AJAX
        edited = c_alice.patch(f"/api/messages/{msg_id}", json={"body": "Hallo Bob – direkt bearbeitet!"})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["message"]["body"], "Hallo Bob – direkt bearbeitet!")
        self.assertIsNotNone(edited.json()["message"]["edited_at"])

        # Bob reacts with heart
        react = c_bob.post(f"/api/messages/{msg_id}/react", json={"emoji": "❤️"})
        self.assertEqual(react.status_code, 200)
        self.assertEqual(react.json()["reactions"][0]["count"], 1)

        # Create thread on message & post thread reply
        thr = c_bob.post(
            "/api/threads",
            json={"scope": "direct", "target_id": alice_id, "title": "Release Planung", "root_message_id": msg_id},
        )
        self.assertEqual(thr.status_code, 200, thr.text)
        tid = thr.json()["thread"]["id"]

        t_reply = c_bob.post(
            "/api/messages",
            json={"scope": "direct", "target_id": alice_id, "thread_id": tid, "body": "Beat ist fertig!"},
        )
        self.assertEqual(t_reply.status_code, 200)

        # Verify Bob's message view shows edited body, reaction, and thread count
        history = c_bob.get(f"/api/messages?scope=direct&target_id={alice_id}").json()
        self.assertEqual(len(history["messages"]), 1)
        m0 = history["messages"][0]
        self.assertEqual(m0["body"], "Hallo Bob – direkt bearbeitet!")
        self.assertEqual(m0["thread"]["reply_count"], 1)

        # Favorites & Custom Space (Folder) inline CRUD
        fav = c_alice.post("/api/favorites/toggle", json={"target_type": "direct", "target_id": bob_id})
        self.assertTrue(fav.json()["is_favorite"])

        sp = c_alice.post("/api/spaces", json={"name": "CSD"}).json()
        upd_sp = c_alice.patch(f"/api/spaces/{sp['id']}", json={"name": "CSD Team", "peers": [bob_id]})
        self.assertEqual(upd_sp.status_code, 200)
        self.assertEqual(upd_sp.json()["spaces"][0]["name"], "CSD Team")

    def test_direct_and_group_audio_video_calls(self) -> None:
        c_alice, alice_id = self._register_client("caller_a")
        c_bob, bob_id = self._register_client("caller_b")
        c_charlie, charlie_id = self._register_client("caller_c")

        # 1) 1:1 Direct Video Call + WebRTC SDP/ICE Signaling
        start_1on1 = c_alice.post(
            "/api/calls/start",
            json={"scope_type": "direct", "target_id": bob_id, "call_type": "video"},
        )
        self.assertEqual(start_1on1.status_code, 200, start_1on1.text)
        call_id = start_1on1.json()["call"]["id"]

        # Bob polls and sees ringing call
        bob_poll = c_bob.get("/api/calls/poll").json()
        self.assertEqual(len(bob_poll["calls"]), 1)
        self.assertEqual(bob_poll["calls"][0]["status"], "ringing")

        # Bob answers with video
        joined = c_bob.post(f"/api/calls/{call_id}/join", json={"video_enabled": True, "muted": False})
        self.assertEqual(joined.status_code, 200)
        self.assertEqual(joined.json()["call"]["status"], "active")
        self.assertEqual(len(joined.json()["call"]["participants"]), 2)

        # Bob sends WebRTC SDP offer to Alice
        sig = c_bob.post(
            f"/api/calls/{call_id}/signal",
            json={"to_id": alice_id, "kind": "offer", "payload": {"sdp": {"type": "offer", "sdp": "v=0..."}}},
        )
        self.assertEqual(sig.status_code, 200)

        alice_poll = c_alice.get("/api/calls/poll?after_signal_id=0").json()
        self.assertEqual(len(alice_poll["signals"]), 1)
        self.assertEqual(alice_poll["signals"][0]["kind"], "offer")

        # Hangup 1:1 call -> ends call for both
        c_alice.post(f"/api/calls/{call_id}/leave")
        self.assertEqual(len(c_bob.get("/api/calls/poll").json()["calls"]), 0)

        # 2) Group Chat Creation, Inline Rename & Multi-Party Group Audio/Video Call
        room = c_alice.post(
            "/api/rooms",
            json={"name": "SAL Label Crew", "description": "Release Call", "member_ids": [bob_id, charlie_id]},
        ).json()
        room_id = room["id"]
        self.assertEqual(room["member_count"], 3)

        # Inline rename group
        renamed = c_alice.patch(f"/api/rooms/{room_id}", json={"name": "SAL Label Studio"}).json()
        self.assertEqual(renamed["name"], "SAL Label Studio")

        # Start Group Video Call
        g_call = c_alice.post(
            "/api/calls/start",
            json={"scope_type": "room", "target_id": room_id, "call_type": "video"},
        ).json()["call"]
        gid = g_call["id"]

        # Both Bob and Charlie join the group call
        c_bob.post(f"/api/calls/{gid}/join", json={"video_enabled": True, "muted": False})
        g_joined = c_charlie.post(f"/api/calls/{gid}/join", json={"video_enabled": False, "muted": True}).json()
        self.assertEqual(len(g_joined["call"]["participants"]), 3)

        # Bob leaves group call -> call stays active for Alice & Charlie!
        c_bob.post(f"/api/calls/{gid}/leave")
        after_bob = c_alice.get("/api/calls/poll").json()["calls"]
        self.assertEqual(len(after_bob), 1)
        self.assertEqual(len(after_bob[0]["participants"]), 2)

        # Alice & Charlie leave -> group call ends cleanly
        c_alice.post(f"/api/calls/{gid}/leave")
        c_charlie.post(f"/api/calls/{gid}/leave")
        self.assertEqual(len(c_alice.get("/api/calls/poll").json()["calls"]), 0)

    def test_cross_platform_video_internal_api(self) -> None:
        client = self.TestClient(self.app)
        headers = {"Authorization": "Bearer secret-video-key"}

        # Channel 10 sends message to Channel 20 via SAL Videos ChannelChat bridge
        send_res = client.post(
            "/internal/client/video/send",
            headers=headers,
            json={"subject": 1, "channel": 10, "peer": 20, "body": "Hi vom Video-Kanal!"},
        )
        self.assertEqual(send_res.status_code, 200, send_res.text)

        # Channel 20 checks contacts & unread count
        contacts_res = client.post(
            "/internal/client/video/contacts",
            headers=headers,
            json={"subject": 2, "channel": 20},
        )
        self.assertEqual(contacts_res.status_code, 200)
        ch_list = contacts_res.json()["channels"]
        self.assertEqual(len(ch_list), 1)
        self.assertEqual(ch_list[0]["id"], 10)
        self.assertEqual(ch_list[0]["unread_count"], 1)

        # Channel 20 reads history
        hist_res = client.post(
            "/internal/client/video/history",
            headers=headers,
            json={"subject": 2, "channel": 20, "peer": 10},
        )
        self.assertEqual(hist_res.status_code, 200)
        self.assertEqual(hist_res.json()["messages"][0]["body"], "Hi vom Video-Kanal!")

    def test_unified_platform_merge_and_ui_prefs(self) -> None:
        c_user, uid = self._register_client("sandro_test")
        from app.db import get_db

        # Simulate duplicate platform profiles for "Empathic Leon" (Channel + Artist + Fanpage)
        with get_db() as db:
            cid = db.insert_id(
                "INSERT INTO accounts(name, password_hash, suite_name, external_platform, external_id, badges) VALUES (%s, '!', %s, 'video', 101, '[\"Channel\"]')",
                ("identity:video:101", "Empathic Leon"),
            )
            aid = db.insert_id(
                "INSERT INTO accounts(name, password_hash, suite_name, external_platform, external_id, badges) VALUES (%s, '!', %s, 'music', 202, '[\"Artist\"]')",
                ("identity:music:202", "Empathic Leon"),
            )
            fid = db.insert_id(
                "INSERT INTO accounts(name, password_hash, suite_name, external_platform, external_id, badges) VALUES (%s, '!', %s, 'social', 303, '[\"Fanpage\"]')",
                ("identity:social:303", "Empathic Leon"),
            )
            for ident in (cid, aid, fid):
                db.execute("INSERT INTO chat_identity_access(owner, identity) VALUES (%s, %s)", (uid, ident))

        # Auto-merge merges Artist & Fanpage into the unified Channel profile
        res = c_user.post("/api/profile/auto-merge")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["merged_count"], 2)

        boot = c_user.get("/api/bootstrap").json()
        leon_contacts = [c for c in boot["contacts"] if c["name"] == "Empathic Leon"]
        self.assertEqual(len(leon_contacts), 1)
        self.assertEqual(set(leon_contacts[0]["badges"]), {"Channel", "Artist", "Fanpage"})

        # Save user UI design preferences & verify persistence
        prefs = c_user.patch(
            "/api/profile/ui-prefs",
            json={"theme": "dark", "font_scale": 120, "sidebar_width": 400, "accent": "#7c3aed"},
        )
        self.assertEqual(prefs.status_code, 200)
        boot2 = c_user.get("/api/bootstrap").json()
        self.assertEqual(boot2["ui_prefs"]["font_scale"], 120)
        self.assertEqual(boot2["ui_prefs"]["sidebar_width"], 400)
        self.assertEqual(boot2["ui_prefs"]["accent"], "#7c3aed")

    def test_sandro_suite_admin_panel_user_crud(self) -> None:
        from app.db import get_db
        from app.main import _issue_session

        # Create SAL Suite user 'admin' with a normal (non-admin-flagged) session
        with get_db() as db:
            sandro_id = int(
                db.insert_id(
                    "INSERT INTO accounts(name, password_hash, suite_name, suite_subject) VALUES ('suite:1', '!', 'admin', '1')",
                    (),
                )
            )
            token, _ = _issue_session(db, sandro_id, is_admin=False)

        c_admin = self.TestClient(self.app)
        c_admin.cookies.set("sal_chat", token)

        boot = c_admin.get("/api/bootstrap").json()
        self.assertTrue(boot["authenticated"])
        self.assertTrue(boot["me"]["chat_admin"])

        # Create a new local user directly from Admin Panel (no invite code needed!)
        created = c_admin.post(
            "/api/admin/users",
            json={"name": "test123", "display_name": "Test Nutzer", "password": "Password123!", "is_admin": False},
        )
        self.assertEqual(created.status_code, 200, created.text)
        new_uid = created.json()["id"]

        # New user can log in immediately
        c_new = self.TestClient(self.app)
        login_res = c_new.post("/api/auth/login", json={"name": "test123", "password": "Password123!"})
        self.assertEqual(login_res.status_code, 200, login_res.text)

        # Admin resets password & deletes user cleanly
        upd = c_admin.patch(f"/api/admin/users/{new_uid}", json={"password": "NewPassword456!", "is_admin": True})
        self.assertEqual(upd.status_code, 200)
        deleted = c_admin.delete(f"/api/admin/users/{new_uid}")
        self.assertEqual(deleted.status_code, 200)

        # Admin overview returns live stats
        ov = c_admin.get("/api/admin/overview").json()
        self.assertIn("stats", ov)
        self.assertGreaterEqual(ov["stats"]["users"], 1)

    def test_24h_status_lifecycle_and_realtime_ws_push(self) -> None:
        c_alice, alice_id = self._register_client("stat_alice")
        c_bob, bob_id = self._register_client("stat_bob")

        # Alice posts a 24h text status
        st = c_alice.post("/api/statuses", json={"kind": "text", "text": "Neuer Track online!", "bg_color": "#7c3aed"})
        self.assertEqual(st.status_code, 200, st.text)
        sid = st.json()["id"]

        # Bob sees Alice's unseen status & views it
        groups = c_bob.get("/api/statuses").json()["groups"]
        self.assertEqual(len(groups), 1)
        self.assertTrue(groups[0]["has_unseen"])
        c_bob.post(f"/api/statuses/{sid}/view")

        groups_after = c_bob.get("/api/statuses").json()["groups"]
        self.assertFalse(groups_after[0]["has_unseen"])
        self.assertEqual(groups_after[0]["items"][0]["views_count"], 1)

        # Live WebSocket push from sync POST /api/messages reaches Bob immediately!
        with c_bob.websocket_connect("/ws") as ws:
            c_alice.post("/api/messages", json={"scope": "direct", "target_id": bob_id, "body": "Live Sync Test!"})
            ev = ws.receive_json()
            self.assertEqual(ev["type"], "message:new")
            self.assertEqual(ev["message"]["body"], "Live Sync Test!")

        # Alice deletes her status
        self.assertEqual(c_alice.delete(f"/api/statuses/{sid}").status_code, 200)

    def test_platform_embed_sso_autologin(self) -> None:
        import base64
        import hashlib
        import hmac
        import json
        import time

        secret = "test-platform-sso-secret-key"
        os.environ["SAL_MUSIC_API_KEY"] = secret
        claims = {
            "platform": "video",
            "suite_subject": "42",
            "username": "admin",
            "display_name": "Sandro",
            "external_id": 77,
            "external_name": "Empathic Leon",
            "is_admin": False,
            "exp": int(time.time()) + 90,
        }
        b64 = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
        sig = hmac.new(secret.encode("utf-8"), b64.encode("utf-8"), hashlib.sha256).hexdigest()

        # Invalid signature must NOT set a session cookie
        c_bad = self.TestClient(self.app)
        bad_res = c_bad.get(f"/embed-sso?token={b64}.deadbeef&platform=video&theme=dark", follow_redirects=False)
        self.assertEqual(bad_res.status_code, 303)
        self.assertNotIn("sal_chat", bad_res.cookies)

        # Valid signed token logs in automatically and activates the platform identity
        c_ok = self.TestClient(self.app)
        ok_res = c_ok.get(f"/embed-sso?token={b64}.{sig}&platform=video&theme=dark", follow_redirects=False)
        self.assertEqual(ok_res.status_code, 303)
        self.assertIn("embed=1", ok_res.headers["location"])
        self.assertIn("platform=video", ok_res.headers["location"])
        self.assertIn("sal_chat", ok_res.cookies)

        boot = c_ok.get("/api/bootstrap").json()
        self.assertTrue(boot["authenticated"])
        self.assertEqual(boot["me"]["name"], "Empathic Leon")
        self.assertIn("Channel", boot["me"]["badges"])
        self.assertTrue(boot["me"]["chat_admin"])

    def test_profile_rename_alias_search_addressbook_and_mail(self) -> None:
        c_leon, leon_id = self._register_client("leon_old")
        c_fan, fan_id = self._register_client("fan_user")

        # Establish an active 1:1 conversation so rename posts a system notice
        c_fan.post("/api/messages", json={"scope": "direct", "target_id": leon_id, "body": "Hallo Leon!"})

        # Leon sets phone, email & changes display name
        upd = c_leon.patch(
            "/api/profile",
            json={
                "title": "Leon Aktivist",
                "handle": "leon_aktivist",
                "phone": "+49 176 99887766",
                "contact_email": "admin@example.local",
                "bio": "Musik & Videos",
            },
        )
        self.assertEqual(upd.status_code, 200, upd.text)
        data = upd.json()
        self.assertEqual(data["name"], "Leon Aktivist")
        self.assertEqual(data["former_name"], "leon_old")
        self.assertIn("leon_old", data["former_names"])
        self.assertEqual(data["phone"], "+49 176 99887766")
        self.assertEqual(data["contact_email"], "admin@example.local")

        # Fan sees the new name + former_name alias in bootstrap contacts AND system notice in chat
        fan_boot = c_fan.get("/api/bootstrap").json()
        leon_contact = next(c for c in fan_boot["contacts"] if c["id"] == leon_id)
        self.assertEqual(leon_contact["name"], "Leon Aktivist")
        self.assertEqual(leon_contact["former_name"], "leon_old")

        msgs = c_fan.get(f"/api/messages?scope=direct&target_id={leon_id}").json()["messages"]
        sys_msgs = [m for m in msgs if m["msg_type"] == "system"]
        self.assertEqual(len(sys_msgs), 1)
        self.assertIn("leon_old", sys_msgs[0]["body"])
        self.assertIn("Leon Aktivist", sys_msgs[0]["body"])

        # User remains discoverable by old name, normalized phone digits, and email
        for query in ("leon_old", "017699887766", "17699887766", "admin@example.local", "Leon Aktivist"):
            s_res = c_fan.get(f"/api/users/search?q={query}").json()
            found_ids = [u["id"] for u in s_res["users"]]
            self.assertIn(leon_id, found_ids, f"Failed to find user for query={query}")

        # Per-identity Address Book CRUD + auto-link + vCard import & export
        ab_add = c_fan.post(
            "/api/addressbook/contacts",
            json={"display_name": "Leon Kontakt", "email": "admin@example.local", "phone": "+4917699887766", "organization": "SAL"},
        )
        self.assertEqual(ab_add.status_code, 200, ab_add.text)
        self.assertEqual(ab_add.json()["contact"]["linked_account_id"], leon_id)

        vcf_payload = (
            "BEGIN:VCARD\r\n"
            "VERSION:3.0\r\n"
            "UID:ext-uid-123\r\n"
            "FN:Studio Gast\r\n"
            "TEL;TYPE=CELL:+49 151 22334455\r\n"
            "EMAIL;TYPE=INTERNET:gast@example.org\r\n"
            "ORG:SAL Music\r\n"
            "END:VCARD\r\n"
        )
        imp = c_fan.post("/api/addressbook/import", json={"vcard_text": vcf_payload})
        self.assertEqual(imp.status_code, 200, imp.text)
        self.assertEqual(imp.json()["imported_count"], 1)

        ab_list = c_fan.get("/api/addressbook").json()
        self.assertEqual(len(ab_list["contacts"]), 2)
        # Leon's own address book is separate (per-identity isolation)
        self.assertEqual(len(c_leon.get("/api/addressbook").json()["contacts"]), 0)

        exp = c_fan.get("/api/addressbook/export.vcf")
        self.assertEqual(exp.status_code, 200)
        self.assertIn("FN:Studio Gast", exp.text)
        self.assertIn("FN:Leon Kontakt", exp.text)

        # Mail accounts list endpoint works cleanly per identity
        m_res = c_fan.get("/api/mail/accounts")
        self.assertEqual(m_res.status_code, 200, m_res.text)
        self.assertEqual(m_res.json()["accounts"], [])


if __name__ == "__main__":
    unittest.main()
