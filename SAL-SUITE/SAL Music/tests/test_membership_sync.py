import os
import unittest
from unittest.mock import patch

from test_platform import app, engine, SessionLocal
from fastapi.testclient import TestClient
from app.models import AgencyMembership, AgencyUserLink, User


class MembershipSyncTest(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        engine.dispose()

    def test_internal_sync_requires_key_and_updates_linked_account(self):
        with patch.dict(os.environ, {'SAL_AGENCY_API_KEY': 'sync-test-secret'}), TestClient(app) as client:
            with SessionLocal() as db:
                user = User(username='sync-test-user', password_hash='unused')
                db.add(user)
                db.flush()
                db.add(AgencyUserLink(agency_user_id=987654, music_user_id=user.id))
                user_id = user.id
                db.commit()
            path = '/api/platform/video/memberships/987654'
            data = {'is_premium': True, 'is_vip': True}
            self.assertEqual(client.put(path, json=data).status_code, 401)
            headers = {'Authorization': 'Bearer sync-test-secret'}
            self.assertEqual(client.put(path, json=data, headers=headers).status_code, 200)
            self.assertEqual(client.get(path, headers=headers).json(), data)
            with SessionLocal() as db:
                user = db.get(User, user_id)
                self.assertTrue(user.is_premium and user.is_vip)
                self.assertEqual(user.membership, 'vip')
            self.assertEqual(client.put(path, json={'is_premium': False, 'is_vip': False}, headers=headers).status_code, 200)
            with SessionLocal() as db:
                user = db.get(User, user_id)
                self.assertFalse(user.is_premium or user.is_vip)
                db.delete(db.get(AgencyUserLink, 987654))
                db.delete(db.get(AgencyMembership, 987654))
                db.delete(user)
                db.commit()
