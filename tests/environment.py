import os
import tempfile

from cryptography.fernet import Fernet

OWNER_ID = "U" + "0" * 32
FRIEND_ID = "U" + "1" * 32
LINE_SECRET = "test-line-secret"
TASK_TOKEN = "test-task-token"

os.environ.update(
    {
        "LLM_PROVIDER": "gemini",
        "GOOGLE_API_KEY": "test-gemini-key",
        "STORAGE_BACKEND": "memory",
        "MCP_CONFIG_FILE": os.path.join(tempfile.gettempdir(), "buddy-tests-no-mcp.json"),
        "DATA_DIR": tempfile.mkdtemp(prefix="buddy-tests-"),
        "LINE_CHANNEL_SECRET": LINE_SECRET,
        "LINE_CHANNEL_ACCESS_TOKEN": "test-line-token",
        "LINE_ALLOWED_USER_IDS": f"{OWNER_ID},{FRIEND_ID}",
        "OWNER_USER_ID": OWNER_ID,
        "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "GOOGLE_OAUTH_CLIENT_ID": "test-client-id",
        "GOOGLE_OAUTH_CLIENT_SECRET": "test-client-secret",
        "GOOGLE_MAPS_API_KEY": "",
        "GITHUB_MCP_TOKEN": "",
        "PUBLIC_BASE_URL": "https://buddy.test",
        "TASK_TOKEN": TASK_TOKEN,
        "TIMEZONE": "Asia/Taipei",
        "DEFAULT_CITY": "台北",
    }
)
