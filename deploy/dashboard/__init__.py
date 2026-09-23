"""Web dashboard for the Google Play deploy pipeline (deploy/).

A dependency-light control panel (Python's stdlib http.server, no web framework):
load a play_input.json or fill every field in the form, Validate it, then Deploy —
which runs manufacture -> app -> plan -> deploy with a live stage view and log.

    python -m deploy.dashboard            # serves http://127.0.0.1:8770

Validate is the same validate_input the CLI runs, and Deploy runs the same
`python -m deploy run`; the dashboard reimplements no pipeline logic.
"""
