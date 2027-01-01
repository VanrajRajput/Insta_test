#!/usr/bin/env python3
"""Free Instagram auto-poster. Uses only the Python standard library.

  python publish.py validate   check every post folder (no internet, no token)
  python publish.py check      test the token and show the account
  python publish.py run        publish approved posts that are due
  python publish.py stats      numbers for your latest posts
  python publish.py comments   answer new comments that match comments.json
  python publish.py preview    show what "comments" would do, without sending
  python publish.py refresh    print a new 60-day token

Each post is a folder inside posts/ that holds post.json and its media files.
"""
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.environ.get("AUTOPOST_ROOT", Path(__file__).resolve().parent))
POSTS = ROOT / "posts"
# "unified" is Meta's current login for new apps. "instagram" is the older one.
LOGIN = os.environ.get("IG_LOGIN", "unified")
USERNAME = os.environ.get("IG_USERNAME", "").lstrip("@").lower()
HOST = os.environ.get("IG_HOST") or (
    "https://graph.facebook.com" if LOGIN == "unified" else "https://graph.instagram.com")
VERSION = os.environ.get("IG_VERSION", "v26.0")
TOKEN = os.environ.get("IG_TOKEN", "").strip()
TIMEZONE = ZoneInfo(os.environ.get("POST_TIMEZONE", "Asia/Kolkata"))
MAX_LATE = timedelta(hours=float(os.environ.get("MAX_LATE_HOURS", "12")))
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "30"))
POLL_TRIES = 20
USE_GIT = os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("USE_GIT") == "1"

VIDEO = {".mp4", ".mov"}
IMAGE = {".jpg", ".jpeg"}
TYPES = {"reel", "trial_reel", "image", "carousel", "story"}
MB = 1024 * 1024


# Comment automation
RULES_FILE = ROOT / "comments.json"
STATE_FILE = ROOT / "comments-state.json"
AUTO_LABEL = "(automatic reply)"   # people should know a bot wrote this
MAX_PER_RUN = 40
RATE_LIMIT_CODES = {4, 17, 32, 613}


class PostError(Exception):
    """Instagram or a check said no. Nothing was published."""

    def __init__(self, message, code=0, subcode=0):
        super().__init__(message)
        self.code, self.subcode = code, subcode


class UnknownResult(Exception):
    """The connection broke, so we cannot tell what Instagram did."""


# ---------- Instagram API ----------

def clean(text):
    return str(text).replace(TOKEN, "[token]") if TOKEN else str(text)


def api(method, path, versioned=True, body=None, **params):
    if not TOKEN:
        raise PostError("IG_TOKEN is not set")
    params["access_token"] = TOKEN
    data = urllib.parse.urlencode(params)
    url = f"{HOST}/{VERSION}/{path}" if versioned else f"{HOST}/{path}"
    if body is not None:
        request = urllib.request.Request(url, data=json.dumps(body).encode(), method=method, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"})
    elif method == "GET":
        request = urllib.request.Request(f"{url}?{data}")
    else:
        request = urllib.request.Request(url, data=data.encode(), method=method)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        answer, detail = error.read().decode(errors="replace"), {}
        try:
            detail = json.loads(answer)["error"]
            message = detail.get("error_user_msg") or detail.get("message") or answer
        except (ValueError, KeyError, TypeError):
            message = answer[:300]
        message = clean(f"Instagram error {error.code}: {message}")
        if error.code >= 500:
            raise UnknownResult(message) from None
        raise PostError(message, detail.get("code", 0), detail.get("error_subcode", 0)) from None
    except (OSError, ValueError) as error:
        raise UnknownResult(clean(f"Connection problem: {error}")) from None


# ---------- Reading and checking posts ----------

def load(folder):
    try:
        return json.loads((folder / "post.json").read_text(encoding="utf-8"))
    except ValueError as error:
        raise PostError(f"post.json is not valid JSON: {error}") from None


def due_time(post):
    text = post.get("publish_at")
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TIMEZONE)
    except (TypeError, ValueError):
        raise PostError('publish_at must look like "2027-01-05 19:00"') from None


def media_file(folder, name):
    path = (folder / str(name)).resolve()
    if folder.resolve() not in path.parents or not path.is_file():
        raise PostError(f"file not found in the post folder: {name}")
    return path


def validate(folder, post):
    kind = post.get("type")
    if kind not in TYPES:
        raise PostError(f"type must be one of: {', '.join(sorted(TYPES))}")
    if not isinstance(post.get("approved", False), bool):
        raise PostError("approved must be true or false, without quotes")
    due_time(post)

    names = post.get("media")
    if not isinstance(names, list) or not names:
        raise PostError("media must be a list with at least one file name")
    if kind == "carousel":
        if not 2 <= len(names) <= 10:
            raise PostError("a carousel needs 2 to 10 files")
    elif len(names) != 1:
        raise PostError(f"{kind} needs exactly one file")

    for name in names:
        path = media_file(folder, name)
        suffix, size = path.suffix.lower(), path.stat().st_size
        if kind in ("reel", "trial_reel") and suffix not in VIDEO:
            raise PostError("a reel must be an .mp4 or .mov file")
        if kind == "image" and suffix not in IMAGE:
            raise PostError("Instagram's API accepts only JPEG images")
        if suffix not in VIDEO | IMAGE:
            raise PostError(f"use .mp4, .mov or .jpg files, not {suffix or name}")
        if suffix in IMAGE and size > 8 * MB:
            raise PostError(f"{name} is over Instagram's 8 MB image limit")
        if suffix in VIDEO and size > 100 * MB:
            raise PostError(f"{name} is over GitHub's 100 MB file limit")

    if post.get("cover"):
        if kind not in ("reel", "trial_reel"):
            raise PostError("cover works only with reels")
        if media_file(folder, post["cover"]).suffix.lower() not in IMAGE:
            raise PostError("cover must be a JPEG")

    caption = post.get("caption", "")
    if len(caption) > 2200:
        raise PostError("caption is over 2200 characters")
    if len(re.findall(r"#\w+", caption)) > 30:
        raise PostError("caption has more than 30 hashtags")
    if post.get("graduation", "MANUAL") not in ("MANUAL", "SS_PERFORMANCE"):
        raise PostError("graduation must be MANUAL or SS_PERFORMANCE")


# ---------- Public links to the media ----------

def public_url(path):
    """Instagram downloads the file itself, so it needs a public link."""
    relative = urllib.parse.quote(path.relative_to(ROOT.resolve()).as_posix())
    if os.environ.get("MEDIA_BASE_URL"):
        bases = [os.environ["MEDIA_BASE_URL"].rstrip("/")]
    else:
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        if "/" not in repo:
            raise PostError("set MEDIA_BASE_URL, or run this on GitHub")
        owner, name = repo.split("/", 1)
        branch = os.environ.get("GITHUB_REF_NAME", "main")
        bases = [f"https://{owner.lower()}.github.io/{name}",
                 f"https://raw.githubusercontent.com/{repo}/{branch}"]
    for base in bases:
        url = f"{base}/{relative}"
        try:
            request = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(request, timeout=30) as response:
                if int(response.headers.get("Content-Length") or 0) == path.stat().st_size:
                    return url
        except (OSError, ValueError):
            pass
    raise PostError(f"no public link works for {path.name}. Is the repo public and GitHub Pages on?")


# ---------- Publishing ----------

def wait_until_ready(container):
    for _ in range(POLL_TRIES):
        status = api("GET", container, fields="status_code,status")
        code = status.get("status_code")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise PostError(f"Instagram could not process the media: {status.get('status', code)}")
        time.sleep(POLL_SECONDS)
    raise PostError("Instagram took too long to process the media")


def media_param(path):
    return "video_url" if path.suffix.lower() in VIDEO else "image_url"


def create_container(user_id, folder, post):
    kind, caption = post["type"], post.get("caption", "")
    files = [media_file(folder, name) for name in post["media"]]
    create = lambda **params: api("POST", f"{user_id}/media", **params)["id"]

    if kind == "carousel":
        children = []
        for path in files:
            extra = {"media_type": "VIDEO"} if path.suffix.lower() in VIDEO else {}
            children.append(create(is_carousel_item="true",
                                   **{media_param(path): public_url(path)}, **extra))
        for child in children:
            wait_until_ready(child)
        container = create(media_type="CAROUSEL", children=",".join(children), caption=caption)
    else:
        params = {media_param(files[0]): public_url(files[0])}
        if kind == "story":
            params["media_type"] = "STORIES"
        else:
            params["caption"] = caption
        if kind in ("reel", "trial_reel"):
            params["media_type"] = "REELS"
            if post.get("cover"):
                params["cover_url"] = public_url(media_file(folder, post["cover"]))
        if kind == "reel":
            params["share_to_feed"] = "true" if post.get("share_to_feed", True) else "false"
        if kind == "trial_reel":
            strategy = post.get("graduation", "MANUAL")
            params["trial_params"] = json.dumps({"graduation_strategy": strategy})
        container = create(**params)
    wait_until_ready(container)
    return container


def git(*args):
    subprocess.run(["git", *args], cwd=ROOT, check=True)


def push(path, message):
    if USE_GIT:
        git("add", str(path))
        if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode:
            git("commit", "-q", "-m", message)
        git("pull", "-q", "--rebase", "--autostash")
        git("push", "-q")


def save(folder, status, **details):
    """Write result.json and push it, so a later run never repeats the post."""
    result = {"status": status, "time": datetime.now(TIMEZONE).isoformat(timespec="seconds"), **details}
    path = folder / "result.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    push(path, f"{folder.name}: {status}")


def publish(user_id, folder, post):
    """Return True if the post went live."""
    try:
        container = create_container(user_id, folder, post)
    except (PostError, UnknownResult) as error:
        save(folder, "failed", error=str(error))
        print(f"FAILED   {folder.name}: {error}")
        return False

    # Saved BEFORE publishing. If anything breaks after this line, the next run
    # sees result.json and leaves the post alone instead of posting it twice.
    save(folder, "publishing", note="If this stays here, check Instagram before you retry.")
    try:
        media_id = api("POST", f"{user_id}/media_publish", creation_id=container)["id"]
    except PostError as error:
        save(folder, "failed", error=str(error))
        print(f"FAILED   {folder.name}: {error}")
        return False
    except UnknownResult as error:
        save(folder, "unknown", error=str(error),
             note="It may be live. Check Instagram before you retry.")
        print(f"UNKNOWN  {folder.name}: {error}")
        return False

    try:
        link = api("GET", media_id, fields="permalink").get("permalink", "")
    except (PostError, UnknownResult):
        link = ""
    save(folder, "posted", media_id=media_id, link=link)
    print(f"POSTED   {folder.name} {link}")
    return True


def folders():
    return sorted(path.parent for path in POSTS.glob("*/post.json"))


# ---------- Comment automation ----------

def words(text):
    """Lower-case words. Keeps vowel signs, so Gujarati and Hindi keywords work."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in text).split()


def matches(text, keyword):
    have, want = words(text), words(keyword)
    return any(have[i:i + len(want)] == want for i in range(len(have) - len(want) + 1))


def labelled(text):
    return f"{text} {AUTO_LABEL}"


def as_list(value):
    return [value] if isinstance(value, str) else list(value or [])


def load_rules():
    if not RULES_FILE.exists():
        return None
    try:
        config = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    except ValueError as error:
        raise PostError(f"comments.json is not valid JSON: {error}") from None
    for number, rule in enumerate(config.get("rules", []), 1):
        name = f"comments.json, rule {number}"
        if not as_list(rule.get("keywords")) or not all(words(k) for k in as_list(rule["keywords"])):
            raise PostError(f"{name}: add at least one keyword")
        if not rule.get("dm") and not rule.get("reply"):
            raise PostError(f"{name}: add a reply, a dm, or both")
        if rule.get("dm") and len(labelled(rule["dm"]).encode()) > 1000:
            raise PostError(f"{name}: dm is too long (limit 1000 bytes)")
        for text in as_list(rule.get("reply")) + as_list(rule.get("reply_if_dm_fails")):
            if len(labelled(text)) > 300:
                raise PostError(f"{name}: a public reply is too long (limit 300 characters)")
    return config


def secret_id(comment_id):
    """The repository is public, so only a hash of each comment ID is stored."""
    return hashlib.sha256(str(comment_id).encode()).hexdigest()[:20]


def read_state():
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {"handled": {}}


def write_state(state, message):
    old = (datetime.now(TIMEZONE) - timedelta(days=10)).strftime("%Y-%m-%d")
    state["handled"] = {k: day for k, day in state["handled"].items() if day >= old}
    STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    push(STATE_FILE, message)


def fetch_comments(media_id):
    found, after = [], None
    for _ in range(4):   # up to 200 comments for each post
        extra = {"after": after} if after else {}
        page = api("GET", f"{media_id}/comments", fields="id,text,timestamp,username", limit=50, **extra)
        found += page.get("data", [])
        after = page.get("paging", {}).get("cursors", {}).get("after")
        if not after or not page.get("data"):
            break
    return found


def find_matches(config, state, me):
    """Return (number of comments read, [(comment, rule)]), one per person, post and rule."""
    listing = api("GET", f"{me['user_id']}/media", limit=10, fields="id,comments_count")["data"]
    recent = {item["id"]: item.get("comments_count", 1) for item in listing}
    folder_ids = {}
    for path in POSTS.glob("*/result.json"):
        folder_ids[path.parent.name] = json.loads(path.read_text(encoding="utf-8")).get("media_id")
    oldest = datetime.now(TIMEZONE) - timedelta(hours=min(float(config.get("max_age_hours", 24)), 160))

    read, todo = 0, []
    wanted = {folder_ids.get(name) for rule in config["rules"] if rule.get("posts", "all") != "all"
              for name in as_list(rule["posts"])} - {None}
    use_recent = any(rule.get("posts", "all") == "all" for rule in config["rules"])
    for media_id in dict.fromkeys([*(recent if use_recent else []), *wanted]):
        if recent.get(media_id, 1) == 0:
            continue
        comments = [c for c in fetch_comments(media_id) if c.get("username") != me["username"]]
        read += len(comments)
        answered = set()
        comments.sort(key=lambda c: (secret_id(c["id"]) not in state["handled"], c["timestamp"]))
        for comment in comments:
            for index, rule in enumerate(config["rules"]):
                posts = rule.get("posts", "all")
                if posts != "all" and media_id not in [folder_ids.get(n) for n in as_list(posts)]:
                    continue
                if not any(matches(comment.get("text"), k) for k in as_list(rule["keywords"])):
                    continue
                person = (comment.get("username") or comment["id"], index)
                is_old = datetime.strptime(comment["timestamp"], "%Y-%m-%dT%H:%M:%S%z") < oldest
                if secret_id(comment["id"]) not in state["handled"] and person not in answered and not is_old:
                    todo.append((comment, rule))
                answered.add(person)
                break
    return read, todo


def answer(user_id, comment, rule):
    """DM first. The public "check your DM" goes out only if the DM really went."""
    replies, sent_dm = as_list(rule.get("reply")), False
    if rule.get("dm"):
        try:
            api("POST", f"{user_id}/messages", body={"recipient": {"comment_id": comment["id"]},
                                                     "message": {"text": labelled(rule["dm"])}})
            sent_dm = True
        except PostError as error:
            blocked = error.code in (3, 190) or 200 <= error.code < 300 or (
                error.code == 10 and error.subcode != 2534022)
            if blocked or error.code in RATE_LIMIT_CODES:
                raise
            replies = as_list(rule.get("reply_if_dm_fails"))
    if replies:
        api("POST", f"{comment['id']}/replies", message=labelled(random.choice(replies)))
    return sent_dm, bool(replies)


def cmd_comments(preview=False):
    config = load_rules()
    if not config or not config.get("rules") or not (config.get("enabled") is True or preview):
        print("Comment automation is off.")
        return 0
    state = read_state()
    if state.get("paused") and not preview:
        print(f"Paused: {state['paused']}\nFix it, then delete comments-state.json.")
        return 0
    me = account()
    read, todo = find_matches(config, state, me)
    print(f"Read {read} comments. {len(todo)} need an answer.")
    if preview:
        for comment, rule in todo:
            if not USE_GIT:   # GitHub logs are public, so no names there
                print(f"  @{comment.get('username')}: {comment.get('text', '')[:60]}  ->  "
                      + " + ".join(k for k in ("dm", "reply") if rule.get(k)))
        return 0
    todo = todo[:MAX_PER_RUN]
    if not todo:
        return 0

    # Saved BEFORE sending, so nobody is ever answered twice.
    today = datetime.now(TIMEZONE).strftime("%Y-%m-%d")
    state["handled"].update({secret_id(comment["id"]): today for comment, _ in todo})
    write_state(state, f"comments: answering {len(todo)}")
    dms = public = failed = 0
    for position, (comment, rule) in enumerate(todo):
        try:
            sent_dm, sent_reply = answer(me["user_id"], comment, rule)
            dms, public = dms + sent_dm, public + sent_reply
            time.sleep(float(os.environ.get("REPLY_GAP_SECONDS", "3")))
        except PostError as error:
            if error.code in RATE_LIMIT_CODES or error.code in (3, 10, 190) or 200 <= error.code < 300:
                for waiting, _ in todo[position:]:   # not answered: keep them for later
                    state["handled"].pop(secret_id(waiting["id"]), None)
                if error.code not in RATE_LIMIT_CODES:
                    state["paused"] = str(error)
                write_state(state, "comments: stopped early")
                print(f"Stopped after {dms} DMs and {public} public replies: {error}")
                return 0 if error.code in RATE_LIMIT_CODES else 1
            failed += 1
        except UnknownResult:
            failed += 1
    print(f"Sent {dms} DMs and {public} public replies. {failed} failed.")
    return 0


# ---------- Commands ----------

def cmd_validate():
    bad = 0
    for folder in folders():
        try:
            post = load(folder)
            validate(folder, post)
            state = "done" if (folder / "result.json").exists() else (
                "approved" if post.get("approved") else "waiting for your approval")
            print(f"OK       {folder.name}: {post['type']}, {post.get('publish_at') or 'as soon as approved'}, {state}")
        except PostError as error:
            bad += 1
            print(f"PROBLEM  {folder.name}: {error}")
    try:
        config = load_rules()
        if config:
            print(f"OK       comments.json: {len(config.get('rules', []))} rules, "
                  + ("on" if config.get("enabled") is True else "off"))
    except PostError as error:
        bad += 1
        print(f"PROBLEM  {error}")
    return 1 if bad else 0


def account():
    """Find the connected account. Stops if it is not the one named in IG_USERNAME."""
    if LOGIN == "unified":
        found = api("GET", "me/assigned_instagram_accounts", fields="id,username").get("data", [])
        names = ", ".join("@" + item["username"] for item in found) or "none"
        found = [item for item in found if USERNAME in ("", item["username"].lower())]
        if len(found) != 1:
            raise PostError(f"need exactly one account (IG_USERNAME={USERNAME or 'not set'}), token has: {names}")
        me = api("GET", found[0]["id"], fields="username,followers_count")
        return {**me, "user_id": found[0]["id"]}
    me = api("GET", "me", fields="user_id,username,account_type,followers_count")
    if USERNAME and me["username"].lower() != USERNAME:
        raise PostError(f"the token belongs to @{me['username']}, not @{USERNAME}")
    return me


def cmd_check():
    me = account()
    followers = me.get("followers_count", 0)
    print(f"Connected to @{me['username']}, {followers} followers")
    print("Trial reels: " + ("follower count is enough" if followers >= 200 else "needs 200 followers"))
    return 0


def cmd_run():
    now, ready, problems = datetime.now(TIMEZONE), [], 0
    for folder in folders():
        if (folder / "result.json").exists():
            continue
        try:
            post = load(folder)
        except PostError as error:
            print(f"PROBLEM  {folder.name}: {error}")
            continue
        if post.get("approved") is not True:
            continue
        # Problems are saved too, so GitHub emails you once and not every 15 minutes.
        try:
            validate(folder, post)
            due = due_time(post)
        except PostError as error:
            problems += 1
            save(folder, "failed", error=str(error))
            print(f"PROBLEM  {folder.name}: {error}")
            continue
        if due and due > now:
            continue
        if due and now - due > MAX_LATE:
            problems += 1
            save(folder, "missed", note="Too late. Set a new publish_at and delete this file.")
            print(f"MISSED   {folder.name}: too late to publish. Set a new publish_at.")
            continue
        ready.append((due or now, folder, post))

    if ready:
        user_id = account()["user_id"]
        for _, folder, post in sorted(ready, key=lambda item: item[0]):
            problems += not publish(user_id, folder, post)
    elif not problems:
        print("Nothing is due.")
    return 1 if problems else 0


def cmd_stats():
    user_id = account()["user_id"]
    listing = api("GET", f"{user_id}/media", limit=10,
                  fields="id,caption,media_product_type,permalink,timestamp")
    for item in listing.get("data", []):
        metrics = "views,reach,likes,comments,saved,shares"
        if item.get("media_product_type") == "REELS":
            metrics += ",ig_reels_avg_watch_time"
        title = (item.get("caption") or "(no caption)").splitlines()[0][:50]
        print(f"\n{item['timestamp'][:10]}  {title}\n  {item['permalink']}")
        try:
            rows = api("GET", f"{item['id']}/insights", metric=metrics)["data"]
            values = {row["name"]: row["values"][0]["value"] for row in rows}
            if "ig_reels_avg_watch_time" in values:
                values["avg_watch_seconds"] = round(values.pop("ig_reels_avg_watch_time") / 1000, 1)
            print("  " + ", ".join(f"{name}: {value}" for name, value in values.items()))
        except PostError as error:
            print(f"  no numbers: {error}")
    return 0


def cmd_refresh():
    if LOGIN == "unified":
        raise PostError("refresh works only with IG_LOGIN=instagram. Generate a new token in the Meta app.")
    print(api("GET", "refresh_access_token", versioned=False,
              grant_type="ig_refresh_token")["access_token"], end="")
    return 0


if __name__ == "__main__":
    commands = {"validate": cmd_validate, "check": cmd_check, "run": cmd_run,
                "stats": cmd_stats, "refresh": cmd_refresh, "comments": cmd_comments,
                "preview": lambda: cmd_comments(preview=True)}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    try:
        sys.exit(commands[sys.argv[1]]())
    except (PostError, UnknownResult) as error:
        sys.exit(f"ERROR: {error}")
