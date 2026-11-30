# AerialViews+ curation: architecture decision and experiment plan

Research date: 1 October 2026. Repository baseline: `d132aa78`.

**Decision:** build a creator-led, scene-level curation system with a persistent queue, duplicate-aware quality ranking, finite Kaggle GPU screening, a separate quota-limited Gemini auditor, and one catalog publisher. Make approved intervals and permanent viewing history authoritative. Optimize **new exceptional minutes delivered per resource budget**, rather than URLs, model scores, or source-video duration.

This is a research document, not an implementation or deployment. Existing code, catalogs, credentials, and the Kaggle job were not modified. The reported allowance is 30 Kaggle GPU hours/week; account balances and AI Studio project quotas remain unverified. No paid compute or Gemini requests were initiated. Ponytail was not applied.

Working interpretation of “no reuse”: remove repeated footage across the catalog and never replay a canonical footage interval on the same TV; weekly catalog additions do not reset history. Daily playback demand is unknown. The resource examples below are scenarios, not assumed usage.

The short decision is: **creator inventories and clean scene interiors should supply candidates; measured temporal/audio evidence and aesthetic references should rank them; one free-project auditor should verify exact windows; durable segment identity should prevent duplicate work and playback.** First prove this on creator-disjoint footage and an isolated recovery batch. The [evidence appendix](curation-research-evidence-2026-10-01.md) contains the repository trace, diagnostics, candidate URLs, tool comparisons and operating guide.

## Verified baseline and screening choice

The current catalog holds 182.018 nominal hours, including **175.159 hours explicitly marked provisional** despite Gemini labels. Current screening/auditing stops at hour one; Android mixes unaudited search results with seeds, and its viewing history resets. Sixteen existing audit tests passed, but no new exceptional segment or production improvement was certified. A short decoded sample from an approved Swiss clip challenged its calm-pacing label. See the [inspection and measurements](curation-research-evidence-2026-10-01.md#what-the-repository-actually-establishes).

For the first experiment, retain FFmpeg and OpenCLIP, then test scene detection, global optical-flow motion, corner OCR/persistence and continuous speech/audio checks on permitted media. Rank against confirmed exceptional and ordinary references; deduplicate shot sequences before expensive audits. Compare a small number of technical/aesthetic and copy-detection challengers only when held-out gains warrant them. These are provisional selections: no GPU model comparison was run. The [cascade plan and limitations](curation-research-evidence-2026-10-01.md#quality-cascade-to-test) specify the tools.

## Architecture and access boundary

```mermaid
flowchart LR
    D[CPU discovery and persistent queue] --> W[Scene and duplicate candidates]
    W --> G[Finite Kaggle GPU ranking]
    G --> A[CPU quota-limited Gemini audit]
    A --> P[Single catalog publisher]
    P --> T[Approved intervals and durable TV history]
    A --> U[Uncertain and retry queue]
    U --> W
```

Use a local SQLite control database and immutable JSONL batch/result bundles, backed up as private Kaggle Dataset versions. Separate stages through files and leases; no service mesh, extra cloud, or new vector database is justified. CPU-only discovery and queue preparation continue while GPU allowance is unavailable. YouTube-only candidates can enter native Gemini auditing directly when permitted local media is absent, but must retain the resulting evidence limitations.

**Access is a release gate:** supported metadata retrieval does not authorize audiovisual downloading or custom playback. YouTube's current API policies restrict downloading/caching, scraping, and modifying/separating audiovisual components; its general terms require service authorization or relevant written permissions. The existing yt-dlp/NewPipe-to-custom-player path cannot simply be declared supported. Use native Gemini YouTube understanding for permitted public-URL analysis; use creator-supplied originals with suitable rights and delivery permission for dense local screening and custom Android playback. Creator consent alone does not waive YouTube's platform restrictions. Validate whether supported YouTube playback can satisfy the screensaver experience before committing it as the delivery route. No paid licensing or creator outreach was undertaken. [YouTube API policies](https://developers.google.com/youtube/terms/developer-policies), [YouTube terms](https://www.youtube.com/static?template=terms).

Persist source identity/provenance, access state, discovery lineage, canonical shot/footage identity, candidate bounds, evidence, and request identity separately. A segment ID must distinguish multiple intervals in one video. Content decisions should be `exceptional`, `ordinary`, `unsuitable`, or `uncertain`; inaccessible media and infrastructure failures are separate operational states with bounded retries. Rejection is scoped to the defective interval where possible.

## Discovery decision

Prefer **productive original creators → upload inventory → credited collaborators/public curated collections → scene harvesting**, with multilingual/geographic search reserved for expansion. This should find inventory hidden behind search ranking, reduce duplicate audits, and learn from demonstrated outcomes. It is a hypothesis to test against the current search pipeline, not a measured superiority claim.

| Approach | Role and limitation |
|---|---|
| Creator upload playlists | Primary inventory. Follow new uploads and inspect older ones once. Keep actual channel IDs and original filmmakers. Reputation prioritizes inspection; it never approves footage. |
| Public playlists and credit graphs | Discover less visible creators and original films behind compilations. Playlist membership is a lead, not proof. Trace overlap before counting hours. |
| Multilingual/geographic/cinematography search | Explore underrepresented regions, seasons, light, and local terminology: e.g. `空撮 紅葉`, `Luftaufnahme Küste`, `imagens aéreas serra`, golden-hour slow aerials. Use saturation cooldowns and creator caps. Existing multilingual queries remain useful. |
| Reference similarity | Rank retrieved shots against human-confirmed exceptional references and ordinary negatives using existing OpenCLIP embeddings. There is no established public whole-YouTube visual index here; this cannot retrieve unseen URLs by itself. |
| Scene harvesting | Recover clean interiors of mixed or long films, including beyond hour one. Merge only contiguous suitable shots. Window length follows pacing and quality; audit request length does not define playback length. |

For supported metadata operations, obtain the channel's uploads playlist through `channels.contentDetails`, paginate `playlistItems.list`, and batch video metadata. The current September 2026 quota page specifies separate default buckets of 100 search calls/day and 10,000 daily units for other endpoints; playlist enumeration costs one unit/page, up to 50 items. Verify the project's console rather than using old “100 units per search” assumptions. Refresh/delete cached API metadata as required; do not construct engagement-derived quality scores. [Channels](https://developers.google.com/youtube/v3/docs/channels), [Playlist enumeration](https://developers.google.com/youtube/v3/docs/playlistItems/list), [Current quotas](https://developers.google.com/youtube/v3/determine_quota_cost), [Data policies](https://developers.google.com/youtube/terms/developer-policies).

Initial experiment allocation: 50% candidate inspection from verified creators, 20% credit/playlist expansion, 20% geographic searches, 10% exploration. Persist creator/query outcomes and uncertainty. Reward incremental exceptional minutes after overlap removal, divided by measured retrieval/audit cost; include geographic and visual novelty. Audit duplicate candidates once regardless of how many routes discover them. Adjust allocation only after held-out outcomes.

## Gemini decision and resource limits

Select stable **`gemini-3.8-flash`** as the proposed final auditor, conditional on actual free-project availability; test `gemini-3.5-flash-lite` as a challenger. The selected model supports video/audio inputs, structured output, and a 1,048,576-token input context. Current standard pricing lists free use, but that is not verified project capacity. Do not rotate models mid-audit or silently treat different-model evidence as interchangeable. [Model specification](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash), [Pricing](https://ai.google.dev/gemini-api/docs/pricing).

Native YouTube understanding supports public videos, with explicit clipping and sampling. Default static sampling is **1 fps**, not every original frame. Agentic inspection selectively navigates content; use it experimentally for locating promising scenes, not as proof that an entire interval lacks defects. Prefer explicit static processing for acceptance coverage. Test denser sampling and higher resolution against short-lived defects and small logos. [Video processing](https://ai.google.dev/gemini-api/docs/video-understanding).

Choose bounds, FPS, resolution, model, prompt and thinking/output settings **before** token measurement. Official video and media-resolution token tables differ; do not hardcode a universal 105 tokens/second. Record `count_tokens` where supported for the exact request and actual generation usage; mark fallback values as estimates. Context capacity is not project TPM. Rates apply per project, not API key, and active RPM/TPM/RPD must come from AI Studio. [Media resolution](https://ai.google.dev/gemini-api/docs/media-resolution), [Token accounting](https://ai.google.dev/gemini-api/docs/generate-content/tokens), [Rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).

Start with one in-flight request and token reservations at 75% of confirmed throughput; increase only after measurements. Derive request windows from scene boundaries, actual context/TPM, latency and evidence quality. Streaming still needs transport timeouts, cancellation, completion/finish validation and usage preservation. Limit total attempts to three, disable nested SDK retries, honor retry instructions, and checkpoint quota-blocked work instead of consuming GPU time waiting.

Require schema validation **and** semantic validation: explicit absolute-source timestamps; multiple clean intervals; timestamped defect evidence; prominence rather than any-person flags; audit bounds; audio/visual inspection settings; uncovered/uncertain intervals; and aesthetic rationale. Missing fields, inconsistent times, truncated output or incomplete requested coverage must not approve. Model-reported coverage documents sampling; it does not prove original-frame coverage. [Structured-output limitations](https://ai.google.dev/gemini-api/docs/generate-content/structured-output).

| Resource | Budget decision |
|---|---|
| Kaggle | Plan within the user-reported **30 GPU hours/week**, including startup and transfers while attached. Initial reservation: 4 hours experiments, up to 20 screening, 6 recovery; unused GPU time stays unused. Verify balance/reset. Terms prohibit multiple active accounts and restrict use to internal/personal/noncommercial purposes; confirm this public-app production workload is permitted before committing Kaggle as its production runner. [Notebook limits](https://www.kaggle.com/docs/notebooks), [Terms](https://www.kaggle.com/terms). |
| Google AI Pro / Colab | Current Google One documentation includes **200 CCUs for eligible paid AI Pro members**. Actual units, expiry and entitlement are unknown. Keep zero committed Colab capacity until the account confirms them and an isolated finite-notebook experiment shows a GPU bottleneck. AI Pro does not establish Pro+ background execution or guaranteed GPUs. Colab also restricts quota workarounds and media serving. [AI Pro benefit](https://support.google.com/googleone/answer/14534406?hl=en), [Colab FAQ](https://research.google.com/colaboratory/faq.html). |
| Gemini API | Independently verify a single project's free tier; Gemini app/Colab benefits do not verify it. Keep billing disabled, with no automatic tier upgrade. The documented free YouTube limit is **eight video hours/day**; actual model request quotas may bind earlier. [Generate Content YouTube limits](https://ai.google.dev/gemini-api/docs/generate-content/video-understanding), [Project limits](https://ai.google.dev/gemini-api/docs/rate-limits). |

### Thousands of unique hours: the arithmetic

If eight hours/day accounts for submitted clip durations, one native YouTube audit pass supplies at most **56 source hours/week**. At perfect yield, no duplicates and no repeat audits, 1,000 hours takes at least 18 weeks; 3,000 takes at least 54. These are conditional ceilings, not forecasts. Measure whether clipping charges the selected interval or whole source, and whether overlapping/retried requests consume the allowance. This calculation uses the documented [Generate Content YouTube limit](https://ai.google.dev/gemini-api/docs/generate-content/video-understanding).

A TV consumes 28 hours/week at four hours/day, 56 at eight, or 168 at continuous playback. Sustainable no-repeat requires weekly **new unique approved hours** to exceed consumption, after rejection, deduplication, outages and re-audits. More GPU accounts cannot solve this native-audit ceiling. Permissioned original sources could use a different supported input path, still subject to independently verified API quotas; they are not a quota-evasion workaround.

Maintain an unseen-footage runway metric: `(unseen approved hours) / (daily playback hours)`, and a measured replenishment rate. Source capacity, permissioned delivery and approval yield must be demonstrated before promising thousands of hours or effectively endless playback.

## Experiments and acceptance gates

These are proposed experiments. No before/after production improvement or percentile claim has been established.

| Experiment | Design and decision it resolves |
|---|---|
| 1. Gold set and rubric | Begin with 60 fully reviewed windows: 15 exceptional, 15 ordinary, 15 unsuitable, 15 ambiguous. These are target counts, not an existing dataset. Include stationary beautiful scenes, stable POV, FPV with calm music, tiny persistent/intermittent logos, distant people, waves, fog, dissolves, compression, black bars, synthetic scenes, narration and reuploads. Split by original creator/footage family, including compilation relatives, into calibration and untouched evaluation. Human reviewers assess full windows and TV presentation; record disagreements. |
| 2. Retrieval and throughput profile | On permitted media, compare short and long source retrieval, sequential proxies and repeated range seeks. Record startup/install, metadata, bytes, network retry, decode, inference, transfer, API queue/latency and persistence separately; report distributions and GPU occupancy. Test bounded prefetch two and retrieval workers two versus four, one reusable model process and batched inference. Choose concurrency from throughput/memory, not thread count. |
| 3. Equal-budget discovery comparison | Compare current search with creator/playlist/credit expansion under the same CPU time, GPU hours and API/video/token budget, using the same acceptance policy. Keep discovery pools separate but deduplicate globally. Measure time to first exceptional segment and incremental unique exceptional minutes, diversity and intervention. Use multiple matched batches; do not let a single lucky creator decide the result. |
| 4. Cascade selection | Compare existing DGC/text-OpenCLIP with the proposed temporal/audio/reference checks on the creator-disjoint set. Test cut detector alternatives; add IQA or SSCD only when incremental error reduction or budget efficiency warrants it. Review samples rejected at every stage to measure false rejection. No score threshold is accepted from model popularity alone. |
| 5. Gemini sizing and fidelity | On the same annotated windows, compare whole-window versus two/four scene-aligned chunks, and 1 versus 2/4 fps with low/high resolution on appropriate defect cases. Include a long-video clean island beyond hour one. Set settings before counting; preserve actual usage, latency, retries and completion. Bound the pilot by confirmed free quotas. Select the cheapest setting meeting evidence requirements; inspect boundary omissions and small-logo/audio misses. Do not assume 30-minute chunks. |
| 6. Recovery and Android regression | Use an isolated next-version test batch, never the user's existing job. Terminate during retrieval, streaming and publication; verify restart from remotely confirmed checkpoints without repeated audits or competing writers. Test missing fields, coordinate errors, policy/model/FPS/resolution cache misses, overlapping windows and stale media. On Android verify rendered start/end frames, seeks, buffering, speed, fade, partial plays, restarts, catalog refresh, duplicates and exhaustion. |

Report approval precision with sample size/confidence intervals, false rejection, unique pristine minutes/hour, discovery yield and geographic/creator diversity, retrieval/audit latency, GPU-hours or measured CCUs/approval, tokens/video allowance, retries, duplicates and manual interventions. Count the union of distinct footage intervals, not sum of URLs. Record ordinary approvals separately from exceptional approvals. Sparse snapshots, simulations and local timings remain separate from live production measurements.

Proceed to production only if the new path improves unique exceptional yield at the same budget without reducing quality, restores state after termination, and proves authoritative playback boundaries. If the evaluation is too small for a strong precision claim, report that limitation and continue controlled evaluation.

The strongest additional opportunities are creator-supplied originals, credit/provenance graphs, deduplication of long compilations, scene recovery beyond the current first-hour cap, and measuring the user's unseen-footage runway. These address unique supply and viewing quality directly. Extra models or runners should follow demonstrated bottlenecks.

**Research outcome:** a defensible architecture and bounded experiment plan, plus concrete counterexamples to current approval assumptions. Integrated code, new regression tests, deployment, account-specific quota verification, a certified exceptional reference set and measured production before/after results remain future work, explicitly outside this documentation-only authorization.
