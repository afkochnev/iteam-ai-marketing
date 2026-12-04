"""Release selection across GitHub pages without Docker or network access."""

from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
drill = importlib.import_module("release_drill")


def run(run_id, *, sha=None, status="completed", conclusion="success"):
    return {
        "id": run_id,
        "head_sha": sha or f"{run_id:040x}",
        "status": status,
        "conclusion": conclusion,
    }


class RecentBuildPairTests(unittest.TestCase):
    def select(self, pages, compatible):
        def prepare(run_id, output, cosign):
            self.assertEqual(cosign, "verified-cosign")
            self.assertEqual(output.name, f"release-{run_id}.json")
            if run_id not in compatible:
                raise drill.ReleaseError("IMAGE_SCHEMA_NOT_COMPATIBLE")

        with (
            patch.object(drill, "gh", side_effect=pages) as github,
            patch.object(drill, "prepare", side_effect=prepare) as verify,
        ):
            result = drill.recent_build_pair("verified-cosign")
        return result, github, verify

    def test_second_compatible_release_on_next_page_is_found(self):
        pages = [
            {"workflow_runs": [run(i) for i in range(1, 31)]},
            {"workflow_runs": [run(31), run(32)]},
        ]
        result, github, verify = self.select(pages, {30, 31})
        self.assertEqual(result, (31, 30))
        self.assertEqual(github.call_count, 2)
        self.assertTrue(github.call_args_list[0].args[0].endswith("&page=1"))
        self.assertTrue(github.call_args_list[1].args[0].endswith("&page=2"))
        self.assertEqual(
            [call.args[0] for call in verify.call_args_list], list(range(1, 32))
        )

    def test_both_compatible_releases_can_follow_an_incompatible_page(self):
        pages = [
            {"workflow_runs": [run(i) for i in range(1, 31)]},
            {"workflow_runs": [run(31), run(32)]},
        ]
        result, github, _ = self.select(pages, {31, 32})
        self.assertEqual(result, (32, 31))
        self.assertEqual(github.call_count, 2)

    def test_duplicate_sha_across_pages_cannot_supply_two_releases(self):
        pages = [
            {"workflow_runs": [run(i) for i in range(1, 31)]},
            {"workflow_runs": [run(31, sha=run(30)["head_sha"]), run(32)]},
        ]
        result, _, verify = self.select(pages, {30, 31, 32})
        self.assertEqual(result, (32, 30))
        self.assertNotIn(31, [call.args[0] for call in verify.call_args_list])

    def test_only_successful_completed_runs_are_verified(self):
        pages = [
            {
                "workflow_runs": [
                    run(1, status="in_progress"),
                    run(2, conclusion="failure"),
                    run(3),
                    run(4),
                ]
            }
        ]
        result, github, verify = self.select(pages, {3, 4})
        self.assertEqual(result, (4, 3))
        self.assertEqual([call.args[0] for call in verify.call_args_list], [3, 4])
        github.assert_called_once()

    def test_short_final_page_without_pair_retains_failure(self):
        pages = [
            {"workflow_runs": [run(i) for i in range(1, 31)]},
            {"workflow_runs": [run(31)]},
        ]
        with (
            patch.object(drill, "gh", side_effect=pages) as github,
            patch.object(
                drill,
                "prepare",
                side_effect=drill.ReleaseError("IMAGE_SCHEMA_NOT_COMPATIBLE"),
            ),
        ):
            with self.assertRaisesRegex(
                drill.ReleaseError,
                "^TWO_SUCCESSFUL_SCHEMA_COMPATIBLE_RELEASES_REQUIRED$",
            ):
                drill.recent_build_pair("verified-cosign")
        self.assertEqual(github.call_count, 2)

    def test_empty_page_terminates_after_a_full_page_with_only_one_release(self):
        pages = [
            {"workflow_runs": [run(i, sha=run(1)["head_sha"]) for i in range(1, 31)]},
            {"workflow_runs": []},
        ]
        with (
            patch.object(drill, "gh", side_effect=pages) as github,
            patch.object(drill, "prepare") as verify,
        ):
            with self.assertRaisesRegex(
                drill.ReleaseError,
                "^TWO_SUCCESSFUL_SCHEMA_COMPATIBLE_RELEASES_REQUIRED$",
            ):
                drill.recent_build_pair("verified-cosign")
        self.assertEqual(github.call_count, 2)
        verify.assert_called_once()

    def test_signature_or_other_verification_failure_is_never_skipped(self):
        pages = [{"workflow_runs": [run(1), run(2)]}]
        with (
            patch.object(drill, "gh", side_effect=pages) as github,
            patch.object(
                drill,
                "prepare",
                side_effect=drill.ReleaseError("SIGNATURE_VERIFICATION_FAILED"),
            ) as verify,
        ):
            with self.assertRaisesRegex(
                drill.ReleaseError, "^SIGNATURE_VERIFICATION_FAILED$"
            ):
                drill.recent_build_pair("verified-cosign")
        github.assert_called_once()
        verify.assert_called_once()

    def test_pair_on_first_page_stops_without_fetching_another_page(self):
        result, github, verify = self.select(
            [{"workflow_runs": [run(i) for i in range(1, 31)]}], {1, 2}
        )
        self.assertEqual(result, (2, 1))
        github.assert_called_once()
        self.assertEqual(verify.call_count, 2)


if __name__ == "__main__":
    unittest.main()
