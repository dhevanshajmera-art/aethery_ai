
import logging
import os

from dotenv import load_dotenv
from tavily import TavilyClient

load_dotenv()

logger = logging.getLogger(__name__)

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "").strip()

WEB_SEARCH_ENABLED = (
    os.getenv("WEB_SEARCH_ENABLED", "1").strip() == "1"
)

try:
    WEB_SEARCH_MAX_RESULTS = max(
        1,
        min(10, int(os.getenv("WEB_SEARCH_MAX_RESULTS", "5")))
    )
except ValueError:
    WEB_SEARCH_MAX_RESULTS = 5


def search_web(query):
    """
    Search the web using Tavily.

    Returns:
        A dictionary containing an answer and source results.
    """

    if not WEB_SEARCH_ENABLED:
        raise RuntimeError("Web search is disabled.")

    if not TAVILY_API_KEY:
        raise RuntimeError("TAVILY_API_KEY is missing.")

    if not isinstance(query, str) or not query.strip():
        raise ValueError("Search query cannot be empty.")

    query = query.strip()

    if len(query) > 1000:
        raise ValueError("Search query is too long.")

    client = TavilyClient(api_key=TAVILY_API_KEY)

    response = client.search(
        query=query,
        search_depth="basic",
        max_results=WEB_SEARCH_MAX_RESULTS,
        include_answer=True
    )

    sources = []

    for result in response.get("results", []):

        title = result.get("title")
        url = result.get("url")
        content = result.get("content")

        if not title or not url or not content:
            continue

        sources.append({
            "title": str(title)[:300],
            "url": str(url),
            "content": str(content)[:3000]
        })

    return {
        "answer": response.get("answer") or "",
        "sources": sources
    }
if __name__ == "__main__":

    result = search_web(
        "Latest developments in artificial intelligence"
    )

    print("\nSEARCH ANSWER:")
    print(result["answer"])

    print("\nSOURCES:")

    for source in result["sources"]:
        print(source["title"])
        print(source["url"])
        print()