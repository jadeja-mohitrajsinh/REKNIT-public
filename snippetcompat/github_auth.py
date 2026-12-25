"""Exchange a GitHub App authorization code using deployment-scoped settings."""
import json
import os
import re
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def exchange(event):
    origin = os.environ.get("GITHUB_FRONTEND_ORIGIN", "")
    client_id = os.environ.get("GITHUB_CLIENT_ID", "")
    secret_arn = os.environ.get("GITHUB_CLIENT_SECRET_ARN", "")
    if not all((origin, client_id, secret_arn)):
        return 503, {"error": "GitHub sign-in is awaiting app configuration."}
    if event.get("headers", {}).get("origin") != origin:
        return 403, {"error": "This origin cannot authorize GitHub for REKNIT."}

    try:
        body = event.get("body") or ""
        if len(body) > 4096:
            raise ValueError
        values = json.loads(body)
        code, verifier = values["code"], values["verifier"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", code) or not re.fullmatch(
            r"[A-Za-z0-9._~-]{43,128}", verifier
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        return 400, {"error": "Invalid OAuth response. Start sign-in again."}

    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        secret = boto3.client("secretsmanager").get_secret_value(SecretId=secret_arn)["SecretString"]
        request = Request("https://github.com/login/oauth/access_token", data=urlencode({
            "client_id": client_id,
            "client_secret": secret,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": origin + "/github/callback",
        }).encode(), headers={"Accept": "application/json",
                             "Content-Type": "application/x-www-form-urlencoded"})
        with urlopen(request, timeout=4) as response:
            payload = json.loads(response.read(8192))
    except (BotoCoreError, ClientError, URLError, ValueError, KeyError):
        return 502, {"error": "GitHub sign-in is temporarily unavailable."}

    token = payload.get("access_token")
    if not isinstance(token, str) or not token or len(token) > 2048:
        return 401, {"error": "GitHub did not authorize this session. Start sign-in again."}
    return 200, {"token": token}
