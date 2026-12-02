"""Publication must be explicitly enabled and originate from main."""
import os


def publication_allowed(event, ref, enabled, repository):
    return (
        repository == "MarVinPL/ai-chess-arena"
        and event in ("push", "workflow_dispatch")
        and ref == "refs/heads/main"
        and enabled == "true"
    )


if __name__ == "__main__":
    allowed = publication_allowed(
        os.environ.get("GITHUB_EVENT_NAME", ""),
        os.environ.get("GITHUB_REF", ""),
        os.environ.get("PAGES_ENABLED", ""),
        os.environ.get("GITHUB_REPOSITORY", ""),
    )
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write("enabled=" + str(allowed).lower() + "\n")
    print("Pages publication gate:", "enabled" if allowed else "closed")
