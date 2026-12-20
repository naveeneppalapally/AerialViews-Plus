# Weekly upstream review

This is a separate, report-only monitor for [theothernt/AerialViews](https://github.com/theothernt/AerialViews),
not an update bot. The draft adds **no cron**. It does not modify, share a checkpoint with, or
depend on the existing 09:00 IST Automation Health Report, either heartbeat, PR #15, or the Vivo.
Renovate still tracks dependencies separately. Nothing here merges, cherry-picks, patches code,
starts YouTube extraction, opens an issue, or sends email or pings.

## What the report can verify

- Use the fixed public upstream repository ID `247770158` and default branch `master`. Compare
  the last successfully reported upstream SHA with a pinned current SHA. Verify fast-forward
  ancestry, commit totals, every expected page, unique IDs, and presence of the target SHA.
  Ignore response redirects and links; fail if the pinned identity or branch changes.
  Do not check out or execute upstream code.
- Validate the first page's net changed paths, including both names of renames. A count at
  GitHub's 300-file limit is ambiguous and fails closed. Compare names with the trusted fork
  checkout; a matching path does **not** prove a conflict. Range totals can omit intermediate
  edits later reverted. For each single-parent commit, also report changed paths (three examples;
  the verified commit link shows the rest), independently derived from Git's tree objects.
  [GitHub compare API and limits](https://docs.github.com/en/rest/commits/commits#compare-two-commits).
- Fetch only commit/tree metadata for the pinned upstream tip into a fresh bare Git repo.
  No upstream checkout, hook, text converter, or executable is used; the Git child receives no
  token or inherited credential configuration. Compare exact paths, object IDs, modes, and
  deletions against the fork's current tree. Identical resulting files can establish that the
  *file result* is present after a rebase, cherry-pick or squash; not that behavior is compatible.
  Compare the last 128 reachable fork commits for identical SHAs or exact single-parent tree
  edits (before and after). If a backport was later reverted, show its historical match **and**
  that current files differ. An adapted change on a different file base, an older historical
  match or a merge can remain **review**, never “definitely missing.” A data-fetch failure is
  incomplete: no report is committed and the cursor does not advance.
- Separately label sanitized subjects and shared-path risks as heuristics. Use those labels to
  triage bugs, security, playback/Media3, TV compatibility, performance/memory, UI/settings,
  dependencies, new features and docs. Check curated playback, NewPipeExtractor, Projectivy,
  catalog, Firebase, the fork update checker, release/signing, and automation before adopting changes. The
  report does not establish semantic compatibility. Only inert display text and links built
  from verified SHAs are shown, not raw patches, user metadata, or credentials.

## Example (real read-only preview, 17 December 2026 UTC)

[Upstream range 6f5276be → d9909d4e](https://github.com/theothernt/AerialViews/compare/6f5276be297b6283c0e4f59deeece75ec1a61c86...d9909d4e1cab2e7cc2ee96120d9836eb2acaba44):
**8 commits, 35 net changed files, 28 changed/renamed path names present in the fork.**

- **Review first:** [UI crash fix](https://github.com/theothernt/AerialViews/commit/b6db250aa5fed9baec02583fc5e63a54db5a5744)
  and [video fix behind a toggle](https://github.com/theothernt/AerialViews/commit/6df68cea6683f52e5bc165b1d4a8c93fdb3efca5).
  The range touched shared player/screensaver paths, so check trimmed YouTube playback and
  Projectivy regressions before adapting anything.
- **Consider separately:** [preference reset](https://github.com/theothernt/AerialViews/commit/dfb4c65bc5403c1f7893b260f7b7d4374c46875d)
  and [benchmark/profile refresh](https://github.com/theothernt/AerialViews/commit/fb8dec2db33c875078f000c25454d164da9e299d).
  Settings migration and real device performance need fork-specific evidence.
- **Defer:** [upstream version bump](https://github.com/theothernt/AerialViews/commit/63307885fdb78296ff427d9c59724d6e1702889e).
  Shared Gradle changes are a review cue, not evidence that NewPipe or Firebase changed.

A follow-up comparison on 20 December verified [13 commits and 55 net changed files](https://github.com/theothernt/AerialViews/compare/6f5276be297b6283c0e4f59deeece75ec1a61c86...d1eae7ef36fd78c70acb2ee9dcc693983953ea22);
38 changed path names were shared with the fork. None of the 13 commit results exactly matched.
Inspect the [platform crash guard](https://github.com/theothernt/AerialViews/commit/d1eae7ef36fd78c70acb2ee9dcc693983953ea22)
before considering the Gradle/library updates. An exact mismatch does not exclude a manual backport.
The cloud's anonymous API quota was exhausted; verified GitHub comparison data and actual Git
trees were fed to the same report logic locally. This was not a hosted workflow run. No issue
was posted and no durable state changed.

## Checkpoint safety and cost

The manual preview takes a full upstream baseline SHA and writes a job summary; it never
accesses the state environment. Once approved, the scheduled job reuses the existing
checksummed GitHub Contents compare-and-swap transport with a distinct file,
`upstream-comparison.json`. Use a separate owner-controlled **private** state repository, with
no workflows, so its token cannot write to either public main or the daily incident ledger.
No repository, token, environment, or variable was created for this draft.

The weekly job generates complete Markdown and stages its digest, run ID, and previous blob
SHA. It writes the summary, then uploads **only** the sanitized Markdown when there are
changes. The final step requires a successful upload and report artifact ID, unchanged state,
matching staged report bytes, and the same upstream head. It then stores the receipt and new SHA
atomically. A no-change run leaves one short summary and does not upload or write state.
Incomplete evidence, failed render/upload, deleted branch, rate limit, missing/corrupt state,
or a conflict does not advance the cursor. If the report was retained but its checkpoint write
failed, the same named SHA range can appear again; a repeat is safer than skipping unseen changes.
Successfully advanced ranges are not reported again.

No new scheduled runs now. After activation, budget 4–5 runs/month, roughly 4–10 standard
runner minutes in a normal month, at most 20 minutes for five four-minute jobs. This is an
estimate, not a scheduled-run measurement. Each command is capped at 12 public GETs with
eight-second request timeouts and an 85-second request-start budget; a complete interval has
at most 400 commits and 299 net files. For a nonempty range there is one additional anonymous
metadata-only HTTPS Git fetch of depth `new commits + 2` with a 45-second timeout; no fork or
upstream checkout is created from that fetch. A shallow fork history may prove fewer matches. No paid AI APIs or other services are needed.
[Standard runners for public repos are free](https://docs.github.com/en/actions/concepts/billing-and-usage);
the small 14-day artifact is subject to the account's storage allowances. The state repo runs
no Actions jobs.

### Integration with Phase 4/5

Do not add this draft to the daily checker's required scopes or heartbeat dependencies.
No new commits is a normal success, not missing work. Skipped previews, throttling,
owner-disabled scheduling, or delayed weekly runs are not daily outages. A rewrite is a
report item, not an app failure. After several verified scheduled runs, a separate optional
row could track only the upstream workflow's expected scheduled attempts with a known first
due date and an explicit grace window (e.g. 24 hours). It should ignore manual/skipped runs,
distinguish disabled/unknown evidence from a genuine miss, and not block daily completion,
heartbeat or email unless separately reviewed and approved.

### Owner activation and emergency shutdown

1. Obtain independent Codex review and decide whether to merge. After merge, choose
   **Weekly Upstream Review → Run workflow** from protected main and enter the full upstream
   SHA you have reviewed. Or run the same preview locally from a trusted fork checkout:
   ~~~sh
   umask 077
   python3 -B -m scripts.upstream_monitor preview --base FULL_REVIEWED_UPSTREAM_SHA \
     --directory /path/to/new-preview
   ~~~
   Check the commit links and report; preview cannot advance any checkpoint.
2. For scheduled use, create a dedicated private GitHub repo under your existing account
   with default branch `main` and no workflows. Generate the bootstrap file **once**. It does
   two read-only public API GETs to verify and select the current upstream tip, so activation
   cannot open a historical backlog. Preview older ranges explicitly if you want that history:
   ~~~sh
   umask 077
   python3 -B -m scripts.upstream_monitor bootstrap \
     --directory /path/to/private-bootstrap
   ~~~
   Commit only `upstream-comparison.json` to that private repo. Preserve the namespace and
   numeric repository ID privately. This does not touch the existing incident storage.
3. Create a separate `upstream-monitor` environment on the public fork, restricted to
   protected main. Add `AVP_UPSTREAM_STATE_REPO`, `AVP_UPSTREAM_STATE_REPO_ID`,
   `AVP_UPSTREAM_STATE_NAMESPACE`, and `AVP_UPSTREAM_STATE_TOKEN`. Use an expiring fine-grained
   PAT scoped only to the new private state repo, with Contents read/write and Metadata read.
   Do not reuse the daily credential, add source-repo write permissions, or put secrets in inputs.
4. Only after explicit approval, add the following under the existing `on:` in a separate
   reviewed change and set repository variable `AVP_UPSTREAM_SCHEDULE_ENABLED=true` (exact lowercase).
   Target is Monday **10:05 IST**; GitHub can delay a scheduled run.
   ~~~yaml
     schedule:
       - cron: '35 4 * * 1'
   ~~~
   Check that the first scheduled run's real report and private receipt agree. If there are
   no new upstream commits, check that the no-change summary leaves the cursor untouched.
   Do not add email or pings.
5. To stop, unset the variable or set it to `false`, cancel any in-flight upstream job, and
   remove the cron in a reviewed change. Leave the 09:00 IST job and its state unchanged.
   For missing/corrupt state, restore the newest verified private checkpoint from history;
   do not bootstrap to mask missing history. For a verified rewrite, branch change, or
   over-cap range, review the intervening changes manually before approving a new pinned
   branch or baseline, and preserve the previous private state as an audit copy.
