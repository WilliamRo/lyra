"""Fast CI runner (Task #262 Batch B): a zero-token, push-triggered check runner for a dedicated build host.

It polls the Git remote, runs a short check matrix on the newest commit of each branch inside a sandbox, and reports
green or red to Lyra's POST /api/v1/ci/runs with a reporter token. It never executes code from the branch under test as
part of the runner itself: the runner and its helper scripts come from its own pinned install.
"""
