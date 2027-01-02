# Private phone-to-PC curation

The phone can find and screen a candidate while the PC is off. It **does not**
approve videos. The PC runs the repository's full auditor when it is available.
Even a full pass is **for human review only**. Nothing here publishes a catalog,
APK, bundle or video. No listener, credential, shared folder or cloud service is
needed by these scripts.

## Phone: discover and hold

Use the active verified bundle's scripts, the phone's existing private curation
directory (`$PHONE`, outside the installed bundle), and the normal home guest
network. If the supervisor already runs discovery, do not start a second copy.
The manual equivalent, with `umask 077`, is:

```sh
python3 -BE scripts/daily_curator.py --phone-discovery --out "$PHONE"
```

This is a bounded mode of the existing daily curator: one round, at most one
candidate (including a due retry), at most one good and one mixed channel, up to
four recent entries per channel, no global search fallback. It uses the shared
catalog, channel blocks, AI keyword and disclosure rules, weakest themes, actual
duration and landscape 4K metadata. No stream evaluation or ML runs on the phone.
Unconfirmed metadata is retried, never credited as a pass. Temporary errors use
the curator's existing 1/2/4/7-day backoff and rate limits pause work for a day.
When 128 entries are pending, discovery stops adding candidates, not discarding
the oldest ones.

`phone_discovery_summary.json` contains counters and a run ID, not titles or
video IDs. A new run can return:

- **0 / empty:** nothing waiting; definitive metadata rejections remain in history.
- **3 / queued:** screened, waiting for the PC (`PENDING_FULL_AUDIT`).
- **3 / partial:** some work is incomplete, including pending retries.
- **2 / blocked:** rate limited. **1 / error:** stop and inspect private state.
  A missing or unchanged run ID is not evidence that a new run finished.

The authoritative journal is `curation_retry.json`, not the old standalone
`pending_full_audit.json` view. Keep the same private directory across updates
and reboots. Do not manually edit, move or clear it to retry a transfer.

## When the PC is available

1. Use separate owner-only (0700) directories on phone and PC, and regular
   owner-only (0600) files. Use physical paths without symlinks. Set `umask 077`.
   On the PC use the current checkout with the original full audit dependencies
   and a dedicated persistent directory `$PC` **outside** the checkout.
2. Prepare a fresh transfer on the phone and initialize the receiving PC:

   ```sh
   # Phone
   python3 -BE scripts/curation_handoff.py export --state "$PHONE"
   # PC
   python3 -BE scripts/curation_handoff.py init --state "$PC"
   ```

3. Pick an exported video ID (`$ID`) from the private pending queue. Transfer
   only `exchange/requests/$ID.json` from the phone directory to the same
   relative path in the PC directory. Use an already authorized, authenticated
   **private USB** transfer. Stage a temporary file in the receiving private
   directory, then atomically rename it after copying. Do not put files on
   shared Android storage, a public link, in Git, or on the LAN. Ordinary ADB
   file copying does not grant access to Termux's private storage. If no trusted
   transfer is available, leave the queue intact until one is available.
4. On the PC, run **one** full audit:

   ```sh
   python3 -BE scripts/curation_handoff.py audit --state "$PC" --video-id="$ID"
   ```

   This may use the network to fetch current metadata and media for evaluation.
   The PC checks request structure, freshness, the current approved list and
   blocks, then uses `local_cpu_audit.py` without disabling any checks. Full
   evidence and previews stay in `$PC/pc_audits/$ID/`. A terminal decision writes
   `exchange/receipts/$ID.json`. Exit 2 means a one-day global cooldown; 3
   means incomplete (for example, missing OCR/OpenCLIP) with a one-day per-item
   retry delay. On error or incomplete results do not acknowledge anything.
5. Transfer only that receipt back to the matching phone-relative path by the
   same trusted method. On the phone:

   ```sh
   python3 -BE scripts/curation_handoff.py ack --state "$PHONE" --video-id="$ID"
   ```

   The phone removes only the matching pending entry, records REVIEW or REJECTED
   and the reason under `phone_receipts`, and excludes that ID from rediscovery.
   The PC scores a real result once; an acknowledgment never scores the phone's
   registry, creates a winner, or adds anything to the approved catalog.

## Interrupted work

- Only discovery and queueing continue with the PC disconnected. Export and
  transfer are explicit, not background synchronization. Re-export a request
  after six hours. Its identity stays the same; only freshness changes.
- Interrupted export, audit or acknowledgment: repeat the last step. State is
  locked and atomically replaced. Durable PC results and receipts are reused,
  even if a copy fails after channel scoring. Duplicate acknowledgments are
  harmless. A stale or mismatched packet cannot clear a newer pending item.
- Only the fixed data fields travel: video and channel IDs, theme, time bounds,
  duration, run/version identifiers, freshness and integrity metadata, and a
  compact decision and reason. No scripts, arbitrary URLs, tokens, logs, titles,
  thumbnails or full audit files cross with the request or receipt.
- SHA-256 detects accidental corruption and binds data to a run. It is **not**
  authentication, so never ingest files from an untrusted source. Each packet
  is limited to 4 KiB. Do not weaken checks on ownership, permissions or links
  to make a transfer succeed.

Offline regression check (uses fake YouTube responses and media probes):

```sh
python3 -B -m unittest discover -s scripts/tests -p 'test_curation_handoff.py' -v
```
