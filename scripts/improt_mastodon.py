
import json
import re
import requests

from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse
from bs4 import BeautifulSoup, NavigableString, Tag


# Configuration

INSTANCE = "https://mastodon.social"
USERNAME = "amintoorchi"
LIMIT = 40

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "content" / "blog"

session = requests.Session()
session.headers.update({
    "User-Agent": "AminBlogImporter/1.0"
})


# Mastodon API

def get_account():
    response = session.get(
        f"{INSTANCE}/api/v1/accounts/lookup",
        params={"acct": USERNAME},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def get_all_posts(account_id):
    posts = []
    max_id = None
    seen = set()

    while True:
        params = {
            "limit": LIMIT,
            "exclude_reblogs": True,
            "exclude_replies": False,
        }

        if max_id:
            params["max_id"] = max_id

        response = session.get(
            f"{INSTANCE}/api/v1/accounts/{account_id}/statuses",
            params=params,
            timeout=30,
        )
        response.raise_for_status()

        batch = response.json()

        if not batch:
            break

        new_posts = [
            post for post in batch
            if post["id"] not in seen
        ]

        if not new_posts:
            break

        posts.extend(new_posts)

        for post in new_posts:
            seen.add(post["id"])

        max_id = batch[-1]["id"]

        print(f"Fetched: {len(posts)} posts")

    return posts


# Content processing

def get_post_text(post):
    soup = BeautifulSoup(
        post.get("content", ""),
        "html.parser"
    )

    return re.sub(
        r"\s+",
        " ",
        soup.get_text(" ", strip=True)
    ).strip()


def get_post_title(post):
    text = get_post_text(post)

    if not text:
        return f"Mastodon post {post['id']}"

    preview = text[:10].strip()

    if len(text) > 10:
        preview += "..."

    return f"Mastodon post: {preview}"

def get_slug(post):
    title = get_post_title(post)

    slug = re.sub(
        r"[^\w]+",
        "-",
        title,
        flags=re.UNICODE
    )

    slug = slug.strip("-_").lower()

    return slug[:60].rstrip("-") or f"post-{post['id']}"


def inline_markdown(node):
    if isinstance(node, NavigableString):
        return str(node)

    if not isinstance(node, Tag):
        return ""

    if node.name == "br":
        return "\n"

    content = "".join(
        inline_markdown(child)
        for child in node.children
    )

    if node.name in ("strong", "b"):
        return f"**{content}**"

    if node.name in ("em", "i"):
        return f"*{content}*"

    if node.name == "code":
        return f"`{content}`"

    if node.name == "a":
        href = node.get("href", "")

        if href:
            return f"[{content}]({href})"

    return content


def html_to_markdown(html):
    soup = BeautifulSoup(html, "html.parser")
    output = []

    for node in soup.contents:
        if isinstance(node, NavigableString):
            text = str(node).strip()

            if text:
                output.append(text)

            continue

        if not isinstance(node, Tag):
            continue

        if node.name == "pre":
            code = node.get_text()
            output.append(f"```\n{code}\n```")
            continue

        content = inline_markdown(node).strip()

        if not content:
            continue

        if node.name == "p":
            output.append(content)

        elif node.name in ("h1", "h2", "h3", "h4"):
            level = int(node.name[1])
            output.append(f"{'#' * level} {content}")

        elif node.name == "blockquote":
            output.append(
                "\n".join(
                    f"> {line}"
                    for line in content.splitlines()
                )
            )

        elif node.name in ("ul", "ol"):
            items = []

            for index, item in enumerate(
                node.find_all("li", recursive=False),
                1
            ):
                prefix = (
                    f"{index}. "
                    if node.name == "ol"
                    else "- "
                )

                items.append(
                    prefix + inline_markdown(item).strip()
                )

            output.extend(items)

        else:
            output.append(content)

    return "\n\n".join(output).strip()


# Media

def download_media(attachment, bundle, index):
    url = attachment.get("url") or attachment.get("remote_url")

    if not url:
        return None

    try:
        response = session.get(url, timeout=60)
        response.raise_for_status()

        parsed = urlparse(url)
        ext = Path(parsed.path).suffix

        if not ext:
            ext = {
                "image": ".jpg",
                "video": ".mp4",
                "audio": ".mp3",
                "gifv": ".mp4",
            }.get(attachment.get("type"), ".bin")

        filename = f"media-{index:02d}{ext}"
        destination = bundle / filename

        destination.write_bytes(response.content)

        print(f"   Downloaded: {filename}")

        return filename

    except requests.RequestException as error:
        print(f"   ! Media failed: {url} ({error})")
        return None


# Hugo conversion

def convert(post):
    post_id = post["id"]
    url = post.get("url") or ""

    title = get_post_title(post)
    slug = get_slug(post)

    bundle = OUT / slug
    index_file = bundle / "index.md"

    # Check whether this post was already imported.
    if index_file.exists():
        existing = index_file.read_text(encoding="utf-8")

        if f"mastodon_id = {json.dumps(post_id)}" in existing:
            print(f"SKIP: {slug} already exists")
            return

        # Handle posts with identical titles.
        slug = f"{slug}-{post_id}"
        bundle = OUT / slug
        index_file = bundle / "index.md"

        if index_file.exists():
            print(f"SKIP: {slug} already exists")
            return

    bundle.mkdir(parents=True, exist_ok=True)

    print(f"\nImporting: {post_id}")

    created_at = datetime.fromisoformat(
        post["created_at"].replace("Z", "+00:00")
    )

    date = created_at.strftime("%Y-%m-%dT%H:%M:%SZ")

    content = html_to_markdown(
        post.get("content", "")
    )

    # Download attachments.
    media_markdown = []

    for index, attachment in enumerate(
        post.get("media_attachments", []),
        1
    ):
        local = download_media(
            attachment,
            bundle,
            index
        )

        if not local:
            continue

        description = (
            attachment.get("description") or ""
        )

        media_type = attachment.get("type")

        if media_type == "image":
            media_markdown.append(
                f"![{description}]({local})"
            )
        else:
            media_markdown.append(
                f"[{description or media_type}]({local})"
            )

    if media_markdown:
        content += "\n\n" + "\n\n".join(media_markdown)

    # Extract hashtags.
    tags = [
        tag["name"]
        for tag in post.get("tags", [])
    ]

    # Hugo TOML Front Matter.
    frontmatter = [
        "+++",
        f"title = {json.dumps(title, ensure_ascii=False)}",
        f"date = {date}",
        "draft = false",
        f"tags = {json.dumps(tags, ensure_ascii=False)}",
        f"mastodon_id = {json.dumps(post_id)}",
        f"mastodon_url = {json.dumps(url)}",
        f"mastodon_account = {json.dumps(USERNAME)}",
        "+++",
    ]

    markdown = "\n".join(frontmatter)
    markdown += "\n\n" + content

    if url:
        markdown += (
            "\n\n---\n"
            f"*Originally published on [Mastodon]({url}).*\n"
        )

    index_file.write_text(
        markdown,
        encoding="utf-8"
    )

    print(f"   Created: {index_file}")
    print(f"   Content: {len(content)} characters")


# Main

def main():
    OUT.mkdir(parents=True, exist_ok=True)

    print("Connecting to Mastodon...")

    account = get_account()

    print(f"Account: {account['acct']}")
    print(f"ID: {account['id']}")

    posts = get_all_posts(account["id"])

    print(f"\nTotal posts: {len(posts)}")

    # Import oldest posts first.
    for post in reversed(posts):
        try:
            convert(post)

        except Exception as error:
            print(f"FAILED: {post['id']}: {error}")

    print("\nImport finished!")


if __name__ == "__main__":
    main()
