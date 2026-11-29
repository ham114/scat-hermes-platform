"""Legacy parent links are provenance only; children own their lifecycle and usage."""


def reserve(db, jobs, context, task_id, parent):
    # The run-bound bridge already verifies owner/request permissions. Do not
    # attach, charge, or consult the planner's cumulative usage database.
    return


def reserve_request(db, jobs, task_id):
    return


def account_overrun(db, jobs, task_id):
    return
