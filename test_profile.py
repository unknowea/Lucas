import os
import unittest
from io import BytesIO
from unittest.mock import Mock, patch

from PIL import Image
from werkzeug.security import generate_password_hash

os.environ["DATABASE_URL"] = "sqlite://"

import app as application
from app import Chat, User, app, db


class ProfileRoutesTest(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.app_context = app.app_context()
        self.app_context.push()
        db.drop_all()
        db.create_all()
        self.user = User(
            username="beza",
            email="beza@example.com",
            password="not-a-real-password",
            display_name="Beza"
        )
        db.session.add(self.user)
        db.session.commit()
        self.client = app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.app_context.pop()

    def login_as_user(self):
        with self.client.session_transaction() as session:
            session["user_id"] = self.user.id

    def test_login_identifies_unknown_email_or_username(self):
        response = self.client.post("/login", data={
            "email": "unknown@example.com",
            "password": "any-password"
        })

        self.assertEqual(response.status_code, 401)
        self.assertIn(
            b"No account found with that email or username.",
            response.data
        )

    def test_login_identifies_incorrect_password(self):
        self.user.password = generate_password_hash("correct-password")
        db.session.commit()

        response = self.client.post("/login", data={
            "email": self.user.email,
            "password": "incorrect-password"
        })

        self.assertEqual(response.status_code, 401)
        self.assertIn(b"Incorrect password. Please try again.", response.data)

    def test_registration_requires_name_and_valid_gender(self):
        registration_data = {
            "name": "Beza Abera",
            "username": "new-user",
            "email": "new@example.com",
            "password": "test-password"
        }
        with patch.object(
            application,
            "persistent_account_storage_available",
            return_value=True
        ):
            for extra_data, expected_error in (
                ({}, "Please complete all fields."),
                ({"gender": "Other"}, "Choose Female or Male for gender."),
                ({"gender": "Female", "name": ""}, "Please complete all fields.")
            ):
                with self.subTest(extra_data=extra_data):
                    response = self.client.post(
                        "/register",
                        data={**registration_data, **extra_data}
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(expected_error.encode(), response.data)

        self.assertIsNone(User.query.filter_by(username="new-user").first())

    def test_registration_saves_full_name_username_and_gender(self):
        with patch.object(
            application,
            "persistent_account_storage_available",
            return_value=True
        ):
            response = self.client.post("/register", data={
                "name": "Beza Abera",
                "username": "beza-new",
                "gender": "Female",
                "email": "beza-new@example.com",
                "password": "test-password"
            })

        self.assertEqual(response.status_code, 302)
        user = User.query.filter_by(username="beza-new").first()
        self.assertIsNotNone(user)
        self.assertEqual(user.display_name, "Beza Abera")
        self.assertEqual(user.gender, "Female")

    def test_account_menu_hides_missing_email(self):
        self.user.email = None
        db.session.commit()
        self.login_as_user()

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"No email", response.data)

    def test_advanced_settings_are_hidden_from_users(self):
        self.login_as_user()
        response = self.client.get("/settings/account")

        self.assertEqual(response.status_code, 200)
        for label in (
            b"Connections",
            b"Environments",
            b"Billing",
            b"Usage",
            b"Plugins",
            b"Browser",
            b"Coding",
            b"Hooks",
            b"Git",
            b"Worktrees"
        ):
            self.assertNotIn(label, response.data)

        for section in (
            "connections",
            "environments",
            "billing",
            "usage",
            "plugins",
            "browser",
            "coding",
            "hooks",
            "git",
            "worktrees"
        ):
            with self.subTest(section=section):
                self.assertEqual(
                    self.client.get("/settings/" + section).status_code,
                    404
                )

        self.assertEqual(
            self.client.post("/settings/connections/save").status_code,
            404
        )

    def test_profile_is_private_by_default(self):
        response = self.client.get("/u/beza")

        self.assertEqual(response.status_code, 404)
        self.assertIn(b"Profile unavailable", response.data)

    def test_information_pages_are_separate_and_linked(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn(b'id="what-you-can-do"', home.data)
        self.assertIn(b'id="how-it-works"', home.data)
        self.assertIn(b'id="about-lucas"', home.data)
        self.assertIn(b'href="/founder"', home.data)
        self.assertIn(b'aria-controls="mobileSiteMenu"', home.data)
        self.assertIn(b'data-mobile-menu', home.data)
        self.assertEqual(self.client.get("/explore").status_code, 200)
        self.assertEqual(self.client.get("/how-it-works").status_code, 200)
        about = self.client.get("/about")
        self.assertEqual(about.status_code, 200)
        self.assertIn(b"Use AI thoughtfully", about.data)
        self.assertEqual(self.client.get("/preferences").status_code, 200)

        founder = self.client.get("/founder")

        self.assertEqual(founder.status_code, 200)
        self.assertIn(b"Beza Abera", founder.data)
        self.assertIn(b"founder", founder.data.lower())
        self.assertIn(b"founder-story", founder.data)

    def test_contact_page_waits_for_web3forms_key(self):
        with patch.object(application, "web3forms_access_key", None):
            response = self.client.post("/contact", data={
                "name": "Beza",
                "email": "beza@example.com",
                "message": "Hello Lucas"
            })

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"contact form is not connected yet", response.data)

    def test_contact_page_submits_through_web3forms_when_configured(self):
        response_mock = Mock()
        response_mock.__enter__ = Mock(return_value=response_mock)
        response_mock.__exit__ = Mock(return_value=False)
        response_mock.read.return_value = b'{"success": true}'
        with patch.object(application, "web3forms_access_key", "test-access-key"):
            with patch.object(application.urllib.request, "urlopen", return_value=response_mock) as urlopen:
                response = self.client.post("/contact", data={
                    "name": "Beza",
                    "email": "beza@example.com",
                    "message": "Hello Lucas"
                })

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Your message was sent", response.data)
        submitted_request = urlopen.call_args.args[0]
        self.assertIn(b"test-access-key", submitted_request.data)

    def test_public_profile_shows_only_selected_basic_details(self):
        self.user.public_profile = True
        self.user.bio = "I like building helpful things."
        db.session.add(Chat(
            user_id=self.user.id,
            title="A private conversation",
            created_at="today"
        ))
        db.session.commit()

        response = self.client.get("/u/BEZA")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Beza", response.data)
        self.assertIn(b"@beza", response.data)
        self.assertIn(b"I like building helpful things.", response.data)
        self.assertNotIn(b"beza@example.com", response.data)
        self.assertNotIn(b"A private conversation", response.data)

    def test_account_form_updates_username_and_public_visibility(self):
        self.login_as_user()

        response = self.client.post("/settings/account", data={
            "username": "beza.abera",
            "display_name": "Beza Abera",
            "gender": "Female",
            "bio": "Building Lucas.",
            "public_profile": "1"
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/settings/account?saved=1")
        self.assertTrue(db.session.get(User, self.user.id).public_profile)
        self.assertEqual(db.session.get(User, self.user.id).username, "beza.abera")
        self.assertEqual(db.session.get(User, self.user.id).gender, "Female")
        self.assertEqual(db.session.get(User, self.user.id).bio, "Building Lucas.")
        self.assertEqual(self.client.get("/u/beza.abera").status_code, 200)

    def test_duplicate_username_is_rejected(self):
        self.login_as_user()
        db.session.add(User(
            username="taken",
            email="taken@example.com",
            password="not-a-real-password",
            display_name="Taken"
        ))
        db.session.commit()

        response = self.client.post("/settings/account", data={
            "username": "TAKEN",
            "display_name": "Beza"
        })

        self.assertEqual(response.status_code, 409)
        self.assertIn(b"That username is already taken", response.data)

    def test_bio_over_limit_is_rejected(self):
        self.login_as_user()

        response = self.client.post("/settings/account", data={
            "username": "beza",
            "display_name": "Beza",
            "bio": "x" * 281
        })

        self.assertEqual(response.status_code, 400)
        self.assertIn(b"280 characters or fewer", response.data)
        self.assertIsNone(db.session.get(User, self.user.id).bio)

    def test_private_avatar_is_only_available_to_its_owner(self):
        image = BytesIO()
        Image.new("RGB", (8, 8), (45, 120, 70)).save(image, format="WEBP")
        self.user.avatar_data = image.getvalue()
        self.user.avatar_mimetype = "image/webp"
        db.session.commit()

        self.assertEqual(
            self.client.get("/avatar/{}".format(self.user.id)).status_code,
            404
        )

        self.login_as_user()
        response = self.client.get("/avatar/{}".format(self.user.id))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/webp")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_avatar_can_be_saved_and_removed(self):
        self.login_as_user()
        image = BytesIO()
        Image.new("RGB", (8, 8), (45, 120, 70)).save(image, format="BMP")

        response = self.client.post("/settings/account", data={
            "username": "beza",
            "display_name": "Beza",
            "avatar": (BytesIO(image.getvalue()), "avatar.bmp")
        }, content_type="multipart/form-data")

        self.assertEqual(response.status_code, 302)
        saved_user = db.session.get(User, self.user.id)
        self.assertEqual(saved_user.avatar_mimetype, "image/webp")
        self.assertTrue(saved_user.avatar_data.startswith(b"RIFF"))

        response = self.client.post("/settings/account", data={
            "username": "beza",
            "display_name": "Beza",
            "remove_avatar": "1"
        })

        self.assertEqual(response.status_code, 302)
        saved_user = db.session.get(User, self.user.id)
        self.assertIsNone(saved_user.avatar_data)
        self.assertIsNone(saved_user.avatar_mimetype)

    def test_unsupported_avatar_is_rejected(self):
        self.login_as_user()

        response = self.client.post("/settings/account", data={
            "username": "beza",
            "display_name": "Beza",
            "avatar": (BytesIO(b"not an image"), "avatar.svg")
        }, content_type="multipart/form-data")

        self.assertEqual(response.status_code, 400)
        self.assertIn(b"valid image file", response.data)


if __name__ == "__main__":
    unittest.main()
