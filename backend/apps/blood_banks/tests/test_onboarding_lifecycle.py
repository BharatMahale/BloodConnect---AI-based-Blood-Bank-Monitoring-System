from datetime import timedelta

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.accounts.models import Role, User, UserRole
from apps.blood_banks.models import BloodBank
from apps.blood_requests.models import BloodRequest
from apps.blood_requests.services import create_blood_request
from apps.inventory.models import BloodComponent, BloodGroup, BloodInventory


class BloodBankOnboardingLifecycleTests(APITestCase):
    password = "StrongBankPass@123"

    def setUp(self):
        call_command("seed_inventory_reference", verbosity=0)
        self.admin = User.objects.create_user(
            email="lifecycle-admin@example.com",
            password="AdminPass@123",
        )
        admin_role, _ = Role.objects.get_or_create(
            code=Role.Code.ADMIN,
            defaults={"name": Role.Code.ADMIN.label},
        )
        UserRole.objects.create(
            user=self.admin,
            role=admin_role,
            is_primary=True,
        )
        self.requester = User.objects.create_user(
            email="lifecycle-requester@example.com",
            password="RequesterPass@123",
        )
        self.registration_url = reverse("blood_banks:blood-bank-register")
        self.register_bank()

    def register_bank(self):
        response = self.client.post(
            self.registration_url,
            {
                "account": {
                    "email": "lifecycle-bank@example.com",
                    "password": self.password,
                    "password_confirm": self.password,
                    "first_name": "Lifecycle",
                    "last_name": "Bank",
                },
                "blood_bank": {
                    "name": "Lifecycle Blood Bank",
                    "category": BloodBank.Category.CHARITY,
                    "license_number": "LIFECYCLE-001",
                    "location": {
                        "address_line": "Lifecycle Road",
                        "city": "Pune",
                        "district": "Pune",
                        "state": "Maharashtra",
                        "pincode": "411001",
                    },
                },
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.owner = User.objects.get(email="lifecycle-bank@example.com")
        self.bank = BloodBank.objects.get(owner=self.owner)
        self.verification = self.bank.verification_records.get()
        self.verify_url = reverse(
            "blood_banks:blood-bank-verify",
            kwargs={"slug": self.bank.slug},
        )

    def decide(self, decision, remarks):
        self.client.force_authenticate(user=self.admin)
        return self.client.post(
            self.verify_url,
            {"status": decision, "remarks": remarks},
            format="json",
        )

    def assert_second_decision_rejected(self, first, second):
        first_response = self.decide(first, "Original decision")
        self.assertEqual(first_response.status_code, status.HTTP_200_OK)
        self.verification.refresh_from_db()
        original = {
            "status": self.verification.status,
            "reviewed_by_id": self.verification.reviewed_by_id,
            "reviewed_at": self.verification.reviewed_at,
            "remarks": self.verification.remarks,
        }

        second_response = self.decide(second, "Attempted overwrite")

        self.assertEqual(second_response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("already been recorded", str(second_response.data))
        self.verification.refresh_from_db()
        self.assertEqual(
            {
                "status": self.verification.status,
                "reviewed_by_id": self.verification.reviewed_by_id,
                "reviewed_at": self.verification.reviewed_at,
                "remarks": self.verification.remarks,
            },
            original,
        )

    def test_repeated_approval_is_rejected_without_changing_review(self):
        self.assert_second_decision_rejected("APPROVED", "APPROVED")

    def test_approval_then_rejection_is_rejected_without_changing_review(self):
        self.assert_second_decision_rejected("APPROVED", "REJECTED")

    def test_rejection_then_approval_is_rejected_without_changing_review(self):
        self.assert_second_decision_rejected("REJECTED", "APPROVED")

    def test_repeated_rejection_is_rejected_without_changing_review(self):
        self.assert_second_decision_rejected("REJECTED", "REJECTED")

    def test_pending_and_rejected_banks_cannot_use_operational_apis(self):
        blood_group = BloodGroup.objects.get(name="O Positive")
        create_blood_group = BloodGroup.objects.exclude(pk=blood_group.pk).first()
        component = BloodComponent.objects.get(name="Whole Blood")
        inventory = BloodInventory.objects.create(
            blood_bank=self.bank,
            blood_group=blood_group,
            component=component,
            total_units=5,
        )
        blood_request = create_blood_request(
            requester=self.requester,
            request_data={
                "blood_bank": self.bank,
                "blood_group": blood_group,
                "component": component,
                "patient_name": "Lifecycle Patient",
                "units_required": 1,
                "hospital_name": "Lifecycle Hospital",
                "hospital_address": "Pune",
                "contact_phone": "9000000000",
                "required_date": timezone.localdate() + timedelta(days=1),
                "urgency": BloodRequest.Urgency.URGENT,
            },
        )
        self.client.force_authenticate(user=self.owner)

        for bank_status in (
            BloodBank.VerificationStatus.PENDING,
            BloodBank.VerificationStatus.REJECTED,
        ):
            with self.subTest(bank_status=bank_status):
                self.bank.verification_status = bank_status
                self.bank.save(update_fields=["verification_status", "updated_at"])
                create_response = self.client.post(
                    reverse("inventory:blood-inventory-list"),
                    {
                        "blood_bank": str(self.bank.id),
                        "blood_group": str(create_blood_group.id),
                        "component": str(component.id),
                    },
                    format="json",
                )
                stock_response = self.client.post(
                    reverse(
                        "inventory:blood-inventory-update-stock",
                        kwargs={"pk": inventory.pk},
                    ),
                    {
                        "transaction_type": "RECEIVED",
                        "quantity": 1,
                        "reason": "Blocked lifecycle operation",
                    },
                    format="json",
                )
                request_response = self.client.post(
                    reverse(
                        "blood_requests:blood-request-update-status",
                        kwargs={"pk": blood_request.pk},
                    ),
                    {"new_status": BloodRequest.Status.UNDER_REVIEW},
                    format="json",
                )
                self.assertEqual(create_response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(stock_response.status_code, status.HTTP_404_NOT_FOUND)
                self.assertEqual(request_response.status_code, status.HTTP_404_NOT_FOUND)

        inventory.refresh_from_db()
        blood_request.refresh_from_db()
        self.assertEqual(inventory.total_units, 5)
        self.assertEqual(blood_request.status, BloodRequest.Status.PENDING)

    def test_fresh_login_succeeds_before_and_after_approval(self):
        login_url = reverse("accounts:login")
        credentials = {
            "email": self.owner.email,
            "password": self.password,
        }
        pending_login = self.client.post(login_url, credentials, format="json")
        self.assertEqual(pending_login.status_code, status.HTTP_200_OK)
        self.assertEqual(self.bank.verification_status, BloodBank.VerificationStatus.PENDING)

        self.assertEqual(
            self.decide("APPROVED", "Lifecycle approval").status_code,
            status.HTTP_200_OK,
        )
        self.client.force_authenticate(user=None)
        approved_login = self.client.post(login_url, credentials, format="json")
        self.assertEqual(approved_login.status_code, status.HTTP_200_OK)
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.verification_status, BloodBank.VerificationStatus.VERIFIED)

