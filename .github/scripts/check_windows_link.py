"""Check that links.json's Windows link still leads to a current Windows ISO with a published SHA-256.

Run by .github/workflows/check-windows-link.yml. Exits 1 and writes issue.md when something needs fixing."""
import datetime
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from ezvm import catalog  # noqa: E402

MAX_AGE_DAYS = 400  # Microsoft puts out a new Windows version about once a year
EVAL_CENTER = "https://www.microsoft.com/en-us/evalcenter/download-windows-11-enterprise"


def problems() -> list[str]:
    links = json.loads((ROOT / "links.json").read_text())
    catalog.published_links = lambda: links  # check this checkout's links.json, not the one on GitHub
    source = catalog.CATALOG["windows"].source("x64")
    entry = links.get(source.links_key)
    if not isinstance(entry, dict) or catalog.apply_links(source, links).link != entry.get("link"):
        return [f"links.json's `{source.links_key}` entry is missing, or its links aren't `{catalog.MICROSOFT_LINK}` links."]
    try:
        release = catalog.resolve(source)
    except (OSError, LookupError) as e:
        return [f"The ISO link doesn't work any more: {getattr(e, 'reason', None) or e}"]
    print(f"ISO: {release.filename}\nSHA-256: {release.sha256}")
    found = []
    if not release.sha256:
        found.append("The checksum page no longer shows the EN-US ISO's SHA-256, so downloads can't be verified.")
    if m := re.search(r"\.(\d{6})-\d{4}\.", release.filename):
        built = datetime.datetime.strptime(m.group(1), "%y%m%d").date()
        age = (datetime.date.today() - built).days
        if age > MAX_AGE_DAYS:
            found.append(f"The ISO ({release.filename}) was built {built}, {age} days ago. "
                         "Microsoft has probably released a newer Windows version under a new link.")
    return found


def main() -> int:
    try:
        found = problems()
    except Exception as e:  # anything unexpected still deserves a look
        found = [f"The check itself failed: {e!r}"]
    if not found:
        print("Windows download link is fine.")
        return 0
    body = "\n".join(f"- {p}" for p in found)
    repo = os.environ.get("GITHUB_REPOSITORY", "ChamberZ1/ez-vm-spinup")
    edit_url = f"https://github.com/{repo}/edit/main/links.json"
    (ROOT / "issue.md").write_text(f"""The monthly check of the Windows download link found:

{body}

To fix it:
1. Open the [Windows 11 Enterprise Evaluation Center]({EVAL_CENTER}).
2. Under ISO downloads, copy the link for **64-bit edition, English (United States)**. It starts with `{catalog.MICROSOFT_LINK}`.
3. Copy the link to the page that lists the SHA-256 hashes of those ISOs (also on that page).
4. Put them in `link` and `hash_page` in [`links.json`]({edit_url}) on GitHub. Everyone's ezvm picks up the change on its next run.
5. Optionally update the same links in `ezvm/catalog.py`, which is the fallback when GitHub can't be reached.

Saving `links.json` reruns this check; close this issue once it passes.
""")
    print(body)
    return 1


if __name__ == "__main__":
    sys.exit(main())
