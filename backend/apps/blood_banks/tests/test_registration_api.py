from unittest.mock import patch

from django.db import IntegrityError
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import Role, User, UserRole
from apps.blood_banks.models import (
    BloodBank,
    BloodBankVerification,
)
from apps.locations.models import Location


class BloodBankAccountRegistrationAPITests(APITestCase):
    def setUp(self):
        self.registration_url = reverse(
            "blood_banks:blood-bank-register"
        )
        self.login_url = reverse("accounts:login")
        self.payload = {
            "account": {
                "email": "operator@example.com",
                "password": "StrongBankPass@123",
                "password_confirm": "StrongBankPass@123",
                "first_name": "Bank",
                "last_name": "Operator",
                "phone_number": "9876543210",
            },
            "blood_bank": {
                "name": "New Community Blood Bank",
                "category": BloodBank.Category.PRIVATE,
                "contact_number": "02563234567",
                "mobile_number": "9876543210",
                "email": "contact@newbank.example",
                "service_time": "24x7",
                "license_number": "BANK-LICENCE-001",
                "location": {
                    "address_line": "Main Road",
                    "city": "Shirpur",
                    "district": "Dhule",
                    "state": "Maharashtra",
                    "pincode": "425405",
                    "latitude": "21.349000",
                    "longitude": "74.879000",
                },
            },
        }

    def register(self, payload=None):
        return self.client.post(
            self.registration_url,
            payload or self.payload,
            format="json",
        )

    def test_valid_registration_creates_linked_account_bank_and_role(self):
        response = self.register()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("tokens", response.data)

        user = User.objects.get(email="operator@example.com")
        blood_bank = BloodBank.objects.get(
            name="New Community Blood Bank"
        )

        self.assertEqual(blood_bank.owner, user)
        self.assertTrue(user.check_password("StrongBankPass@123"))
        self.assertNotEqual(user.password, "StrongBankPass@123")
        self.assertTrue(user.has_role(Role.Code.BLOOD_BANK_STAFF))
        self.assertFalse(user.has_role(Role.Code.ADMIN))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(
            blood_bank.verification_status,
            BloodBank.VerificationStatus.PENDING,
        )
        self.assertEqual(blood_bank.source, BloodBank.Source.USER_REGISTERED)
        verification = BloodBankVerification.objects.get(
            blood_bank=blood_bank
        )
        self.assertEqual(verification.submitted_by, user)
        self.assertEqual(
            verification.status,
            BloodBankVerification.Status.PENDING,
        )

    def test_registered_account_can_use_existing_login_endpoint(self):
        self.register()

        response = self.client.post(
            self.login_url,
            {
                "email": "operator@example.com",
                "password": "StrongBankPass@123",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.assertIn(
            Role.Code.BLOOD_BANK_STAFF,
            response.data["user"]["roles"],
        )

    @patch(
        "apps.blood_banks.serializers.BloodBank.objects.create",
        side_effect=IntegrityError("simulated bank creation failure"),
    )
    def test_registration_rolls_back_when_bank_creation_fails(
        self,
        _create_bank,
    ):
        with self.assertRaises(IntegrityError):
            self.register()

        self.assertFalse(
            User.objects.filter(email="operator@example.com").exists()
        )
        self.assertFalse(
            UserRole.objects.filter(
                user__email="operator@example.com"
            ).exists()
        )
        self.assertFalse(
            Location.objects.filter(city="Shirpur").exists()
        )

    def test_invalid_and_missing_fields_are_rejected(self):
        invalid_payload = {
            **self.payload,
            "account": {
                **self.payload["account"],
                "password_confirm": "DifferentPassword@123",
            },
            "blood_bank": {
                **self.payload["blood_bank"],
                "name": "No",
            },
        }

        invalid_response = self.register(invalid_payload)
        missing_response = self.register(
            {"account": self.payload["account"]}
        )

        self.assertEqual(
            invalid_response.status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            missing_response.status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertFalse(User.objects.exists())

    def test_duplicate_email_is_rejected(self):
        User.objects.create_user(
            email="operator@example.com",
            password="ExistingPassword@123",
        )

        response = self.register()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            User.objects.filter(email="operator@example.com").count(),
            1,
        )
        self.assertFalse(BloodBank.objects.exists())

    def test_privilege_and_ownership_injection_is_rejected(self):
        payload = {
            **self.payload,
            "account": {
                **self.payload["account"],
                "role": Role.Code.ADMIN,
                "is_staff": True,
                "is_superuser": True,
            },
            "blood_bank": {
                **self.payload["blood_bank"],
                "owner": "00000000-0000-0000-0000-000000000000",
                "verification_status": (
                    BloodBank.VerificationStatus.VERIFIED
                ),
                "is_public": True,
            },
        }

        response = self.register(payload)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(User.objects.exists())
        self.assertFalse(BloodBank.objects.exists())

    def test_pending_bank_is_excluded_from_public_discovery(self):
        self.register()
        blood_bank = BloodBank.objects.get(
            name="New Community Blood Bank"
        )

        response = self.client.get(
            reverse("blood_banks:blood-bank-list")
        )
        detail_response = self.client.get(
            reverse(
                "blood_banks:blood-bank-detail",
                kwargs={"slug": blood_bank.slug},
            )
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)
        self.assertEqual(
            detail_response.status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_application_admin_can_retrieve_and_verify_pending_bank(self):
        self.register()
        blood_bank = BloodBank.objects.get(
            name="New Community Blood Bank"
        )
        application_admin = User.objects.create_user(
            email="application-admin@example.com",
            password="AdminPassword@123",
        )
        admin_role = Role.objects.get_or_create(
            code=Role.Code.ADMIN,
            defaults={"name": Role.Code.ADMIN.label},
        )[0]
        UserRole.objects.create(
            user=application_admin,
            role=admin_role,
            is_primary=True,
        )
        self.assertFalse(application_admin.is_staff)

        self.client.force_authenticate(user=application_admin)
        detail_response = self.client.get(
            reverse(
                "blood_banks:blood-bank-detail",
                kwargs={"slug": blood_bank.slug},
            )
        )
        verify_response = self.client.post(
            reverse(
                "blood_banks:blood-bank-verify",
                kwargs={"slug": blood_bank.slug},
            ),
            {"status": BloodBankVerification.Status.APPROVED},
            format="json",
        )

        self.assertEqual(detail_response.status_code, status.HTTP_200_OK)
        self.assertEqual(verify_response.status_code, status.HTTP_200_OK)
        blood_bank.refresh_from_db()
        self.assertEqual(
            blood_bank.verification_status,
            BloodBank.VerificationStatus.VERIFIED,
        )

    def test_ordinary_and_is_staff_only_users_cannot_verify(self):
        self.register()
        blood_bank = BloodBank.objects.get(
            name="New Community Blood Bank"
        )
        verify_url = reverse(
            "blood_banks:blood-bank-verify",
            kwargs={"slug": blood_bank.slug},
        )
        ordinary = User.objects.create_user(
            email="ordinary@example.com",
            password="OrdinaryPassword@123",
        )
        staff_only = User.objects.create_user(
            email="staff@example.com",
            password="StaffPassword@123",
            is_staff=True,
        )

        for user in (ordinary, staff_only):
            self.client.force_authenticate(user=user)
            response = self.client.post(
                verify_url,
                {"status": BloodBankVerification.Status.APPROVED},
                format="json",
            )
            self.assertEqual(
                response.status_code,
                status.HTTP_403_FORBIDDEN,
            )

        blood_bank.refresh_from_db()
        self.assertEqual(
            blood_bank.verification_status,
            BloodBank.VerificationStatus.PENDING,
        )
