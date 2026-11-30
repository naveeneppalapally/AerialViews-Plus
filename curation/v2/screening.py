"""Finite, resumable screening. No quotas, API calls, approvals or downloads."""
import json
from pathlib import Path
import time
import uuid
from .contracts import canonical, digest
from .media import file_sha256, inspect_ffmpeg
from .recovery import checkpoint


class OpenClipRanker:
    """Optional existing model, loaded ONCE from reviewed local weights.

    Reference vectors must come from creator/footage-disjoint human labels using
    this exact model and preprocessing. Scores prioritize review; never reject.
    """
    def __init__(self, artifact):
        if not artifact.get('license_approved') or not artifact.get('license_evidence'):
            raise ValueError('Code and weight licenses must permit intended use')
        if file_sha256(artifact['weights']) != artifact['sha256']:
            raise ValueError('Model artifact hash mismatch')
        import torch
        import open_clip
        self.torch, self.open_clip = torch, open_clip
        self.model, _, self.preprocess = open_clip.create_model_and_transforms(artifact['architecture'], pretrained=artifact['weights'])
        self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        self.model = self.model.to(self.device).eval()

    def rank(self, images, positive, ordinary, batch_size=16):
        scores = []
        torch = self.torch
        with torch.inference_mode():
            for start in range(0, len(images), batch_size):
                vectors = self.model.encode_image(torch.stack([self.preprocess(i) for i in images[start:start + batch_size]]).to(self.device))
                vectors = vectors / vectors.norm(dim=-1, keepdim=True)
                pos = torch.tensor(positive, device=self.device, dtype=vectors.dtype)
                neg = torch.tensor(ordinary, device=self.device, dtype=vectors.dtype)
                pos = pos / pos.norm(dim=-1, keepdim=True)
                neg = neg / neg.norm(dim=-1, keepdim=True)
                scores.extend(((vectors @ pos.T).max(dim=1).values - (vectors @ neg.T).max(dim=1).values).cpu().tolist())
        return scores


def import_manifest(state, manifest, media_root):
    if manifest.get('stage') not in {'SCREEN', 'RANK'} or manifest.get('schema_version') != 2:
        raise ValueError('Wrong batch schema/stage')
    items = manifest['items']
    if len(items) > manifest['max_items'] or manifest['max_items'] > 1000:
        raise ValueError('Finite batch item cap exceeded')
    root = Path(media_root).resolve()
    total = 0
    for original in items:
        # Queue identity is portable across permitted Dataset mount paths.
        ident = digest({'batch': manifest['batch_id'], 'item': original})
        item = json.loads(json.dumps(original))
        if manifest['stage'] == 'RANK':
            images = item['samples']
            if not images or len(images) > 64 or item['permission'].get('local_analysis') is not True:
                raise ValueError('Bounded permitted candidate sample set required')
            for sample in images:
                path = (root / sample['relative_path']).resolve()
                if not path.is_relative_to(root) or not path.is_file() or file_sha256(path) != sample['sha256']:
                    raise ValueError('Unsafe/stale sample')
                total += path.stat().st_size
                sample['path'] = str(path)
            if total > manifest['max_input_bytes']:
                raise ValueError('Input disk budget exceeded')
            state.enqueue('RANK', item, ident)
            state.db.execute('UPDATE jobs SET body=? WHERE id=? AND stage=?', (canonical(item).decode(), ident, 'RANK'))
            continue
        path = (root / item['relative_media_path']).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Missing/unsafe permitted input path')
        total += path.stat().st_size
        if total > manifest['max_input_bytes']:
            raise ValueError('Input disk budget exceeded')
        if file_sha256(path) != item['media_sha256']:
            raise ValueError('Input revision mismatch')
        body = {**item, 'media_path': str(path)}
        state.enqueue('SCREEN', body, ident)
        state.db.execute('UPDATE jobs SET body=? WHERE id=? AND stage=?', (canonical(body).decode(), ident, 'SCREEN'))


def run_batch(state, output, max_seconds=7200, max_items=100, per_source_timeout=900, persist=None):
    owner = str(uuid.uuid4())
    deadline = time.monotonic() + max_seconds
    completed, bundle = 0, None
    while completed < max_items and deadline - time.monotonic() > 60:
        job = state.claim('SCREEN', owner, lease_seconds=min(per_source_timeout, int(deadline - time.monotonic())) + 60)
        if not job:
            break
        start = time.monotonic()
        item = job['body']
        try:
            result = inspect_ffmpeg(item['media_path'], item['permission'], item.get('source_offset_ms', 0),
                                     item.get('pts_origin_ms', 0), timeout=min(per_source_timeout, deadline - time.monotonic() - 30))
            result['measurement_kind'] = 'LOCAL_DECODE'
            result['latency_seconds'] = time.monotonic() - start
            result['gpu_seconds'] = 0  # CPU detector, not an estimated GPU improvement.
            state.finish(job, owner, result)
        except PermissionError:
            state.finish(job, owner, state='INACCESSIBLE', detail='Missing media permission')
        except Exception as error:
            state.finish(job, owner, state='RETRYABLE', detail=type(error).__name__)
        completed += 1
        bundle = checkpoint(state, output)
        if persist:
            persist(bundle, state, max(1, deadline - time.monotonic()))
    return {'completed': completed, 'elapsed_budget_seconds': max_seconds - max(0, deadline - time.monotonic()),
            'remote_durability': durability(state, bundle)}


def rank_batch(state, manifest, output, max_seconds=7200, ranker_factory=OpenClipRanker, persist=None):
    """One reusable model, one candidate prefetched, 16-frame inference batches.

    This conservative backpressure setting can be increased only after measured
    transfer/RAM/GPU profiling. No API waiting or internet retrieval on the GPU.
    """
    from PIL import Image
    references = manifest['references']
    if not references.get('full_av_review') or not references.get('evidence'):
        raise ValueError('Human-confirmed exceptional and ordinary references required')
    start = time.monotonic()
    ranker = ranker_factory(manifest['model_artifact'])
    owner, completed, bundle = str(uuid.uuid4()), 0, None
    while completed < manifest['max_items'] and time.monotonic() - start < max_seconds - 60:
        job = state.claim('RANK', owner, lease_seconds=300)
        if not job:
            break
        item = job['body']
        try:
            if (item['creator_family'] in references['creator_families'] or
                item['footage_family'] in references['footage_families']):
                raise ValueError('Reference family leak')
            samples = sorted(item['samples'], key=lambda s: s['source_pts_ms'])
            scores = []
            for index in range(0, len(samples), 16):
                if time.monotonic() - start >= max_seconds - 30:
                    raise TimeoutError('Finite ranking batch deadline')
                state.heartbeat(job['id'], owner, lease_seconds=300)
                images = []
                try:
                    for sample in samples[index:index + 16]:
                        with Image.open(sample['path']) as image:
                            if image.width * image.height > 12_000_000:
                                raise ValueError('Image RAM budget exceeded')
                            images.append(image.convert('RGB'))
                    scores.extend(ranker.rank(images, references['exceptional_vectors'], references['ordinary_vectors'], 16))
                finally:
                    for image in images:
                        image.close()
            state.finish(job, owner, {'candidate_id': item['candidate_id'], 'reference_rank_scores': scores,
                         'source_pts_ms': [s['source_pts_ms'] for s in samples], 'quality_decision': 'NONE_REVIEW_REQUIRED',
                         'model_artifact_sha256': manifest['model_artifact']['sha256'], 'measurement_kind': 'MEASURED_RANK_ONLY'})
        except TimeoutError as error:
            state.finish(job, owner, state='RETRYABLE', detail=type(error).__name__)
        except Exception as error:
            state.finish(job, owner, state='UNCERTAIN', detail=type(error).__name__)
        completed += 1
        bundle = checkpoint(state, output)
        if persist:
            persist(bundle, state, max(1, max_seconds - (time.monotonic() - start)))
    return {'completed': completed, 'runner_attached_seconds_including_model_load': time.monotonic() - start,
            'device': ranker.device, 'prefetch': 1, 'batch_frames': 16,
            'remote_durability': durability(state, bundle)}


def durability(state, bundle):
    if bundle and state.db.execute('SELECT 1 FROM receipts WHERE hash=?', (bundle['sha256'],)).fetchone():
        return 'REMOTE_ROUNDTRIP_RECEIPT_RECORDED'
    return 'LOCAL_ONLY_NOT_TERMINATION_RECOVERY'
