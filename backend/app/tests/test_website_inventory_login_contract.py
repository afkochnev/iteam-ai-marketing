"""The actual disposable seeder address must pass ordinary login/response schemas."""

from datetime import UTC, datetime
from unittest import TestCase
from uuid import uuid4

from pydantic import ValidationError

from app.models.user import UserRole
from app.schemas.auth import LoginRequest, UserResponse
from app.tests.test_website_inventory_seed_guard import NONCE, load_guard


class InventoryLoginContractTests(TestCase):
    def test_actual_synthetic_email_helper_passes_login_and_authenticated_user_validation(self):
        seeder = load_guard()
        email = seeder.synthetic_email(NONCE)
        self.assertEqual(email, f"wcm-b-{NONCE[:12]}@example.com")
        login = LoginRequest(email=email, password="synthetic-browser-only-" + NONCE)
        response = UserResponse(
            id=uuid4(),
            email=email,
            full_name="Synthetic inventory owner",
            role=UserRole.MANAGER,
            is_active=True,
            created_at=datetime.now(UTC),
        )
        self.assertEqual(str(login.email), email)
        self.assertEqual(str(response.email), email)

    def test_reserved_dot_test_address_is_rejected_by_the_real_login_contract(self):
        with self.assertRaises(ValidationError):
            LoginRequest(
                email=f"wcm-b-{NONCE[:12]}@example.test",
                password="synthetic-browser-only-" + NONCE,
            )
