# auto-instagram

Open a separate Chrome window, sign in to your own Instagram account, and use Instagram's web composer to prepare or publish feed posts, carousels, and Reels. You can use a personal account. This uses the installed Google Chrome with Playwright. Instagram may require you to verify the session again or may limit browser automation.

## Set up on Windows

Install Google Chrome, Python 3.11 or later, and [uv](https://docs.astral.sh/uv/getting-started/installation/). In the checkout, run:

```powershell
uv sync
uv run auto-ig init --account personal
```

Set the actual Instagram username in `config/personal.yaml`. Then run:

```powershell
uv run auto-ig login --account personal
uv run auto-ig doctor --account personal
```

Sign in and complete any security prompt in the Chrome window. The CLI waits without refreshing the sign-in page and verifies the account before saving its session. Saved sessions live in the ignored `sessions/` directory. Keep that directory local and private because it contains browser credentials.

## Prepare or publish a Reel

Put the video at `content/my-reel/media/video.mp4` and add `content/my-reel/post.yaml`:

```yaml
type: reel
caption: |
  My caption
  #MyProject
media:
  - media/video.mp4
```

Run a dry run to open the actual upload and caption screens in Chrome. It stops before pressing Share.

```powershell
uv run auto-ig publish content/my-reel --account personal --dry-run
```

Once ready to post, run the same command without `--dry-run`. A successful upload is recorded in `uv run auto-ig list --account personal`. The CLI may confirm that Instagram shared the Reel even if the page provides no link.

## Scheduling and recovery

Add `schedule: 2026-12-01T18:00:00+05:30` to a descriptor, then run `uv run auto-ig queue --account personal` periodically. Windows Task Scheduler can run the command with this checkout as its working directory and the same Windows user that signed in. The scanner picks up only descriptors with an explicit schedule. Finish a queued or paused post immediately with the explicit `publish` command after resolving any sign-in prompt.

If Share was interrupted, check the Instagram profile and run one of the following before trying the same post again. Use the job number shown by `list`.

```powershell
uv run auto-ig resolve 7 --posted --account personal
uv run auto-ig resolve 7 --not-posted --account personal
```

The composer currently uses English controls. If Instagram changes the flow, a dry run reports where it stopped. Browser updates may temporarily break the composer. The original project is [xtea/auto-instagram](https://github.com/xtea/auto-instagram), licensed MIT.
