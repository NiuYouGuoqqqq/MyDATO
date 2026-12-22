"""Run the local UI and API together, without needing a permanent API token."""
import os
import secrets
import sys
from pathlib import Path

import uvicorn
from dotenv import dotenv_values

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    os.chdir(root)
    sys.path.insert(0, str(root / "src"))
    if not (os.getenv("DATA_AGENT_API_TOKEN") or dotenv_values(".env").get("DATA_AGENT_API_TOKEN")):
        token = secrets.token_urlsafe(32)
        os.environ["DATA_AGENT_API_TOKEN"] = token
        print(f"本次临时访问令牌（仅供本人复制到页面，请勿分享）\n{token}", flush=True)
    print("在浏览器打开 http://127.0.0.1:8000", flush=True)
    uvicorn.run("data_agent.api.main:app", host="127.0.0.1", port=8000)
