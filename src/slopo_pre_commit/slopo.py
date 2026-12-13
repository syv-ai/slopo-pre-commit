"""Run Slopo with a redirect-refusing synchronous embedding transport."""

import httpx
import litellm
from slopo.cli import main


if __name__ == "__main__":
    with httpx.Client(follow_redirects=False) as client:
        litellm.client_session = client
        main()
