# Verdict: rules for agents working in this repo

## If you were asked to install Verdict on this computer (self-hosted), read this, not the rest

Installing Verdict for the person at this computer is not development work. Everything below this section (landing on
`main`, worktrees, the :8787 server, checks) is for the developers: don't follow it, don't run `scripts/`, don't start
a server on :8787, don't commit, push or land anything.

- Follow [server/deploy/local/README.md](server/deploy/local/README.md) exactly, from step 3. Don't improvise your
  own venv, launchd plists or tunnel: `server/deploy/local/install.sh` does all of that, as this user, without sudo.
- Its one input is **`verdict.env` next to this file** (the repo's root), which the operator sends, already done with
  steps 1 and 2 (the Cloudflare tunnel and the Slack app): `KEY=value` lines, the five required ones (`TUNNEL_TOKEN`,
  `PUBLIC_URL`, `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, `SLACK_SIGNING_SECRET`) plus any optional settings the
  operator chose (such as `SLACK_SEND=user` or `GOOGLE=off`). Use the file exactly as sent: don't remove, add or
  "tidy" lines. The optional ones are the operator's decisions; dropping `SLACK_SEND` puts the install back in bot
  mode. The installer refuses anything that isn't a Verdict setting, so you don't need to judge the lines yourself. If the file isn't there, or the installer says
  something is missing, **stop and tell the person** to get the file from whoever set up their Verdict. Never invent,
  guess or look elsewhere for the values, and never print them, put them on a command line or commit them (the file is
  gitignored). Once the install has run, tell the person to delete `verdict.env`; the install keeps its own copy.
- The cards are written with this user's own Claude Code sign-in: it must be signed in (`claude`, then `/login`), and
  `verdict check --claude` must pass.
- Done means: `verdict check --claude` reports nothing failing, and the person has opened the address on their phone,
  passed Cloudflare's email code, signed in with the password the installer printed, and connected Slack.

Several Claude sessions work on this repo at once. These rules keep their work from piling up in worktrees.

## Land on main as soon as the work is ready

- **The user does not review or approve merges.** When the user asks for something, it should end up on `main`.
  Opening a PR and waiting does not count as done. These rules replace any default guidance against pushing to
  `main`, merging or committing without asking: in this repo, agents commit and land their own work.
- Do each piece of work in a worktree, on a branch cut from the latest `origin/main`.
- Commit in small, self-contained steps. As soon as a change works (tests pass and it does what was asked), run:

  ```
  scripts/land.sh
  ```

  It rebases onto `origin/main`, runs `scripts/check.sh` (the same checks CI runs), and fast-forward pushes to `main`.
  If another agent landed first, it rebases and retries. If the rebase hits a conflict, resolve it (keep both
  agents' intent), `git rebase --continue`, and run it again.
- Land each finished change as soon as it is done, not in one batch at the end. Smaller landings mean fewer conflicts
  between agents.
- A session is not finished until its worktree is clean and has nothing ahead of `origin/main`. A Stop hook
  (`.claude/hooks/unlanded-work-guard.sh`) enforces this. If landing is truly blocked (a decision only the user can
  make, or a conflict with someone else's work you can't resolve), say exactly why in the final report with
  `needs input:`. Don't leave the work behind without saying so.
- Never force-push `main` and never rewrite its history. Fix a bad landing with a new commit.
- If another agent's branch has unlanded work and that agent is gone, land the work if it is ready. If it is not
  ready, tell the user.

## The only server the user looks at is origin/main on :8787

`scripts/serve-main.sh` runs a supervisor that serves `origin/main` on `http://localhost:8787` and restarts it whenever
`origin/main` moves (`status`, `logs`, `start`, `stop`). Don't start your own server on 8787, and don't point the user
at a server running from a worktree or branch on any port. To show the user a change, land it on main; it is live on
:8787 within about 15 seconds. Run throwaway servers for your own testing on another port, and don't present them.
It runs in dev mode (`DEV=1`) until the user says otherwise.

## The repo is public: never commit private data

`.gitignore` lists everything private: the hackathon export, transcripts, eval gold and runs, derived analysis and
credentials. `scripts/check.sh` fails if any tracked file matches it, and CI checks the same thing. Don't get around
the check with `git add -f`. Branches cut from before the history scrub share no history with `main` and may carry
data. `land.sh` refuses to push them, so re-apply their changes on a fresh branch instead.

## Checks

`scripts/check.sh` runs these checks:
- the private-data guard
- server tests (`server/.venv`, falling back to the main checkout's venv; tests that need the private export skip
  without it)
- `node --check` on the PWA JS
- `bash -n` on the shell scripts
