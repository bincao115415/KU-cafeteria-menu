from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/weekly_menu.yml"


def test_every_menu_run_shares_a_lock_without_cancelling_the_active_publisher():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert workflow["concurrency"]["group"] == "ku-cafeteria-menu-publish"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert "if" not in workflow["concurrency"]


def test_queued_runner_checks_out_current_branch_instead_of_dispatch_sha():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    checkout = next(step for step in workflow["jobs"]["run"]["steps"]
                    if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["ref"] == "${{ github.ref_name }}"
