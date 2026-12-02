import unittest
from unittest.mock import Mock

from redcap_display.environment import environment_from_api


class ReviewEnvironment(unittest.TestCase):
    def test_warns_when_requested_username_is_not_in_the_user_list(self):
        answers = {
            "project": {},
            "user": [{"username": "alice", "firstname": "Alice", "lastname": "Smith", "email": "a@example.com"}],
            "version": "16.0.56",
            "event": [],
        }
        post = Mock(side_effect=lambda _url, fields: answers[fields["content"]])

        with self.assertWarnsRegex(UserWarning, "username 'missing' was not found"):
            result = environment_from_api("https://redcap.example/api/", "TOKEN", post=post, username="missing")

        self.assertNotIn("user-name", result["environment"])
        post.assert_called()

    def test_ignores_html_looking_version_response(self):
        answers = {"project": {}, "user": [], "version": "<html><body>Login</body></html>", "event": []}
        post = Mock(side_effect=lambda _url, fields: answers[fields["content"]])

        result = environment_from_api("https://redcap.example/api/", "TOKEN", post=post)

        self.assertNotIn("redcap-version", result["environment"])
        post.assert_called()


if __name__ == "__main__":
    unittest.main()