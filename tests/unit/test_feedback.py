"""Unit tests for feedback collection system."""

from unittest.mock import MagicMock, patch

import requests

from neurodatahub import feedback


class TestShouldPromptFeedback:
    """Test feedback prompt schedule logic."""

    def test_force_always_prompts(self):
        assert feedback._should_prompt_feedback(0, 0, force=True) is True
        assert feedback._should_prompt_feedback(5, 5, force=True) is True

    def test_scheduled_run_counts_prompt_once(self):
        for run_count in [1, 3, 10, 30, 50, 100, 150]:
            assert feedback._should_prompt_feedback(run_count, 0, force=False) is True
            assert (
                feedback._should_prompt_feedback(run_count, run_count, force=False)
                is False
            )

    def test_unscheduled_run_counts_do_not_prompt(self):
        for run_count in [0, 2, 4, 15, 75]:
            assert feedback._should_prompt_feedback(run_count, 0, force=False) is False


class TestFeedbackRatingAndDetail:
    """Test rating and detail-level prompts."""

    @patch("neurodatahub.feedback._show_privacy_notice_if_needed")
    @patch("neurodatahub.feedback.Prompt.ask")
    def test_rating_choices(self, mock_prompt, _mock_privacy):
        expected = {
            "1": "Bad",
            "2": "Fine",
            "3": "Good",
            "4": "Excellent",
            "6": None,
        }
        for choice, value in expected.items():
            mock_prompt.return_value = choice
            assert feedback._get_feedback_rating() == value

    @patch("neurodatahub.feedback._show_privacy_notice_if_needed")
    @patch("neurodatahub.feedback.Prompt.ask")
    def test_rating_custom_message_and_truncation(self, mock_prompt, _mock_privacy):
        mock_prompt.side_effect = ["5", "x" * 350]
        result = feedback._get_feedback_rating()
        assert result == "x" * 300

    @patch("neurodatahub.feedback._show_privacy_notice_if_needed")
    @patch("neurodatahub.feedback.Prompt.ask", side_effect=KeyboardInterrupt)
    def test_rating_keyboard_interrupt(self, _mock_prompt, _mock_privacy):
        assert feedback._get_feedback_rating() is None

    @patch("neurodatahub.feedback.Prompt.ask")
    def test_detail_level_choices(self, mock_prompt):
        mock_prompt.return_value = "1"
        assert feedback._get_feedback_detail_level() == "quick"
        mock_prompt.return_value = "2"
        assert feedback._get_feedback_detail_level() == "detailed"
        mock_prompt.side_effect = KeyboardInterrupt
        assert feedback._get_feedback_detail_level() == "quick"


class TestBuildAndSendFeedback:
    """Test feedback payload construction and HTTP submission."""

    @patch("neurodatahub.feedback._get_system_info")
    def test_build_payload_quick_and_detailed(self, mock_sys_info):
        mock_sys_info.return_value = {
            "os": "macOS",
            "cli_version": "1.1.0",
            "python_version": "3.12.0",
        }
        quick = feedback._build_feedback_payload("Good", "quick")
        assert quick["type"] == "feedback"
        assert quick["feedback_rating"] == "Good"
        assert quick["feedback_level"] == "quick"
        assert quick["os"] == "macOS"

        detailed = feedback._build_feedback_payload(
            "Excellent",
            "detailed",
            detailed_data={"career_stage": "PhD"},
            log_summary={
                "summary": "ok",
                "total_errors": 0,
                "total_warnings": 1,
                "error_counts": {},
            },
        )
        assert detailed["career_stage"] == "PhD"
        assert detailed["log_analysis"]["total_warnings"] == 1

    @patch("neurodatahub.feedback.requests.post")
    def test_send_feedback_success_and_failures(self, mock_post):
        mock_post.return_value = MagicMock(status_code=200)
        assert feedback._send_feedback_event({"type": "feedback"}) is True

        mock_post.return_value = MagicMock(status_code=500)
        assert feedback._send_feedback_event({"type": "feedback"}) is False

        mock_post.side_effect = requests.exceptions.Timeout()
        assert feedback._send_feedback_event({"type": "feedback"}) is False


class TestMaybePromptFeedback:
    """Test high-level feedback workflow."""

    @patch("neurodatahub.feedback.get_state_manager")
    @patch("neurodatahub.feedback._get_feedback_rating")
    def test_skips_when_not_scheduled(self, mock_rating, mock_get_state):
        mock_state = MagicMock()
        mock_state.get_successful_runs.return_value = 2
        mock_state.get_last_feedback_run_count.return_value = 1
        mock_get_state.return_value = mock_state

        feedback.maybe_prompt_feedback(force=False)
        mock_rating.assert_not_called()

    @patch("neurodatahub.feedback.get_state_manager")
    @patch("neurodatahub.feedback._get_feedback_rating", return_value=None)
    @patch("neurodatahub.feedback._send_feedback_event")
    def test_cancelled_rating_updates_run_count_without_sending(
        self, mock_send, _mock_rating, mock_get_state
    ):
        mock_state = MagicMock()
        mock_state.get_successful_runs.return_value = 3
        mock_state.get_last_feedback_run_count.return_value = 1
        mock_get_state.return_value = mock_state

        feedback.maybe_prompt_feedback(force=False)
        mock_send.assert_not_called()
        mock_state.update_last_feedback_run_count.assert_called_once_with(3)

    @patch("neurodatahub.feedback.get_state_manager")
    @patch("neurodatahub.feedback._get_feedback_rating", return_value="Good")
    @patch("neurodatahub.feedback._get_feedback_detail_level", return_value="quick")
    @patch("neurodatahub.feedback._send_feedback_event", return_value=True)
    def test_quick_feedback_sends_and_records_consent(
        self, mock_send, _mock_level, _mock_rating, mock_get_state
    ):
        mock_state = MagicMock()
        mock_state.get_successful_runs.return_value = 1
        mock_state.get_last_feedback_run_count.return_value = 0
        mock_state.get_current_download_log_path.return_value = None
        mock_get_state.return_value = mock_state

        feedback.maybe_prompt_feedback(force=False)
        mock_state.set_feedback_consent.assert_called_once_with(True)
        mock_send.assert_called_once()
        mock_state.update_last_feedback_run_count.assert_called_once_with(1)
