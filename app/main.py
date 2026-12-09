import os
import sys

# adds parent folder to pythons import search path so tools and agents work normally
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hmac
import hashlib
import logging
from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.responses import JSONResponse
from dotenv import load_dotenv
from tools.github_poster import post_review_comments
from tools.auth import get_installation_access_token

# Import agent
from agents.graph import app as agent_app

# Load environment variables
load_dotenv()

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI()
server = app  # backward-compatible name


# Use shared secret between github and us to verify the that github indeed sent POST
def verify_signature(payload_bytes: bytes, signature_header: str) -> bool:
    secret_key = "GITHUB_WEBHOOK_SECRET_DEV" if os.getenv("ENV") == "dev" else "GITHUB_WEBHOOK_SECRET"
    secret = os.getenv(secret_key, "")
    expected_256 = "sha256=" + hmac.new(secret.encode(), payload_bytes, hashlib.sha256).hexdigest()
    result_256 = hmac.compare_digest(expected_256, signature_header or "")
    expected_1 = "sha1=" + hmac.new(secret.encode(), payload_bytes, hashlib.sha1).hexdigest()
    result_1 = hmac.compare_digest(expected_1, signature_header or "")
    result = result_256 or result_1
    if not result:
        print(f"[SIGFAIL] secret_len={len(secret)} payload_len={len(payload_bytes)} header={signature_header[:50]}... expected_256={expected_256[:50]}... expected_1={expected_1[:50]}...")
    return result


# actual endpoint to which github sends the data
@app.post('/webhook')
async def github_webhook(request: Request, background_tasks: BackgroundTasks):
    """
    Webhook listener. GitHub POSTs here whenever a Pull Request is
    opened, synchronized, or reopened.
    """
    # 0. Verify the request is actually from GitHub
    signature = request.headers.get("X-Hub-Signature-256", "")
    payload = await request.body()
    if not verify_signature(payload, signature):
        return JSONResponse({"status": "error", "reason": "Invalid signature"}, status_code=401)

    try:
        data = await request.json()
    except Exception:
        data = None

    # 1. Validate: must be a PR event from a GitHub App installation
    if not data or 'pull_request' not in data:
        return JSONResponse({"status": "ignored", "reason": "Not a PR event"}, status_code=200)

    # installation id is sent by github every single time btw
    if 'installation' not in data:
        return JSONResponse({"status": "ignored", "reason": "No installation ID. Is this a GitHub App?"}, status_code=200)

    installation_id = data['installation']['id']
    dynamic_token = get_installation_access_token(installation_id)

    if not dynamic_token:
        return JSONResponse({"status": "error", "reason": "Could not generate auth token"}, status_code=500)

    action = data.get('action')
    if action not in ['opened', 'synchronize', 'reopened']:
        return JSONResponse({"status": "ignored", "reason": f"Action '{action}' not supported"}, status_code=200)

    # 2. Extract data from payload
    pr_info = data['pull_request']
    repo_info = data['repository']

    repo_url = repo_info['clone_url']
    commit_sha = pr_info['head']['sha']
    pr_number = pr_info['number']
    target_branch = pr_info['base']['ref']

    logger.info(f"PR #{pr_number} detected! Commit: {commit_sha} -> {target_branch}")

    # 3. Trigger the autonomous agent in the background and return 202 immediately.
    initial_state = {
        "repo_url": repo_url,
        "pr_number": pr_number,
        "commit_sha": commit_sha,
        "github_token": dynamic_token,
        "target_branch": target_branch,
        "review_status": "pending",
        "lint_errors": [],
        "comments": [],
    }

    def run_review():
        result = agent_app.invoke(initial_state)
        if result.get('comments'):
            post_review_comments(
                repo_url,
                pr_number,
                result['comments'],
                dynamic_token,
            )

    background_tasks.add_task(run_review)

    return JSONResponse({"status": "accepted"}, status_code=202)


if __name__ == '__main__':
    import uvicorn
    print("Server running on http://localhost:5000/webhook")
    uvicorn.run(app, host='0.0.0.0', port=5000)
