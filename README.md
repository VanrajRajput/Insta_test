# Instagram auto-poster

Publishes reels, trial reels, images, carousels and stories to your own Instagram account on a schedule, and answers comments that contain your keywords. It runs on GitHub, so your computer can be off. It uses Instagram's official API and needs no paid tool.

**How it works:** each post is a folder in `posts/`. GitHub checks every 15 minutes and publishes posts that are approved and due.

## Setup

### 1. Instagram account
Switch to a professional account (Creator or Business) in Instagram settings. Trial reels also need a public account with at least 200 followers.

### 2. Get a token from Meta
1. Go to developers.facebook.com, create an app of type **Business**, and add the **Instagram** product.
2. Open **Instagram > API setup with Instagram login** in the left menu.
3. Make sure the app has the permissions `instagram_business_basic` and `instagram_business_content_publish`. For comment replies and DMs, also add `instagram_business_manage_comments` and `instagram_business_manage_messages`. For `stats`, add `instagram_business_manage_insights`.
4. Add your Instagram account, click **Generate token**, and log in.
5. Copy the token. Treat it like a password: never put it in a file or a chat.

App Review is not needed to publish to your own account. Comment DMs may need it: see "Answer comments".

### 3. Put this project on GitHub
1. Create a new **public** repository and push these files to it.
2. **Settings > Secrets and variables > Actions > New repository secret**: name `IG_TOKEN`, value = your token.
3. **Settings > Pages**: deploy from branch `main`, folder `/ (root)`. Instagram downloads your media from this link.

The repository must be public because Instagram downloads the files itself. **Anyone who finds the repository can see upcoming posts.** Your token stays hidden in Secrets.

### 4. Test
**Actions > Publish posts and answer comments > Run workflow**, choose `check`. The log should show your username.

### 5. Keep the token alive
The token stops working after 60 days. Choose one:
- **By hand:** generate a new token in the Meta app and replace `IG_TOKEN`.
- **Automatic:** create a fine-grained GitHub token for this repository with **Secrets: read and write**, and save it as the secret `GH_PAT`. The token is then renewed on the 1st of each month.

## Add a post

Create a folder such as `posts/2027-01-05-hook-test/` with your media and a `post.json`:

```json
{
  "type": "trial_reel",
  "publish_at": "2027-01-05 19:00",
  "caption": "Your caption #ai",
  "media": ["video.mp4"],
  "graduation": "MANUAL",
  "approved": false
}
```

| Field | Values |
|---|---|
| `type` | `reel`, `trial_reel`, `image`, `carousel`, `story` |
| `publish_at` | India time, `YYYY-MM-DD HH:MM`. Leave it out to publish at the next check |
| `media` | One file, or 2 to 10 for a carousel. Videos `.mp4`/`.mov`, images `.jpg` only |
| `cover` | Optional JPEG cover for reels |
| `share_to_feed` | `true` or `false`, for normal reels |
| `graduation` | Trial reels: `MANUAL` (you decide in the app) or `SS_PERFORMANCE` (Instagram shares it with followers if it does well) |
| `approved` | Nothing is published until this is `true` |

## After publishing

A `result.json` appears in the folder:

| Status | Meaning |
|---|---|
| `posted` | Live, with the link |
| `failed` | Not published. Fix the error, delete `result.json`, and it tries again |
| `missed` | More than 12 hours late, so it was skipped. Set a new `publish_at` and delete `result.json` |
| `publishing` or `unknown` | The connection broke. Check Instagram first, then delete `result.json` only if it is not live |

## Answer comments

Someone comments "guide", and they get your link in a DM plus a public reply. Edit `comments.json`:

```json
{
  "enabled": false,
  "max_age_hours": 24,
  "rules": [
    {
      "keywords": ["guide", "ગાઇડ"],
      "posts": "all",
      "dm": "Hi! Here is the guide: https://example.com/guide",
      "reply": ["Sent! Check your DMs.", "Just sent it to you."],
      "reply_if_dm_fails": "I could not DM you. The link is in my bio."
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `enabled` | Nothing is sent until this is `true` |
| `max_age_hours` | Older comments are ignored, so old posts do not get a burst of replies |
| `keywords` | Whole words, any letter case, any language |
| `posts` | `"all"` for your latest 10 posts, or a list of folder names from `posts/` |
| `dm` | The private message. Leave it out for public replies only |
| `reply` | One or more public replies. One is picked at random |
| `reply_if_dm_fails` | Optional public reply when the DM cannot be delivered |

**Test in this order**
1. Comment your keyword on one of your posts from a second Instagram account.
2. Run the workflow with `preview`. It should say that 1 comment needs an answer. It sends nothing.
3. Set `enabled` to `true` and run the workflow with `run`.

**If it reads 0 comments or the DM is refused:** Meta limits new apps. Its messaging guide says that an app with Standard Access can only reach people who have a role on that app. First switch the app to Live mode. If DMs to the public are still refused, ask for Advanced Access to the messages permission (this needs App Review and Business Verification). Until then, remove `dm` and use public replies.

**Good to know**
- Every reply and DM ends with "(automatic reply)", so people know that a bot wrote it.
- Each person gets one answer per post and rule, even if they comment many times.
- Instagram allows one DM for each comment, within 7 days. You can write more only after the person answers.
- If Meta blocks the app, the automation pauses itself. Fix the problem, then delete `comments-state.json`.
- No names or comment text are saved in the repository.

## On your computer

```bash
python publish.py validate      # check your posts, no token needed
export IG_TOKEN=...             # PowerShell: $env:IG_TOKEN="..."
python publish.py stats         # views, reach, saves, watch time
python publish.py preview       # comments that would get an answer
```

On Windows, run `pip install tzdata` once.

## Limits
- GitHub's timer is not exact. Posts and comment replies can go out some minutes late.
- GitHub's free service is meant for software projects. Keep use light: a few posts a day, not bulk posting.
- GitHub accepts files up to 100 MB.
- The API cannot add filters or poll, link and location stickers. Add those in the app.
