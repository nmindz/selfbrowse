"""Fewer bot blocks: a visible Chrome and a saved profile.

Selfbrowse always starts your installed Chrome as a plain process, with no WebDriver and no
automation switches. Large retail sites still score headless, cookie-less browsers harshly: a
visible window with a profile that keeps cookies between runs gets through far more often.

    python examples/07_real_chrome_and_profile.py https://your-site.example
"""
import sys
from pathlib import Path

from selfbrowse import BrowseAgent, Browser

url = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"

browser = Browser(
    headless=False,                                  # visible
    channel="chrome",                                # Google Chrome (the default); "chromium" or "msedge" also work
    user_data_dir=Path("~/.selfbrowse/profile").expanduser(),   # cookies and logins survive between runs
    viewport=(1366, 850),
)
with browser:
    result = BrowseAgent(f"Open {url} and tell me the main heading.",
                         llm="anthropic:claude-haiku-4-5", browser=browser).run()
print(result.output if result.success else f"FAILED: {result.error}")
