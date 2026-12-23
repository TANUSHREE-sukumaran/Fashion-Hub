import os
from pathlib import Path
from urllib.parse import urlparse
from dotenv import load_dotenv

# Find the project root directory
BASE_DIR = Path(__file__).resolve().parents[2]

# Load environment variables from the root .env file
load_dotenv(BASE_DIR / ".env")

# Some managed Windows environments set a disabled-proxy sentinel at
# 127.0.0.1:9. Requests treats it as a real proxy and all outbound API calls
# fail before reaching the provider. Remove only this known unusable setting;
# keep any configured, reachable proxy intact.
for _proxy_name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    _proxy_value = os.getenv(_proxy_name, "").strip()
    if not _proxy_value:
        continue
    _proxy = urlparse(_proxy_value if "://" in _proxy_value else f"http://{_proxy_value}")
    if (_proxy.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"} and _proxy.port == 9:
        os.environ.pop(_proxy_name, None)


class Settings:
    APP_NAME = os.getenv("APP_NAME", "Retail Pricing API")
    APP_VERSION = os.getenv("APP_VERSION", "1.0.0")
    DEBUG = os.getenv("DEBUG", "true").lower() == "true"

    # Optional LLM API keys for AI agent explanations (never hardcode keys)
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
    GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
    GROQ_API_KEY_ALT = os.getenv("GROQ_API_KEY_ALT", "")
    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
    GEMINI_API_KEY_ALT = os.getenv("GEMINI_API_KEY_ALT", "")
    LLM_MODEL = os.getenv("LLM_MODEL", "llama-3.3-70b-versatile")
    GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    GROQ_MODEL_ALT = os.getenv("GROQ_MODEL_ALT", "llama-3.1-8b-instant")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    GEMINI_MODEL_ALT = os.getenv("GEMINI_MODEL_ALT", "gemini-2.0-flash-lite")

    # Network timeouts (seconds)
    EXTERNAL_BARCODE_TIMEOUT = int(os.getenv("EXTERNAL_BARCODE_TIMEOUT", "5"))
    MCP_TIMEOUT_SECONDS = int(os.getenv("MCP_TIMEOUT_SECONDS", "30"))
    LLM_TIMEOUT_SECONDS = int(os.getenv("LLM_TIMEOUT_SECONDS", "15"))

    # Optional external barcode identification API keys (never hardcode or log)
    UPCITEMDB_API_KEY = os.getenv("UPCITEMDB_API_KEY", "").strip()
    BARCODELOOKUP_API_KEY = os.getenv("BARCODELOOKUP_API_KEY", "").strip()
    GO_UPC_API_KEY = os.getenv("GO_UPC_API_KEY", "").strip()
    EAN_SEARCH_TOKEN = os.getenv("EAN_SEARCH_TOKEN", "").strip()

    # Optional Amazon India Creators API credentials (OAuth 2.0)
    AMAZON_CREATORS_CLIENT_ID = os.getenv("AMAZON_CREATORS_CLIENT_ID", "").strip()
    AMAZON_CREATORS_CLIENT_SECRET = os.getenv("AMAZON_CREATORS_CLIENT_SECRET", "").strip()
    AMAZON_CREATORS_PARTNER_TAG = os.getenv("AMAZON_CREATORS_PARTNER_TAG", "").strip()
    AMAZON_CREATORS_VERSION = os.getenv("AMAZON_CREATORS_VERSION", "3.2").strip() or "3.2"
    AMAZON_CREATORS_TOKEN_URL = os.getenv("AMAZON_CREATORS_TOKEN_URL", "").strip()
    AMAZON_CREATORS_API_BASE = (
        os.getenv("AMAZON_CREATORS_API_BASE", "https://creatorsapi.amazon").strip()
        or "https://creatorsapi.amazon"
    )
    AMAZON_CREATORS_MARKETPLACE = (
        os.getenv("AMAZON_CREATORS_MARKETPLACE", "www.amazon.in").strip()
        or "www.amazon.in"
    )
    AMAZON_CREATORS_SCOPE = os.getenv("AMAZON_CREATORS_SCOPE", "").strip()

    # Optional AJIO replaceable authorized product-data provider / feed settings
    AJIO_DATA_PROVIDER = os.getenv("AJIO_DATA_PROVIDER", "").strip()
    AJIO_SEARCH_API_URL = os.getenv("AJIO_SEARCH_API_URL", "").strip()
    AJIO_API_KEY = os.getenv("AJIO_API_KEY", "").strip()
    AJIO_API_HEADER = os.getenv("AJIO_API_HEADER", "Authorization").strip() or "Authorization"
    AJIO_FEED_URL = os.getenv("AJIO_FEED_URL", "").strip()

    # Universal Google Search API settings (replaceable permitted provider)
    GOOGLE_SEARCH_PROVIDER = os.getenv("GOOGLE_SEARCH_PROVIDER", "").strip().lower()
    SERPER_API_KEY = os.getenv("SERPER_API_KEY", "").strip()
    SERPAPI_API_KEY = os.getenv("SERPAPI_API_KEY", "").strip()
    GOOGLE_CSE_API_KEY = os.getenv("GOOGLE_CSE_API_KEY", "").strip()
    GOOGLE_CSE_CX = os.getenv("GOOGLE_CSE_CX", "").strip()
    UNIVERSAL_DISCOVERY_MAX_RESULTS = int(
        os.getenv("UNIVERSAL_DISCOVERY_MAX_RESULTS", "10")
    )


settings = Settings()
