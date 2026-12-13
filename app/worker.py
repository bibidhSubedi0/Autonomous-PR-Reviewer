import os
import sys

# adds parent folder to pythons import search path so tools and agents work normally
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

# The worker is a separate process, so it must load .env itself.
load_dotenv()

from celery import Celery

app = Celery(
    "pr_reviewer",
    broker=os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0"),
)

app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    worker_concurrency=int(os.getenv("CELERY_WORKER_CONCURRENCY", "1")),
    task_time_limit=300,
    task_soft_time_limit=240,
    broker_connection_retry_on_startup=True,
    timezone="UTC",
    enable_utc=True,
)


@app.task(name="app.worker.review_pr")
def review_pr(repo_url, commit_sha, pr_number, installation_id, target_branch):
    """
    Runs the full PR review pipeline inside the worker.

    The GitHub token is minted here (never sent through the broker) because
    installation tokens expire and queued jobs may wait before running.
    """
    from agents.graph import app as agent_app
    from tools.auth import get_installation_access_token
    from tools.github_poster import post_review_comments

    print(f"[worker] Received review job for PR #{pr_number} ({commit_sha[:7]})")

    token = get_installation_access_token(installation_id)
    if not token:
        raise RuntimeError(f"Could not obtain installation token for {installation_id}")

    initial_state = {
        "repo_url": repo_url,
        "pr_number": pr_number,
        "commit_sha": commit_sha,
        "github_token": token,
        "target_branch": target_branch,
        "review_status": "pending",
        "lint_errors": [],
        "comments": [],
    }

    result = agent_app.invoke(initial_state)
    comments = result.get("comments") or []

    if comments:
        post_review_comments(repo_url, pr_number, comments, token)

    print(f"[worker] Finished PR #{pr_number}: {len(comments)} comment(s)")
    return {"pr_number": pr_number, "comments": len(comments)}
